"""Find live fields that make sync cannot remove (drift between Git and the cluster).

Server-side apply removes a field that disappears from Git only when the applying
manager (verdict-sync) is its sole owner. A field also owned by another manager, for
example after `kubectl replace` (manager kubectl-replace) or `kubectl patch`, stays on
the live object, and `kubectl diff --server-side` shows no difference. So after each
apply, sync checks every synced object for fields owned by some other manager but not
by verdict-sync.

Ownership alone over-reports: an object whose managedFields were once cleared gets a
"before-first-apply" entry owning every defaulted field (dnsPolicy, probe thresholds,
...). So with --git, each such field counts only if its live value differs from the
Git object after API defaulting (a server-side dry-run create of a renamed copy), i.e.
only where live state really differs from Git.

Always ignored: the built-in control plane managers, the status subresource, fields the
API server allocates or maintains (Service clusterIP/clusterIPs, the namespace name
label) and the deployment revision annotation the controller maintains.

CLI (used by platform/sync.sh):
    python scripts/sync_drift.py [--repair] [--git <git.yaml>]... <live.json> [-- kubectl...]
        <live.json> is `kubectl get -o json --show-managed-fields` output (a List or one
        object); <git.yaml> the manifests sync applied (enables the value comparison).
        Prints each drifted object, manager and field; exits 1 on any drift.
        --repair removes the drifted fields (repair_plan) object by object, then exits 1
        only if drift is left. The kubectl command defaults to `kubectl`.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass

import yaml

SYNC_MANAGER = "verdict-sync"
MAX_REPAIRS_PER_OBJECT = 10  # one per foreign manager; more means something re-adds them
SYSTEM_MANAGERS = frozenset(
    {"kube-apiserver", "kube-controller-manager", "kube-scheduler", "kubelet"}
)

Path = tuple[str, ...]
MISSING = object()  # resolve(): the path does not exist in the object
REFERENCE_OF = "verdict/drift-reference-of"  # annotation on dry-run copies
IGNORED_PATHS = frozenset(
    {
        ("f:spec", "f:clusterIP"),  # allocated by the API server
        ("f:spec", "f:clusterIPs"),
        ("f:metadata", "f:annotations", "f:deployment.kubernetes.io/revision"),
        ("f:metadata", "f:labels", "f:kubernetes.io/metadata.name"),  # set by the API server
    }
)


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


def resolve(obj: object, path: Path) -> object:
    """The value at a managedFields path in an object, or MISSING."""
    cur = obj
    for key in path:
        kind, _, rest = key.partition(":")
        if kind == "f":
            if not isinstance(cur, dict) or rest not in cur:
                return MISSING
            cur = cur[rest]
        elif kind == "k":
            want = json.loads(rest)
            items = cur if isinstance(cur, list) else []
            match = [i for i in items if isinstance(i, dict) and _matches(i, want)]
            if not match:
                return MISSING
            cur = match[0]
        elif kind == "v":
            value = json.loads(rest)
            if not isinstance(cur, list) or value not in cur:
                return MISSING
            cur = value
        elif kind == "i":
            index = int(rest)
            if not isinstance(cur, list) or index >= len(cur):
                return MISSING
            cur = cur[index]
        else:
            return MISSING
    return cur


def _matches(item: dict, want: dict) -> bool:
    return all(item.get(k) == v for k, v in want.items())


def _ignored(path: Path) -> bool:
    if not path or path[0] == "f:status" or path in IGNORED_PATHS:
        return True
    return path[-1] in MAP_FIELDS  # the annotations/labels map itself, not a key in it


def _same_as_git(obj: dict, reference: dict | None, path: Path) -> bool:
    if reference is None:
        return False
    live = resolve(obj, path)
    return live is not MISSING and live == resolve(reference, path)


def find_drift(obj: dict, reference: dict | None = None) -> list[Drift]:
    """Fields another manager owns and verdict-sync does not. With `reference` (the Git
    object after API defaulting), only those whose live value differs from it.

    Contract: verify (P3, verify/drift.py) calls this too and relies on it having no
    false positives. Keep the signature find_drift(obj, reference=None) -> list[Drift]
    and the rule "with a reference, a field counts only if live differs from the
    defaulted Git object". Change either only together with verify.
    """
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
            p
            for p in owned_paths(e.get("fieldsV1") or {}) - synced
            if not _ignored(p) and not _same_as_git(obj, reference, p)
        }
        if foreign:
            paths = sorted(format_path(p) for p in foreign)
            drift.append(Drift(manager, e.get("operation", ""), paths, i))
    return drift


def repair_plan(obj: dict, reference: dict | None = None) -> RepairPlan | None:
    """How to remove the first drifted manager's fields, or None when there is no drift.

    Server-side apply removes the fields a manager alone owns when that manager applies
    again without them, but only through its Apply entry. kubectl replace/patch record
    Update entries, so first flip the entry to Apply (the same move as kubectl's
    client-side-to-server-side apply upgrade; the "test" ops refuse if the entry moved),
    then apply an identity-only object as that manager. Fields it shares with
    verdict-sync keep verdict-sync as owner; fields only it owned are removed.
    """
    drift = find_drift(obj, reference)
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


def _key(obj: dict) -> tuple[str, str, str]:
    meta = obj.get("metadata", {})
    return obj.get("kind", ""), meta.get("namespace", ""), meta.get("name", "")


def reference_copies(objects: list[dict]) -> list[dict]:
    """Renamed copies of the Git objects to dry-run create (the originals exist)."""
    copies = []
    for obj in objects:
        c = copy.deepcopy(obj)
        meta = c.setdefault("metadata", {})
        meta.setdefault("annotations", {})[REFERENCE_OF] = meta["name"]
        meta["name"] = f"{meta['name'][:52]}-drift-ref"
        for port in (c.get("spec") or {}).get("ports") or []:
            if isinstance(port, dict):
                port.pop("nodePort", None)  # a fixed nodePort is already taken
        copies.append(c)
    return copies


def index_references(copies: list[dict]) -> dict[tuple[str, str, str], dict]:
    """Map each (dry-run) copy back to its original's (kind, namespace, name)."""
    out = {}
    for c in copies:
        kind, ns, _ = _key(c)
        original = (c["metadata"].get("annotations") or {}).get(REFERENCE_OF)
        if original:
            out[(kind, ns, original)] = c
    return out


def defaulted_references(git_objects: list[dict], kubectl: list[str]) -> dict:
    """Git objects as the API server would store them (dry-run create of copies)."""
    copies = reference_copies(git_objects)
    created: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        for c in copies:  # one by one: one refusal must not lose the others
            path = f"{tmp}/ref.json"
            with open(path, "w") as f:
                json.dump(c, f)
            try:
                out = _kubectl(kubectl, "create", "--dry-run=server", "-o", "json", "-f", path)
                created.append(json.loads(out))
            except RuntimeError as exc:
                print(f"warning: no defaulted reference for {_where(c)}: {exc}", file=sys.stderr)
    return index_references(created)


def _where(obj: dict) -> str:
    meta = obj.get("metadata", {})
    return f"{meta.get('namespace', '-')} {obj.get('kind')}/{meta.get('name')}"


def report(objects: list[dict], references: dict | None = None) -> int:
    found = 0
    for obj in objects:
        ref = None if references is None else references.get(_key(obj))
        for d in find_drift(obj, ref):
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


def repair(objects: list[dict], kubectl: list[str], references: dict | None = None) -> int:
    """Repair each drifted object; return how many still drift afterwards."""
    left = 0
    with tempfile.TemporaryDirectory() as tmp:
        ident = f"{tmp}/object.json"
        for obj in objects:
            ref = None if references is None else references.get(_key(obj))
            if not find_drift(obj, ref):
                continue
            plan = None
            for _ in range(MAX_REPAIRS_PER_OBJECT):
                with open(ident, "w") as f:
                    json.dump(repair_plan(obj, ref).release if plan is None else plan.release, f)
                live = json.loads(
                    _kubectl(kubectl, "get", "-f", ident, "-o", "json", "--show-managed-fields")
                )
                plan = repair_plan(live, ref)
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


def _parse(argv: list[str]) -> tuple[bool, list[str], str, list[str]] | None:
    kubectl = ["kubectl"]
    if "--" in argv:
        cut = argv.index("--")
        argv, kubectl = argv[:cut], argv[cut + 1 :]
    do_repair, git_files, rest = False, [], list(argv)
    while rest and rest[0].startswith("--"):
        flag = rest.pop(0)
        if flag == "--repair":
            do_repair = True
        elif flag == "--git" and rest:
            git_files.append(rest.pop(0))
        else:
            return None
    if len(rest) != 1 or not kubectl:
        return None
    return do_repair, git_files, rest[0], kubectl


def main(argv: list[str]) -> int:
    parsed = _parse(argv)
    if parsed is None:
        print(__doc__, file=sys.stderr)
        return 64
    do_repair, git_files, live_path, kubectl = parsed
    with open(live_path) as f:
        objects = _objects(json.load(f))
    try:
        references = None
        if git_files:
            git_objects = []
            for name in git_files:
                with open(name) as f:
                    git_objects += [d for d in yaml.safe_load_all(f) if d]
            # Only objects with ownership drift need a reference (one dry-run each).
            suspects = {_key(o) for o in objects if find_drift(o)}
            references = defaulted_references(
                [g for g in git_objects if _key(g) in suspects], kubectl
            )
        if do_repair:
            return 1 if repair(objects, kubectl, references) else 0
        return 1 if report(objects, references) else 0
    except RuntimeError as exc:
        print(f"drift check failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
