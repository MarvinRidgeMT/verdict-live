"""Drift refusal: don't test a fix on a copy when the live target differs from Git HEAD.

The copy is rendered from Git HEAD. If the live Deployment, or a ConfigMap it reads, was
changed outside Git (a `kubectl patch` with no commit), the copy would test the Git
version, so a wrong fix could pass. Decided by Anish 2026-12-01: refuse.

An object has drifted if either check finds something:

1. Values: every field Git sets has the same value live (quantities compare by value,
   keyed lists such as containers and env match by key). Catches changed and removed
   fields.
2. Ownership: every field any writer owns in `metadata.managedFields` is a field Git sets.
   Catches added fields, which check 1 can't see because the API server adds defaults
   nobody owns. A writer that owns an atomic map or list (`nodeSelector`, `tolerations`)
   owns it whole, so that value must equal Git's exactly, extra keys included. Status
   writers and a few bookkeeping annotations are ignored, including a rollout restart's
   `restartedAt`: a restart alone doesn't change what the pods run, so the copy still tests
   the right thing (a restart paired with ConfigMap drift is caught on the ConfigMap).

The check is a snapshot: the live runner should run it again right before it applies
the copy.

`kubectl diff` isn't used: it misses fields added outside Git, and it needs patch rights.
Anything unreadable counts as drift, so the check fails closed.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from verdict_common.cluster import kube_context
from verify.shadow.manifests import ObjKey
from verify.shadow.render import parse_quantity
from verify.shadow.scope import NOT_TESTABLE, configmap_refs

ADMIN_CONTEXT = kube_context()  # kind-verdict, or this checkout's cluster slot
KUBECTL_TIMEOUT_S = 60

DRIFT_REASON = (
    NOT_TESTABLE + ": live {kind} {name} differs from Git HEAD; the copy would test the Git version"
)
UNREADABLE_REASON = NOT_TESTABLE + ": live {kind} {name} can't be read"
NOT_FOUND_REASON = UNREADABLE_REASON + " (not found)"

# Fields anyone may own without it counting as drift: sync and rollout bookkeeping.
ALLOWED_PATHS = frozenset(
    {
        ("metadata", "annotations", "verdict/commit"),
        ("metadata", "annotations", "deployment.kubernetes.io/revision"),
        ("metadata", "annotations", "kubectl.kubernetes.io/last-applied-configuration"),
        ("spec", "template", "metadata", "annotations", "verdict/config-hash"),
        ("spec", "template", "metadata", "annotations", "kubectl.kubernetes.io/restartedAt"),
    }
)
IGNORED_SUBRESOURCES = frozenset({"status"})

# Lists merged by key (Kubernetes' patchMergeKey / listMapKeys for the fields we read).
MERGE_KEYS: dict[str, tuple[str, ...]] = {
    "containers": ("name",),
    "initContainers": ("name",),
    "ephemeralContainers": ("name",),
    "env": ("name",),
    "volumes": ("name",),
    "volumeMounts": ("mountPath",),
    "volumeDevices": ("devicePath",),
    "ports": ("containerPort", "protocol"),
    "imagePullSecrets": ("name",),
    "hostAliases": ("ip",),
}
KEY_DEFAULTS = {"protocol": "TCP"}
# Maps the API server never adds to: any extra live key is drift, even with no owner.
EXACT_MAPS = frozenset({("data",), ("binaryData",)})
_EMPTY: tuple[Any, ...] = (None, {}, [])

Path_ = tuple[str, ...]
Fetch = Callable[[ObjKey], dict[str, Any] | None]


class DriftReadError(RuntimeError):
    """kubectl couldn't read a live object (anything but not-found)."""


@dataclass(frozen=True)
class DriftCheck:
    ok: bool
    reason: str | None
    paths: tuple[str, ...]  # "<ObjKey>: <field path>", for logs and fixtest.json
    checked: tuple[ObjKey, ...]


# --- paths ---------------------------------------------------------------------------


def _item_label(item: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(item, dict):
        return "[?]"
    return "[" + "/".join(str(item.get(k, KEY_DEFAULTS.get(k))) for k in keys) + "]"


def _format(path: Path_) -> str:
    out = ""
    for part in path:
        out += part if part.startswith("[") else (f".{part}" if out else part)
    return out


def _allowed(path: Path_) -> bool:
    return path in ALLOWED_PATHS


# --- check 1: every field Git sets has the same value live ----------------------------


def _is_quantity(path: Path_) -> bool:
    if path and path[-1] == "sizeLimit":
        return True
    return len(path) >= 3 and path[-3] == "resources" and path[-2] in ("limits", "requests")


def _same_scalar(head: Any, live: Any, path: Path_) -> bool:
    if _is_quantity(path):
        try:
            return parse_quantity(head) == parse_quantity(live)
        except ValueError:
            return False
    return type(head) is type(live) and head == live


def _index(items: list[Any], keys: tuple[str, ...]) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    for item in items:
        label = _item_label(item, keys)
        if label in out:
            return None  # duplicate keys: can't match reliably, fail closed
        out[label] = item
    return out


def _value_diffs(head: Any, live: Any, path: Path_, strict: bool = False) -> list[Path_]:
    """Fields Git sets that differ live. `strict` also reports extra live keys in maps."""
    if _allowed(path):
        return []
    if isinstance(head, dict):
        if not isinstance(live, dict):
            return [path]
        diffs: list[Path_] = []
        if strict or path in EXACT_MAPS:
            diffs += [(*path, key) for key in live if key not in head]
        for key, value in head.items():
            if key not in live:
                if value not in _EMPTY and not _allowed((*path, key)):
                    diffs.append((*path, key))
                continue
            diffs += _value_diffs(value, live[key], (*path, key), strict)
        return diffs
    if isinstance(head, list):
        if not isinstance(live, list):
            return [path]
        keys = MERGE_KEYS.get(path[-1]) if path else None
        if keys is None:
            if len(head) != len(live):
                return [path]
            pairs = enumerate(zip(head, live, strict=True))
            return [d for i, (h, v) in pairs for d in _value_diffs(h, v, (*path, f"[{i}]"), strict)]
        head_ix, live_ix = _index(head, keys), _index(live, keys)
        if head_ix is None or live_ix is None:
            return [path]
        diffs = [(*path, label) for label in live_ix if label not in head_ix]
        for label, item in head_ix.items():
            if label not in live_ix:
                diffs.append((*path, label))
            else:
                diffs += _value_diffs(item, live_ix[label], (*path, label), strict)
        return diffs
    return [] if _same_scalar(head, live, path) else [path]


# --- check 2: every owned field is one Git sets ----------------------------------------


def _match_item(head: Any, keyobj: dict[str, Any]) -> Any:
    if not isinstance(head, list):
        return None
    for item in head:
        if isinstance(item, dict) and all(
            item.get(k, KEY_DEFAULTS.get(k)) == v for k, v in keyobj.items()
        ):
            return item
    return None


def _is_leaf(sub: Any) -> bool:
    return isinstance(sub, dict) and not any(k != "." for k in sub)


def _owned_extras(fields: Any, head: Any, live: Any, path: Path_) -> list[Path_]:
    """Owned fields Git doesn't set. An owned leaf that holds a map or list is atomic (one
    owner for the whole value), so it must equal Git's value exactly, extra keys included."""
    if not isinstance(fields, dict):
        return [path]
    extras: list[Path_] = []
    for key, sub in fields.items():
        if key == ".":
            continue
        if key.startswith("f:"):
            name = key[2:]
            child = (*path, name)
            if _allowed(child):
                continue
            if not isinstance(head, dict) or name not in head:
                # A map Git doesn't set may still hold only allowed keys (the sync's own
                # annotations): look inside and report the leaves that aren't allowed.
                inner = {k: v for k, v in sub.items() if k != "."} if isinstance(sub, dict) else {}
                if inner and all(k.startswith("f:") for k in inner):
                    extras += _owned_extras(inner, {}, _get(live, name), child)
                else:
                    extras.append(child)
            elif _is_leaf(sub):
                if isinstance(head[name], dict | list):
                    extras += _value_diffs(head[name], _get(live, name), child, strict=True)
            else:
                extras += _owned_extras(sub, head[name], _get(live, name), child)
        elif key.startswith("k:"):
            try:
                keyobj = json.loads(key[2:])
            except ValueError:
                extras.append(path)
                continue
            keys = tuple(keyobj) if isinstance(keyobj, dict) else ()
            item = _match_item(head, keyobj) if keys else None
            child = (*path, _item_label(keyobj, keys))
            if item is None:
                extras.append(child)
            elif not _is_leaf(sub):  # a leaf item only claims the item exists
                extras += _owned_extras(sub, item, _match_item(live, keyobj), child)
        elif key.startswith("v:"):
            try:
                value = json.loads(key[2:])
            except ValueError:
                extras.append(path)
                continue
            if not isinstance(head, list) or value not in head:
                extras.append((*path, f"[{key[2:]}]"))
        else:
            extras.append((*path, key))  # unknown encoding ("i:" etc.): fail closed
    return extras


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else None


def _ownership_extras(head: dict[str, Any], live: dict[str, Any]) -> list[Path_]:
    managed = (live.get("metadata") or {}).get("managedFields")
    if not isinstance(managed, list) or not managed:
        return [("metadata", "managedFields")]
    extras: list[Path_] = []
    for entry in managed:
        if not isinstance(entry, dict) or entry.get("fieldsType") != "FieldsV1":
            extras.append(("metadata", "managedFields"))
            continue
        if entry.get("subresource") in IGNORED_SUBRESOURCES:
            continue
        extras += _owned_extras(entry.get("fieldsV1") or {}, head, live, ())
    return extras


def drift_paths(head: dict[str, Any], live: dict[str, Any]) -> list[str]:
    """Field paths where `live` differs from the Git object `head` (empty: no drift)."""
    found = _value_diffs(head, live, ()) + _ownership_extras(head, live)
    return sorted({_format(p) for p in found})


# --- live reads --------------------------------------------------------------------------


def kubectl_fetch(context: str = ADMIN_CONTEXT, kubeconfig: Path | None = None) -> Fetch:
    """A reader for `check_drift`: `kubectl get -o json --show-managed-fields`, None if absent.

    Pins `--context kind-verdict` (or a given kubeconfig, e.g. P3's reader account). Needs
    get on Deployments and ConfigMaps only.
    """
    base = (
        ["kubectl", "--kubeconfig", str(kubeconfig)]
        if kubeconfig
        else ["kubectl", "--context", context]
    )

    def fetch(key: ObjKey) -> dict[str, Any] | None:
        args = [
            *base,
            "get",
            key.kind.lower(),
            key.name,
            "-n",
            key.namespace,
            "-o",
            "json",
            "--show-managed-fields",
        ]
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S, check=False
        )
        if proc.returncode != 0:
            if "notfound" in proc.stderr.replace(" ", "").lower():
                return None
            raise DriftReadError(f"kubectl get {key} failed ({proc.returncode})")
        obj = json.loads(proc.stdout)
        if not isinstance(obj, dict):
            raise DriftReadError(f"kubectl get {key} returned no object")
        return obj

    return fetch


def check_drift(target: ObjKey, head: dict[ObjKey, dict[str, Any]], fetch: Fetch) -> DriftCheck:
    """Compare the live target Deployment and every ConfigMap it reads with Git `head`.

    Never raises: a failed read is a refusal. The reason names the first object that
    differs (the target, then ConfigMaps by name); `paths` lists every difference.
    """
    keys = [target]
    if target in head:
        keys += [
            ObjKey("ConfigMap", target.namespace, n) for n in sorted(configmap_refs(head[target]))
        ]
    paths: list[str] = []
    reason: str | None = None
    for key in keys:
        refusal, found = _check_one(key, head, fetch)
        if refusal and reason is None:
            reason = refusal
        paths += [f"{key}: {p}" for p in found]
        if refusal and not found:
            break  # unreadable: nothing more to learn, and the answer is already no
    return DriftCheck(ok=reason is None, reason=reason, paths=tuple(paths), checked=tuple(keys))


def _check_one(
    key: ObjKey, head: dict[ObjKey, dict[str, Any]], fetch: Fetch
) -> tuple[str | None, list[str]]:
    names = {"kind": key.kind, "name": key.name}
    if key not in head:
        return NOT_TESTABLE + f": {key.kind} {key.name} is not in Git", []
    try:
        live = fetch(key)
    except Exception:  # noqa: BLE001 - any failed read means we can't vouch for live
        return UNREADABLE_REASON.format(**names), []
    if live is None:
        return NOT_FOUND_REASON.format(**names), []
    found = drift_paths(head[key], live)
    return (DRIFT_REASON.format(**names) if found else None), found
