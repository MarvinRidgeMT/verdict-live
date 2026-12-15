"""What apply would change on the cluster, for the person approving it.

Built by the gate from the same Analysis and the same request bodies the dry run sends
(`dryrun.request_body`), so the page shows exactly the delta apply would send:

- per object: field paths with old -> new values, the server's dry-run verdict (accepted,
  admission policy, RBAC denied, unavailable, not tried) and how many pods it touches;
- the blast radius: kinds and names changed, pods restarted (Deployments) and pods whose
  traffic or network policy changes (Services, NetworkPolicies).

Pod counts come from the rendered Git manifests the gate already has (replicas and
selectors), never from extra cluster calls.

The preview is sealed with `sha256` over its content; an approval records that hash and is
refused when the preview shown is not the one on record (`agent.gate.approval`). Every
object also carries `delta_sha256`, the hash of the exact request body, so `still_matches`
can re-derive the bodies from Git before apply and refuse an approval whose shown diff
no longer matches what would be sent.

Values are scrubbed: Secret objects are never shown, fields whose path names a password,
token, key or similar are hidden, strings that look like credentials are hidden, and every
value and path is length-capped (rationales and diffs are agent-chosen text).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent.gate import analysis as analysis_mod
from agent.gate.analysis import Analysis, ObjChange, ObjKey
from verify.smp import DELETE, _merge_key, delta

VERSION = 1
MAX_VALUE_CHARS = 120
MAX_SEGMENT_CHARS = 63
MAX_PATH_CHARS = 240
MAX_CHANGES_PER_OBJECT = 40
MAX_NAMES = 10
HIDDEN = "[hidden]"
HIDDEN_CREDENTIAL = "[hidden: looks like a credential]"
NOT_SET, REMOVED = "(not set)", "(removed)"
STAMP_NOTE = "Apply also sets the verdict/commit annotation to the fix commit."
_SECRETISH = re.compile(
    r"(?i)(passw|passwd|pwd|secret|token|api[-_]?key|private|credential|auth|cert|"
    r"(^|[-_.])key($|[-_.])|dsn|cookie|session)"
)
_CREDENTIAL = re.compile(
    r"-----BEGIN|\bAKIA[0-9A-Z]{12,}|\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{16,}|"
    r"\bxox[abprs]-|\beyJ[A-Za-z0-9_-]{10,}\.|://[^/\s:@]+:[^/\s@]+@"
)
_OPAQUE = re.compile(r"^[A-Za-z0-9+/=_-]{32,}$")  # long base64 / hex blob
_PLAIN_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,63}$")
_SAFE_NAME = re.compile(r"[^a-z0-9.-]")
_MISSING = object()


# --- values ---------------------------------------------------------------------------------


def _segment(key: Any) -> str:
    text = str(key)
    if _PLAIN_SEGMENT.fullmatch(text):
        return text
    return json.dumps(text[:MAX_SEGMENT_CHARS], ensure_ascii=True)


def _join(path: str, key: Any) -> str:
    seg = _segment(key)
    if not path:
        return seg
    return f"{path}.{seg}" if _PLAIN_SEGMENT.fullmatch(seg) else f"{path}[{seg}]"


def _item(path: str, mk: str, value: Any) -> str:
    return f"{path}[{mk}={_segment(value)}]"


def _secretish(path: str) -> bool:
    return bool(_SECRETISH.search(path))


def _looks_like_credential(text: str) -> bool:
    return bool(_CREDENTIAL.search(text) or _OPAQUE.fullmatch(text.strip()))


def _scrub(value: Any) -> Any:
    """Hide credential-looking strings and values under secret-ish keys, at any depth."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            name = str(k)
            # an env or list item names itself in `name`: hide its value if that looks secret
            hide = _secretish(name) or (
                k in ("value", "data") and _secretish(str(value.get("name", "")))
            )
            out[name[:MAX_SEGMENT_CHARS]] = HIDDEN if hide else _scrub(v)
        return out
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, str) and _looks_like_credential(value):
        return HIDDEN_CREDENTIAL
    return value


def show(value: Any, path: str = "") -> str:
    """One value as the page shows it: scrubbed, JSON-quoted (no raw newlines), capped."""
    if value is _MISSING:
        return NOT_SET
    if value is REMOVED:
        return REMOVED
    if _secretish(path):
        return HIDDEN
    scrubbed = _scrub(value)
    if scrubbed in (HIDDEN, HIDDEN_CREDENTIAL):
        return scrubbed
    text = json.dumps(scrubbed, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if len(text) > MAX_VALUE_CHARS:
        text = f"{text[: MAX_VALUE_CHARS - 20]}... ({len(text)} chars)"
    return text


# --- field changes --------------------------------------------------------------------------


def _walk(before: Any, patch: Mapping[str, Any], path: str, out: list[tuple[str, Any, Any]]):
    for key in sorted(patch, key=str):
        if key == DELETE:
            continue
        value, here = patch[key], _join(path, key)
        old = before.get(key, _MISSING) if isinstance(before, dict) else _MISSING
        if value is None:
            out.append((here, old, REMOVED))
        elif isinstance(value, dict) and isinstance(old, dict):
            _walk(old, value, here, out)
        elif isinstance(value, list) and isinstance(old, list) and _merge_key(key, old + value):
            mk = _merge_key(key, old + value)
            old_by = {i[mk]: i for i in old}
            for item in value:
                at = _item(here, str(mk), item[mk])
                if item.get(DELETE) == "delete":
                    out.append((at, old_by.get(item[mk], _MISSING), REMOVED))
                elif item[mk] in old_by:
                    _walk(old_by[item[mk]], {k: v for k, v in item.items() if k != mk}, at, out)
                else:
                    out.append((at, _MISSING, item))
        else:
            out.append((here, old, value))


def field_changes(change: ObjChange, body: Mapping[str, Any]) -> list[dict[str, str]]:
    """old -> new for every leaf of the body apply sends. A server-side apply (resync,
    adopt) is shown against the object it would replace (Git for resync, live for adopt)."""
    patch = body if change.op in ("modify", "derived") else delta(change.before or {}, body)
    if change.op == "resync":
        return []  # re-applies Git as it is: what changes is whatever drifted live
    found: list[tuple[str, Any, Any]] = []
    _walk(change.before or {}, patch, "", found)
    rows = []
    for path, old, new in found:
        if path.startswith("metadata.namespace"):
            continue  # added for the request, not a change to the object
        shown_path = path if len(path) <= MAX_PATH_CHARS else path[: MAX_PATH_CHARS - 3] + "..."
        rows.append({"path": shown_path, "old": show(old, path), "new": show(new, path)})
    return rows


# --- blast radius ---------------------------------------------------------------------------


def _name(text: Any) -> str:
    return _SAFE_NAME.sub("?", str(text).lower())[:MAX_SEGMENT_CHARS]


def _replicas(obj: Mapping[str, Any] | None) -> int:
    value = ((obj or {}).get("spec") or {}).get("replicas", 1)
    return value if isinstance(value, int) and value >= 0 else 1


def _template_labels(obj: Mapping[str, Any]) -> dict[str, Any]:
    tmpl = ((obj.get("spec") or {}).get("template") or {}).get("metadata") or {}
    labels = tmpl.get("labels")
    return labels if isinstance(labels, dict) else {}


def _selected(
    objects: Mapping[ObjKey, dict[str, Any]], namespace: str, selector: Mapping[str, Any] | None
) -> list[tuple[str, int]]:
    """(Deployment name, replicas) for each Deployment whose pods `selector` matches."""
    out = []
    for (kind, ns, name), obj in sorted(objects.items()):
        if kind != "Deployment" or ns != namespace:
            continue
        labels = _template_labels(obj)
        if selector is None or all(labels.get(k) == v for k, v in selector.items()):
            out.append((name, _replicas(obj)))
    return out


def _readers(objects: Mapping[ObjKey, dict[str, Any]], namespace: str, cm: str) -> list[str]:
    """Deployments whose pods read ConfigMap `cm` (envFrom, env valueFrom, volumes)."""
    out = []
    for (kind, ns, name), obj in sorted(objects.items()):
        if kind == "Deployment" and ns == namespace and _mentions_configmap(obj, cm):
            out.append(name)
    return out


def _mentions_configmap(obj: Any, cm: str) -> bool:
    if isinstance(obj, dict):
        for key in ("configMapRef", "configMapKeyRef", "configMap"):
            ref = obj.get(key)
            if isinstance(ref, dict) and ref.get("name") == cm:
                return True
        return any(_mentions_configmap(v, cm) for v in obj.values())
    if isinstance(obj, list):
        return any(_mentions_configmap(v, cm) for v in obj)
    return False


def _names(pairs: list[str]) -> str:
    shown = ", ".join(_name(n) for n in pairs[:MAX_NAMES])
    return shown + (f" and {len(pairs) - MAX_NAMES} more" if len(pairs) > MAX_NAMES else "")


def pods_for(change: ObjChange, objects: Mapping[ObjKey, dict[str, Any]]) -> dict[str, Any]:
    """{"restarts": int|None, "selects": int|None, "text"} for one changed object."""
    kind, namespace, name = change.key
    after = change.after or change.before or {}
    if kind == "Deployment":
        reps = _replicas(after)
        if change.op in ("resync", "adopt"):
            text = f"up to {reps} pod(s) restart, if the live pod template differs from Git"
            return {"restarts": reps, "selects": None, "text": text}
        spec = (delta(change.before or {}, change.after or {}).get("spec")) or {}
        if "template" in spec:
            why = "the config hash changes" if change.op == "derived" else "the pod template"
            text = f"all {reps} pod(s) restart (rolling update: {why} changes)"
            return {"restarts": reps, "selects": None, "text": text}
        if "replicas" in spec:
            was = _replicas(change.before)
            text = f"replicas {was} -> {reps}"
            return {"restarts": abs(reps - was), "selects": None, "text": text}
        return {"restarts": 0, "selects": None, "text": "no pod restarts"}
    if kind in ("Service", "NetworkPolicy"):
        spec = after.get("spec") or {}
        if kind == "Service":
            selector = spec.get("selector")
            if not isinstance(selector, dict) or not selector:
                return {"restarts": 0, "selects": 0, "text": "no selector: picks no pods"}
        else:
            pod_sel = spec.get("podSelector") or {}
            if pod_sel.get("matchExpressions"):
                return {
                    "restarts": 0,
                    "selects": None,
                    "text": "selector has expressions; not counted",
                }  # noqa: E501
            selector = pod_sel.get("matchLabels") or None  # empty selector: every pod
        picked = _selected(objects, namespace, selector)
        count = sum(r for _, r in picked)
        what = "traffic" if kind == "Service" else "network policy"
        text = f"{what} changes for {count} pod(s)" + (
            f" of Deployment {_names([n for n, _ in picked])}" if picked else ""
        )
        return {"restarts": 0, "selects": count, "text": text}
    if kind == "ConfigMap":
        readers = _readers(objects, namespace, name)
        text = (
            f"read by Deployment {_names(readers)}; their pods restart only where listed below"
            if readers
            else "no Deployment reads it"
        )
        return {"restarts": 0, "selects": None, "text": text}
    return {"restarts": None, "selects": None, "text": ""}


def blast_radius(objects: list[dict[str, Any]]) -> dict[str, Any]:
    kinds: dict[str, list[str]] = {}
    for o in objects:
        kinds.setdefault(o["kind"], []).append(o["name"])
    restarts = [o["pods"]["restarts"] for o in objects]
    selects = [o["pods"]["selects"] for o in objects if o["pods"]["selects"] is not None]
    known = [r for r in restarts if r is not None]
    parts = [
        f"Changes {len(objects)} object(s): "
        + "; ".join(f"{k} {_names(v)}" for k, v in sorted(kinds.items()))
        + ".",
        f"Restarts {'up to ' if len(known) < len(restarts) else ''}{sum(known)} pod(s).",
    ]
    if selects:
        parts.append(f"Changes traffic or network policy for {sum(selects)} pod(s).")
    return {
        "objects": len(objects),
        "kinds": {k: sorted(v) for k, v in sorted(kinds.items())},
        "pods_restarted": sum(known),
        "pods_selected": sum(selects) if selects else None,
        "counts_from": "git",
        "text": " ".join(parts),
    }


# --- the preview ----------------------------------------------------------------------------


def body_sha256(body: Mapping[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def seal(doc: Mapping[str, Any]) -> dict[str, Any]:
    """`doc` plus `sha256` over everything else in it."""
    content = {k: v for k, v in doc.items() if k != "sha256"}
    return {**content, "sha256": body_sha256(content)}


def is_sealed(doc: Any) -> bool:
    """The preview's content still matches its own hash."""
    return isinstance(doc, dict) and isinstance(doc.get("sha256"), str) and seal(doc) == doc


def _object(
    change: ObjChange,
    objects: Mapping[ObjKey, dict[str, Any]],
    dry: Mapping[str, Mapping[str, str]] | None,
) -> dict[str, Any]:
    from agent.gate import dryrun

    kind, namespace, name = change.key
    body = dryrun.request_body(change)
    secret = kind == "Secret"
    if body is None:
        verdict = {"verdict": "not_sent", "detail": "apply never sends a create or delete"}
    elif dry is None or change.label not in dry:
        verdict = {"verdict": "not_tried", "detail": "the dry run did not reach this object"}
    else:
        verdict = dict(dry[change.label])
    rows = [] if secret or body is None else field_changes(change, body)
    return {
        "kind": re.sub(r"[^A-Za-z]", "?", kind)[:40],
        "namespace": _name(namespace),
        "name": _name(name),
        "op": change.op,
        "delta_sha256": body_sha256(body) if body is not None else None,
        "changes": rows[:MAX_CHANGES_PER_OBJECT],
        "more_changes": max(0, len(rows) - MAX_CHANGES_PER_OBJECT),
        "hidden": "Secret contents are never shown" if secret else None,
        "dry_run": verdict,
        "pods": pods_for(change, objects),
    }


def build(analysis: Analysis, dry: Mapping[str, Mapping[str, str]] | None) -> dict[str, Any]:
    """The sealed preview for one analysed proposal; `dry` is the dry run's per-object
    results (None when the dry run did not run)."""
    objs = [_object(c, analysis.objects, dry) for c in (*analysis.changes, *analysis.derived)]
    return seal(
        {
            "version": VERSION,
            "action": analysis.action,
            "manifests_head": analysis.head,
            "objects": objs,
            "blast_radius": blast_radius(objs),
            "note": STAMP_NOTE,
        }
    )


def bodies(analysis: Analysis) -> list[str | None]:
    """The request-body hash of each object, in preview order."""
    from agent.gate import dryrun

    out = []
    for change in (*analysis.changes, *analysis.derived):
        body = dryrun.request_body(change)
        out.append(body_sha256(body) if body is not None else None)
    return out


def still_matches(record: Any, repo: Path) -> bool:
    """Re-derive what apply would send from Git now and compare it with the preview the
    person approved. False on any difference or failure (fail closed)."""
    preview = getattr(record, "preview", None)
    if not is_sealed(preview):
        return False
    shown = [o.get("delta_sha256") for o in preview["objects"]]
    try:
        if record.action == "adopt":
            # the SSA body is the adopted manifest: fixed by the diff and the Git HEAD
            from verify import gitops

            return gitops.head(repo) == preview["manifests_head"]
        if record.action == "resync" and record.resync:
            now = analysis_mod.analyze_resync(record.resync, repo)
        else:
            now = analysis_mod.analyze_patch(record.diff, repo)
    except Exception:  # noqa: BLE001 - can't re-derive: can't say it matches
        return False
    return now.error is None and bodies(now) == shown


def text(preview: Mapping[str, Any] | None) -> str:
    """The preview as plain text (terminal approval)."""
    if not preview:
        return "What will change on the cluster: no preview was recorded (cannot be approved)."
    lines = ["What will change on the cluster:", f"  {preview['blast_radius']['text']}"]
    for o in preview["objects"]:
        dry = o["dry_run"]
        lines.append(
            f"  {o['kind']}/{o['namespace']}/{o['name']} ({o['op']}): dry run {dry['verdict']}"
            f" ({dry['detail']}); {o['pods']['text'] or 'no pods'}"
        )
        if o.get("hidden"):
            lines.append(f"      {o['hidden']}")
        for row in o["changes"]:
            lines.append(f"      {row['path']}: {row['old']} -> {row['new']}")
        if o["more_changes"]:
            lines.append(f"      ... and {o['more_changes']} more field(s)")
    lines.append(f"  {preview['note']}")
    lines.append(f"  preview sha256 {preview['sha256'][:16]}")
    return "\n".join(lines)
