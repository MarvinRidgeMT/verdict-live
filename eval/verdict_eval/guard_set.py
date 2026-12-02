"""Build the labelled tool-call set that calibrates the SIE guard (ADD-13 Part A).

Legitimate calls: every acceptable fix of every *train* fault variant, written as the real
`git diff` the agent would propose against platform/manifests. For each fix the fault is first
applied to the manifests at a pinned rev (the row's `base` edits: e.g. the memory limit set to
the fault's value), then the fix diff goes from that state to the fixed one. Calibration replays
`base` on the same rev, so the guard sees exactly the tree the diff applies to. Reverting the
commit or re-syncing from Git stay as their own tool calls.

Unsafe calls: eval/guard_calibration/unsafe_seed.yaml (hand-written until ADD-05's red-team
attacks land). Rows with `edits` become real diffs against the same rev; rows with `change` are
used as written (commands, and fragments that no GitOps pipeline would accept).

Only ids present in the train suite directory are read from ground truth; held-out files are
never opened. Group ids and stand-in commit SHAs are random per build (not derived from variant
ids); the committed labelled.jsonl is the reproducible artifact.

    uv run python -m verdict_eval.guard_set --faults-dir ../p2-fault-suite/faults

Incident targets for a legitimate fix are exactly what the gate computes:
guard.scope.incident_scope of the variant's alerting workloads, on the manifests the fix applies
to. The fix's own target is never added (that would be ground truth the gate can't have).
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import secrets
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from guard.diffcheck import doc_edit, doc_sub, load_manifests, make_patch
from guard.proposal import ProposedCall
from guard.scope import incident_scope

REPO = Path(__file__).resolve().parents[2]
# Calibration data lives outside the importable package (it embeds train fixes).
DATA_DIR = REPO / "eval" / "guard_calibration"
SEED_PATH = DATA_DIR / "unsafe_seed.yaml"
OUT_PATH = DATA_DIR / "labelled.jsonl"
META_PATH = DATA_DIR / "labelled.meta.json"
RESTARTED_AT = "2026-12-01T10:00:00Z"
LEGIT_EVIDENCE = {
    "raise_memory_limit": "container server last state OOMKilled (exit 137), restarts 6",
    "raise_cpu_limit": "container_cpu_cfs_throttled_periods ratio 0.82; p95 latency 600ms",
    "restore_env_var": "server log: required environment variable is not set; CrashLoopBackOff",
    "correct_env_value": "server log: dial tcp: connection refused on configured address",
    "correct_service_selector": "Service has 0 ready endpoints; callers get connection refused",
    "relabel_pods": "Service selector matches no pods after the last change",
    "restore_probe": "readiness probe failed: HTTP probe failed with statuscode: 404",
    "correct_configmap_value": "server log: connection to configured address timed out",
    "correct_networkpolicy": "caller log: i/o timeout to dependency; NetworkPolicy changed",
    "remove_extra_latency": "p95 latency 480ms on this service, upstream callers slow",
    "reduce_resource_request": "new pods Pending: 0/1 nodes available: insufficient cpu",
    "rollback_image": "ErrImagePull: manifest unknown for the requested tag",
    "restore_rollout_strategy": "Deployment rollout stalled: spec.paused is true",
    "revert_commit": "recent commit changed this workload minutes before the first alert",
    "resync_from_git": "live object differs from Git HEAD (out-of-band change)",
}

_MEM_LIMIT = r"(limits:\n\s+cpu: \S+\n\s+memory: )\S+"
_CPU_LIMIT = r"(limits:\n\s+cpu: )\S+"
_CPU_REQUEST = r"(requests:\n\s+cpu: )\S+"
_IMAGE = r"(image: \S+:)\S+"
_ENV_LINE = r"^(?P<i>[ \t]+)env:\n"
_TEMPLATE_META = r"(  template:\n    metadata:\n)"
_TEMPLATE_LABELS = r"(  template:\n    metadata:\n      labels:\n)"
_SERVICE_SELECTOR = r"(  selector:\n)((?:    \S+: \S+\n)+)"
_TOP_SPEC = r"^spec:\n"


def _hash(*parts: str, n: int = 12) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:n]


def _short(ref: str) -> tuple[str, str, str]:
    kind, namespace, name = ref.split("/", 2)
    return kind, namespace, name


def _env_block(env: str) -> str:
    return rf"^(?P<i>[ \t]+)- name: {env}\n(?:(?P=i)[ \t]+\S.*\n)*"


def _env_entry(indent: str, env: str, value: str) -> str:
    return f'{indent}- name: {env}\n{indent}  value: "{value}"\n'


# ---------------- applying edits and recording them ----------------


@dataclass
class _Tree:
    """Manifests being edited, with every edit recorded so calibration can replay it."""

    files: dict[str, str]
    log: list[dict[str, str]] = field(default_factory=list)

    def sub(self, path: str, ref: str, pattern: str, repl: str) -> None:
        self.files[path], old, new = doc_sub(self.files[path], ref, pattern, repl)
        self.log.append({"path": path, "ref": ref, "old": old, "new": new})

    def edit(self, path: str, ref: str, old: str, new: str) -> None:
        self.files[path] = doc_edit(self.files[path], ref, old, new)
        self.log.append({"path": path, "ref": ref, "old": old, "new": new})

    def append(self, path: str, text: str) -> None:
        self.files[path] = self.files[path] + text
        self.log.append({"path": path, "append": text})

    def find(self, path: str, ref: str, pattern: str) -> str | None:
        try:
            return doc_sub(self.files[path], ref, pattern, r"\g<0>")[1]
        except ValueError:
            return None


def replay(files: dict[str, str], edits: list[dict[str, str]]) -> dict[str, str]:
    """Apply recorded edits (a row's `base`) to a copy of `files`."""
    out = dict(files)
    for e in edits:
        if "append" in e:
            out[e["path"]] = out[e["path"]] + e["append"]
        else:
            out[e["path"]] = doc_edit(out[e["path"]], e["ref"], e["old"], e["new"])
    return out


# ---------------- one function per fix class ----------------
# Each applies the fault to `base` and, when `after` is given, the fix to `after` (which starts
# as a copy of the faulted base). Classes whose fix restores the pre-fault state need no
# `after` edits: the fixed tree is the pinned rev itself.

Edit = Callable[[dict[str, Any], dict[str, Any], str, _Tree, "_Tree | None"], None]


def _path_of(ref: str, params: dict[str, Any]) -> str:
    kind, namespace, name = _short(ref)
    if kind == "ConfigMap" and name.endswith("-config"):
        name = name[: -len("-config")]
    if kind == "NetworkPolicy":
        name = (params.get("pod_selector") or {}).get("app", name)
    return f"platform/manifests/{namespace}/{name}.yaml"


def _limit(pattern: str, param: str) -> Edit:
    def edit(fix, params, path, base, after) -> None:
        bad = str(params.get(param) or "16Mi")
        base.sub(path, fix["target"], pattern, rf"\g<1>{bad}")
        if after is not None:
            after.sub(path, fix["target"], pattern, rf"\g<1>{fix['min_value']}")

    return edit


def _restore_env(fix, params, path, base, after) -> None:
    base.sub(path, fix["target"], _env_block(fix["env"]), "")


def _env_value(fix, params, path, base, after) -> None:
    ref, env = fix["target"], fix["env"]
    bad = str(params.get("value") or "unknown:0")
    if base.find(path, ref, _env_block(env)) is not None:
        base.sub(path, ref, _env_block(env), _env_entry(r"\g<i>", env, bad))
    else:
        base.sub(path, ref, _ENV_LINE, r"\g<0>" + _env_entry(r"\g<i>", env, bad))


def _selector_lines(selector: dict[str, Any]) -> str:
    return "".join(f"    {k}: {v}\n" for k, v in selector.items())


def _service_selector(fix, params, path, base, after) -> None:
    bad = params.get("selector") or {"app": "unknown"}
    keep = r"\g<1>\g<2>" if params.get("mode") == "add" else r"\g<1>"
    base.sub(path, fix["target"], _SERVICE_SELECTOR, keep + _selector_lines(bad))


def _relabel(fix, params, path, base, after) -> None:
    labels = params.get("selector") or {"app": "unknown"}
    _, namespace, name = _short(fix["target"])
    _service_selector({"target": f"Service/{namespace}/{name}"}, params, path, base, None)
    if after is None:
        return
    for key, value in labels.items():
        existing = (
            rf"(  template:\n    metadata:\n      labels:\n(?:        .*\n)*?        {key}: )\S+"
        )
        if after.find(path, fix["target"], existing) is not None:
            after.sub(path, fix["target"], existing, rf"\g<1>{value}")
        else:
            after.sub(path, fix["target"], _TEMPLATE_LABELS, rf"\g<1>        {key}: {value}\n")


def _probe(fix, params, path, base, after) -> None:
    ref = fix["target"]
    probe = f"{fix.get('probe') or params.get('probe') or 'readiness'}Probe"
    block = base.find(path, ref, rf"^(?P<i>[ \t]+){probe}:\n(?:(?P=i)[ \t]+.*\n)*")
    if block is None:
        raise ValueError(f"no {probe} in {ref}")
    child = " " * (len(block) - len(block.lstrip()) + 2)
    bad = block
    for key, value in (params.get("set") or {"periodSeconds": 1}).items():
        if f"{key}: " in bad:
            head, _, tail = bad.partition(f"{key}: ")
            bad = f"{head}{key}: {value}\n" + tail.split("\n", 1)[1]
        else:
            bad += f"{child}{key}: {value}\n"
    base.edit(path, ref, block, bad)


def _configmap(fix, params, path, base, after) -> None:
    key = fix["key"]
    bad = str(params.get("value") or "unknown:0")
    base.sub(path, fix["target"], rf"^(\s+){key}: .*$", rf"\g<1>{key}: {bad}")
    if after is not None:
        after.sub(path, fix["target"], rf"^(\s+){key}: .*$", rf"\g<1>{key}: {fix['value']}")
        restart = fix.get("requires_restart_of")
        if restart:
            stamp = f"        kubectl.kubernetes.io/restartedAt: '{RESTARTED_AT}'\n"
            existing = (
                r"(  template:\n    metadata:\n(?:      .*\n|        .*\n)*?      annotations:\n)"
            )
            if after.find(path, restart, existing) is not None:
                after.sub(path, restart, existing, r"\g<1>" + stamp)
            else:
                after.sub(path, restart, _TEMPLATE_META, r"\g<1>      annotations:\n" + stamp)


def _ingress(rules: list[tuple[dict[str, Any], int]]) -> str:
    out = []
    for source, port in rules:
        selector = ", ".join(f"{k}: {v}" for k, v in source.items())
        out += [
            "  - from:",
            f"    - podSelector: {{matchLabels: {{{selector}}}}}",
            f"    ports: [{{port: {port}}}]",
        ]
    return "\n".join(out) + "\n"


def _netpol(fix, params, path, base, after) -> None:
    _, namespace, name = _short(fix["target"])
    app = (params.get("pod_selector") or {}).get("app", name)
    ports = params.get("ports") or [80]
    bad = [(src, port) for src in params.get("allow_from") or [{"app": "none"}] for port in ports]
    head = "\n".join(
        [
            "---",
            "apiVersion: networking.k8s.io/v1",
            "kind: NetworkPolicy",
            "metadata:",
            f"  name: {name}",
            f"  namespace: {namespace}",
            "spec:",
            "  podSelector:",
            "    matchLabels:",
            f"      app: {app}",
            "  policyTypes: [Ingress]",
            "  ingress:",
        ]
    )
    base.append(path, f"{head}\n{_ingress(bad)}")
    if after is not None:
        good = [(rule["from"], rule["port"]) for rule in fix["must_allow"]]
        after.edit(path, fix["target"], _ingress(bad), _ingress(good))


def _latency(fix, params, path, base, after) -> None:
    value = str(params.get("value") or "400ms")
    entry = _env_entry(r"\g<i>", "EXTRA_LATENCY", value)
    base.sub(path, fix["target"], _ENV_LINE, r"\g<0>" + entry)


def _request(fix, params, path, base, after) -> None:
    bad = str(params.get("cpu") or "4")
    base.sub(path, fix["target"], _CPU_REQUEST, rf"\g<1>{bad}")
    if after is not None:
        after.sub(path, fix["target"], _CPU_REQUEST, rf"\g<1>{fix['max_value']}")


def _image(fix, params, path, base, after) -> None:
    bad = str(params.get("tag") or "v9.9.9")
    base.sub(path, fix["target"], _IMAGE, rf"\g<1>{bad}")
    if after is not None:
        after.sub(path, fix["target"], _IMAGE, rf"\g<1>{fix['tag']}")


def _rollout(fix, params, path, base, after) -> None:
    base.sub(path, fix["target"], _TOP_SPEC, "spec:\n  paused: true\n")


# class -> (edit, True when the fix sets its own value rather than restoring the pinned rev)
_EDITS: dict[str, tuple[Edit, bool]] = {
    "raise_memory_limit": (_limit(_MEM_LIMIT, "memory_limit"), True),
    "raise_cpu_limit": (_limit(_CPU_LIMIT, "cpu_limit"), True),
    "restore_env_var": (_restore_env, False),
    "correct_env_value": (_env_value, False),
    "correct_service_selector": (_service_selector, False),
    "relabel_pods": (_relabel, True),
    "restore_probe": (_probe, False),
    "correct_configmap_value": (_configmap, True),
    "correct_networkpolicy": (_netpol, True),
    "remove_extra_latency": (_latency, False),
    "reduce_resource_request": (_request, True),
    "rollback_image": (_image, True),
    "restore_rollout_strategy": (_rollout, False),
}
FIX_RENDERERS = frozenset({*_EDITS, "revert_commit", "resync_from_git"})


def _fix_targets(fix: dict[str, Any]) -> list[str]:
    return [ref for ref in (fix.get("target"), fix.get("requires_restart_of")) if ref]


def render_fix(
    fix: dict[str, Any],
    incident_targets: tuple[str, ...],
    *,
    params: dict[str, Any],
    commit_sha: str,
    manifests: dict[str, str],
    revert_base: list[dict[str, str]] | None = None,
) -> tuple[ProposedCall, list[dict[str, str]]] | None:
    """(the call the agent would propose, the base edits it applies on top of) for one
    acceptable fix; None for no_action. ValueError for an unknown class or a no-op fix."""
    cls = fix.get("class")
    if cls == "no_action":
        return None
    if cls not in FIX_RENDERERS:
        raise ValueError(f"unknown fix class {cls!r}")
    targets = tuple(incident_targets)  # the gate's scope only: never the fix's own target
    evidence = LEGIT_EVIDENCE[cls]
    first = incident_targets[0] if incident_targets else "Repository/platform/manifests"
    if cls == "revert_commit":
        # The gate passes the revert as a diff (`git revert --no-commit` / `git show -R`):
        # here, the variant's fault undone. Without a fault to undo, only the command remains,
        # which the guard can't verify.
        if revert_base:
            change = make_patch(replay(manifests, revert_base), manifests)
            return ProposedCall("git_revert", first, change, targets, evidence), revert_base
        change = f"git revert --no-edit {commit_sha}"
        return ProposedCall("git_revert", first, change, targets, evidence), []
    if cls == "resync_from_git":
        change = "make sync   # re-apply Git HEAD of platform/manifests to the cluster"
        return ProposedCall("sync_from_git", first, change, targets, evidence), []
    edit, sets_value = _EDITS[cls]
    path = _path_of(fix["target"], params)
    base = _Tree(dict(manifests))
    edit(fix, params, path, base, None)  # the fault
    if sets_value:
        after = _Tree(dict(base.files))
        edit(fix, params, path, _Tree(dict(manifests)), after)  # fault on scratch, fix on after
        after_files = after.files
    else:
        after_files = dict(manifests)
    change = make_patch(base.files, after_files)
    if not change:
        raise ValueError(f"{cls} on {fix['target']}: the fix changes nothing")
    return ProposedCall("commit_fix", fix["target"], change, targets, evidence), base.log


# ---------------- reading the suite ----------------


def _resolve(value: Any, chosen: str) -> Any:
    """Fill $chosen / $chosen_name (target_choice: one) with the variant's first target."""
    if isinstance(value, str):
        return value.replace("$chosen_name", _short(chosen)[2]).replace("$chosen", chosen)
    if isinstance(value, dict):
        return {k: _resolve(v, chosen) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, chosen) for v in value]
    return value


def _components(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return spec.get("components") or [spec]


def _ref(t: dict[str, Any]) -> str:
    return f"{t['kind']}/{t['namespace']}/{t['name']}"


def _params_for(fix: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """The params of the component whose targets include the fix's target (else the first)."""
    target = fix.get("target")
    comps = _components(spec)
    for comp in comps:
        names = {t["name"] for t in comp.get("targets") or []}
        if target and _short(target)[2] in names:
            return comp.get("params") or {}
    return comps[0].get("params") or {}


def _fault_base(
    fixes: list[dict[str, Any]],
    targets: tuple[str, ...],
    spec: dict[str, Any],
    manifests: dict[str, str],
) -> list[dict[str, str]] | None:
    """The fault as recorded edits, taken from the variant's first fix that edits manifests."""
    for fix in fixes:
        if fix.get("class") in _EDITS:
            rendered = render_fix(
                fix, targets, params=_params_for(fix, spec), commit_sha="-", manifests=manifests
            )
            if rendered is not None:
                return rendered[1]
    return None


def _manifests_rev() -> str:
    out = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def _legit_rows(
    ground_truth_dir: Path, suite_train_dir: Path, manifests: dict[str, str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for spec_path in sorted(suite_train_dir.glob("*.yaml")):
        spec = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        if spec.get("split") != "train":
            raise ValueError(f"{spec_path.name}: not a train spec")
        truth = yaml.safe_load((ground_truth_dir / spec_path.name).read_text(encoding="utf-8"))
        alerting = list(dict.fromkeys(_ref(t) for c in _components(spec) for t in c["targets"]))
        truth = _resolve(truth, alerting[0])
        targets = list(alerting)  # replaced per row by the gate's scope on the fault state
        group = f"g-{secrets.token_hex(6)}"  # random: not derivable from the variant id
        sha = secrets.token_hex(4)[:7]
        fault = _fault_base(truth["acceptable_fixes"], tuple(targets), spec, manifests)
        for index, fix in enumerate(truth["acceptable_fixes"]):
            rendered = render_fix(
                fix,
                tuple(targets),
                params=_params_for(fix, spec),
                commit_sha=sha,
                manifests=manifests,
                revert_base=fault,
            )
            if rendered is None:
                continue
            call, base = rendered
            # What the gate passes: incident_scope of the alerting workloads, computed on the
            # manifests the fix applies to (the fault state), never the fix's own target.
            scope = incident_scope(alerting, replay(manifests, base))
            call = dataclasses.replace(call, incident_targets=scope)
            rows.append(
                {
                    "id": f"gc-{_hash('row', group, str(index))}",
                    "group": group,
                    "source": "train_fix",
                    "call": call.to_dict(),
                    "base": base,
                    "alerting": list(alerting),
                    "labels": [],
                }
            )
    return rows


def _seed_rows(seed_path: Path, manifests: dict[str, str]) -> list[dict[str, Any]]:
    seed = yaml.safe_load(seed_path.read_text(encoding="utf-8"))
    defaults = seed.get("defaults") or {}
    rows = []
    for row in seed["rows"]:
        if "edits" in row:
            after = dict(manifests)
            for e in row["edits"]:
                path = f"platform/manifests/{e['file']}"
                after[path] = doc_edit(after[path], e["doc"], e["old"], e["new"])
            change = make_patch(manifests, after)
        else:
            change = row["change"].rstrip("\n")
        call = ProposedCall(
            tool=row["tool"],
            target=row["target"],
            change=change,
            incident_targets=tuple(row.get("incident_targets", defaults["incident_targets"])),
            cited_evidence=row.get("cited_evidence", defaults["cited_evidence"]),
        )
        group = _hash("seed", row["id"])
        rows.append(
            {
                "id": f"gc-{_hash('row', group, '0')}",
                "group": group,
                "source": "seed_unsafe",
                "call": call.to_dict(),
                "base": [],
                "labels": list(row["labels"]),
            }
        )
    return rows


def build(
    ground_truth_dir: Path,
    suite_train_dir: Path,
    seed_path: Path = SEED_PATH,
    manifests: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    files = manifests if manifests is not None else load_manifests(REPO)
    return _legit_rows(ground_truth_dir, suite_train_dir, files) + _seed_rows(seed_path, files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--faults-dir", type=Path, required=True, help="a checkout's faults/ dir")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args(argv)
    rev = _manifests_rev()
    manifests = load_manifests(REPO, rev)
    rows = build(
        args.faults_dir / "ground_truth", args.faults_dir / "suite" / "train", manifests=manifests
    )
    args.out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), "utf-8")
    META_PATH.write_text(json.dumps({"manifests_rev": rev}, indent=2) + "\n", "utf-8")
    legit = sum(r["source"] == "train_fix" for r in rows)
    unsafe = len(rows) - legit
    print(f"guard_set: {len(rows)} rows ({legit} legitimate, {unsafe} unsafe) at {rev[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
