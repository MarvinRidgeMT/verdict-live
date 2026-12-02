"""Find live fields that make sync cannot remove (drift between Git and the cluster).

Server-side apply removes a field that disappears from Git only when the applying
manager (verdict-sync) is its sole owner. A field also owned by another manager, for
example after `kubectl replace` (manager kubectl-replace) or `kubectl patch`, stays on
the live object, and `kubectl diff --server-side` shows no difference. So after each
apply, sync checks every synced object: a field owned by some other manager but not by
verdict-sync is live state that Git does not describe.

Ignored: the built-in control plane managers (they own defaulted or derived fields such
as the deployment revision annotation and the namespace name label) and the status
subresource.

CLI (used by platform/sync.sh):
    python scripts/sync_drift.py <live.json>
        <live.json> is `kubectl get -o json --show-managed-fields` output (a List or one
        object). Prints each drifted object, manager and field; exits 1 on any drift.
    python scripts/sync_drift.py --repair <live.json> <kubectl command...>
        Removes the drifted fields (repair_plan) object by object with the given kubectl
        command (e.g. kubectl --context kind-verdict); exits 1 if any drift is left.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass

SYNC_MANAGER = "verdict-sync"
MAX_REPAIRS_PER_OBJECT = 10  # one per foreign manager; more means something re-adds them
SYSTEM_MANAGERS = frozenset(
    {"kube-apiserver", "kube-controller-manager", "kube-scheduler", "kubelet"}
)

Path = tuple[str, ...]


@dataclass(frozen=True)
class Drift:
    manager: str
    operation: str
    paths: list[str]
    index: int  # position of the manager's entry in metadata.managedFields


@dataclass(frozen=True)
class RepairPlan:
    """Drop the fields one foreign manager alone owns (see repair_plan)."""

    manager: str
    patch: list[dict]  # JSON patch for the object; empty when the entry is already Apply
    release: dict  # identity-only object to server-side apply as that manager


def owned_paths(fields_v1: dict, prefix: Path = ()) -> set[Path]:
    """Leaf paths a managedFields fieldsV1 tree claims; "." claims the node itself."""
    paths: set[Path] = set()
    for key, sub in fields_v1.items():
        if key == ".":
            # On a list item ("k:", "v:", "i:") "." means the item exists: an env var or
            # port Git no longer has. On a plain field ("f:") it only marks the map
            # itself, whose content lives in its children; skip it.
            if prefix and not prefix[-1].startswith("f:"):
                paths.add(prefix)
        elif sub:
            paths |= owned_paths(sub, prefix + (key,))
        else:
            paths.add(prefix + (key,))
    return paths


MAP_FIELDS = ("f:annotations", "f:labels")  # keys are data, often containing dots


def _segment(key: str, parent: str) -> str:
    kind, _, rest = key.partition(":")
    if kind == "f":
        return f"[{rest}]" if parent in MAP_FIELDS else "." + rest
    if kind == "k":  # list item by key, e.g. k:{"name":"server"}
        return "[" + ",".join(f"{k}={v}" for k, v in json.loads(rest).items()) + "]"
    return f"[{rest}]"  # v: (set value) or i: (index)


def format_path(path: Path) -> str:
    """("f:spec", 'k:{"name":"a"}', "f:labels", "f:app") -> spec[name=a].labels[app]"""
    parents = ("",) + path[:-1]
    return "".join(_segment(k, p) for k, p in zip(path, parents, strict=True)).lstrip(".")


def find_drift(obj: dict) -> list[Drift]:
    entries = obj.get("metadata", {}).get("managedFields") or []
    synced: set[Path] = set()
    for e in entries:
        if e.get("manager") == SYNC_MANAGER:
            synced |= owned_paths(e.get("fieldsV1") or {})
    drift = []
    for i, e in enumerate(entries):
        manager = e.get("manager", "")
        if manager == SYNC_MANAGER or manager in SYSTEM_MANAGERS:
            continue
        if e.get("subresource") == "status":
            continue
        foreign = {
            p for p in owned_paths(e.get("fieldsV1") or {}) - synced if p and p[0] != "f:status"
        }
        if foreign:
            paths = sorted(format_path(p) for p in foreign)
            drift.append(Drift(manager, e.get("operation", ""), paths, i))
    return drift


def repair_plan(obj: dict) -> RepairPlan | None:
    """How to remove the first drifted manager's fields, or None when there is no drift.

    Server-side apply removes the fields a manager alone owns when that manager applies
    again without them, but only through its Apply entry. kubectl replace/patch record
    Update entries, so first flip the entry to Apply (the same move as kubectl's
    client-side-to-server-side apply upgrade; the "test" ops refuse if the entry moved),
    then apply an identity-only object as that manager. Fields it shares with
    verdict-sync keep verdict-sync as owner; fields only it owned are removed.
    """
    drift = find_drift(obj)
    if not drift:
        return None
    d = drift[0]
    base = f"/metadata/managedFields/{d.index}"
    patch = (
        []
        if d.operation == "Apply"
        else [
            {"op": "test", "path": f"{base}/manager", "value": d.manager},
            {"op": "test", "path": f"{base}/operation", "value": d.operation},
            {"op": "replace", "path": f"{base}/operation", "value": "Apply"},
        ]
    )
    meta = obj["metadata"]
    identity = {"name": meta["name"]}
    if meta.get("namespace"):
        identity["namespace"] = meta["namespace"]
    release = {"apiVersion": obj["apiVersion"], "kind": obj["kind"], "metadata": identity}
    return RepairPlan(d.manager, patch, release)


def _objects(doc: dict) -> list[dict]:
    return doc.get("items", []) if doc.get("kind", "").endswith("List") else [doc]


def _where(obj: dict) -> str:
    meta = obj.get("metadata", {})
    return f"{meta.get('namespace', '-')} {obj.get('kind')}/{meta.get('name')}"


def report(objects: list[dict]) -> int:
    found = 0
    for obj in objects:
        for d in find_drift(obj):
            found += 1
            print(
                f"{_where(obj)}: {len(d.paths)} field(s) owned by {d.manager} "
                f"({d.operation}), not by {SYNC_MANAGER}:"
            )
            for p in d.paths:
                print(f"    {p}")
    return found


def _kubectl(kubectl: list[str], *args: str) -> str:
    result = subprocess.run([*kubectl, *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def repair(objects: list[dict], kubectl: list[str]) -> int:
    """Repair each drifted object; return how many still drift afterwards."""
    left = 0
    with tempfile.TemporaryDirectory() as tmp:
        ident = f"{tmp}/object.json"
        for obj in objects:
            if not find_drift(obj):
                continue
            plan = None
            for _ in range(MAX_REPAIRS_PER_OBJECT):
                with open(ident, "w") as f:
                    json.dump(repair_plan(obj).release if plan is None else plan.release, f)
                live = json.loads(
                    _kubectl(kubectl, "get", "-f", ident, "-o", "json", "--show-managed-fields")
                )
                plan = repair_plan(live)
                if plan is None:
                    print(f"{_where(obj)}: no drift left")
                    break
                if plan.patch:
                    _kubectl(
                        kubectl, "patch", "-f", ident, "--type=json", "-p", json.dumps(plan.patch)
                    )
                _kubectl(
                    kubectl,
                    "apply",
                    "--server-side",
                    f"--field-manager={plan.manager}",
                    "-f",
                    ident,
                )
                print(f"{_where(obj)}: removed fields only {plan.manager} owned")
            else:
                print(f"{_where(obj)}: still drifting after {MAX_REPAIRS_PER_OBJECT} repairs")
                left += 1
    return left


def main(argv: list[str]) -> int:
    if argv[:1] == ["--repair"] and len(argv) >= 3:
        with open(argv[1]) as f:
            objects = _objects(json.load(f))
        try:
            return 1 if repair(objects, argv[2:]) else 0
        except RuntimeError as exc:
            print(f"repair failed: {exc}", file=sys.stderr)
            return 1
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 64
    with open(argv[0]) as f:
        return 1 if report(_objects(json.load(f))) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
