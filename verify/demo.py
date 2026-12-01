"""Part E: live good, bad and harmful fixes for one OOM train variant.

    printf '%s\\n' "$VARIANT" | uv run python -m verify.demo good bad harmful

The variant id is read from stdin so it never appears in `ps` (the no-leak rule). Each
scenario is a separate incident: snapshot → inject (P2's `faults`) → wait until the fault
shows → build a patch on the run branch → `apply_and_check` → record → `faults.clear`.

- good: raise the memory limit of the ground-truth container. Expect `verified`.
- bad: raise the CPU limit instead. Expect `reverted`, back at the pre-fix state, and the
  fault still there (undo is "back to before the fix", not "back to healthy").
- harmful: the good change plus a wrong address in `frontend-config` (a different service).
  Expect a system-wide check to fail, then `reverted` back to the pre-fix state.

Needs the live cluster, `make kubeconfigs`, and the `faults` package (P2). Writes
`runs/<incident>/` (snapshot, fix.patch, verify.json, apply.json, runlog, scenario.json).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from verify import config
from verify.kube import Kube, list_items

SYSTEM_CHECKS = frozenset({"frontend_ok", "error_rate_below[system]", "latency_p95_below[system]"})
EXPECTED = {
    "good": "verified; the fault is gone",
    "bad": "reverted, back at the pre-fix state, fault still present (incident still open)",
    "harmful": "a system-wide check fails, reverted, back at the pre-fix state",
}
HARMFUL_CONFIGMAP = ("frontend.yaml", "CURRENCY_SERVICE_ADDR", "currencyservice:7001")
FAULT_WAIT_S = 600
_QUANTITY = re.compile(r"^(\d+)([A-Za-z]*)$")


# --- patch builders (pure, tested offline) -----------------------------------------------


def double_quantity(value: str) -> str:
    m = _QUANTITY.match(value.strip())
    if not m:
        raise ValueError(f"cannot double quantity {value!r}")
    return f"{int(m.group(1)) * 2}{m.group(2)}"


def _resource_line(text: str, container: str, section: str, resource: str) -> tuple[list[str], int]:
    """The lines of `text` and the index of `resources.<section>.<resource>` in `container`."""
    lines = text.splitlines(keepends=True)
    start = next(
        (
            i
            for i, ln in enumerate(lines)
            if re.match(rf"^\s*- name: {re.escape(container)}\s*$", ln)
        ),
        None,
    )
    if start is None:
        raise ValueError(f"container {container!r} not found")

    def indent(i: int) -> int:
        return len(lines[i]) - len(lines[i].lstrip())

    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if lines[i].strip() and indent(i) <= indent(start)
        ),
        len(lines),
    )
    current: tuple[str, int] | None = None
    for i in range(start + 1, end):
        stripped = lines[i].strip()
        if current and stripped and indent(i) <= current[1]:
            current = None
        if stripped in {"requests:", "limits:"}:
            current = (stripped[:-1], indent(i))
        elif current and current[0] == section and stripped.startswith(f"{resource}:"):
            return lines, i
    raise ValueError(f"{container}: resources.{section}.{resource} not found")


def get_container_resource(text: str, container: str, section: str, resource: str) -> str:
    lines, i = _resource_line(text, container, section, resource)
    return lines[i].split(":", 1)[1].strip()


def set_container_resource(
    text: str, container: str, section: str, resource: str, value: str
) -> str:
    """Change one `resources.<section>.<resource>` line of one container, nothing else, so
    the diff is exactly what a person would write."""
    lines, i = _resource_line(text, container, section, resource)
    prefix = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
    lines[i] = f"{prefix}{resource}: {value}\n"
    return "".join(lines)


def set_configmap_value(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"^(\s+){re.escape(key)}:.*$", re.M)
    if not pattern.search(text):
        raise ValueError(f"ConfigMap key {key!r} not found")
    return pattern.sub(lambda m: f"{m.group(1)}{key}: {value}", text, count=1)


def as_expected(kind: str, apply_doc: dict[str, Any], fault_present: bool) -> bool:
    outcome = apply_doc.get("outcome")
    if kind == "good":
        return outcome == "verified" and apply_doc.get("verified") is True
    reverted = (
        outcome == "reverted"
        and apply_doc.get("verified") is False
        and apply_doc.get("reverted") is True
        and apply_doc.get("back_to_prefix_state") is True
    )
    if kind == "bad":
        return reverted and fault_present
    return reverted and bool(set(failed_checks(apply_doc)) & SYSTEM_CHECKS)


def failed_checks(apply_doc: dict[str, Any]) -> list[str]:
    """The checks that failed, from apply.json's verify summary."""
    return list((apply_doc.get("verify") or {}).get("failed_checks") or [])


# --- live --------------------------------------------------------------------------------


def _manifest_path(repo: Path, name: str) -> Path:
    path = repo / "platform" / "manifests" / "boutique" / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def build_patch(kind: str, repo: Path, deployment: str, container: str, min_memory: str) -> str:
    """Edit the run checkout, take `git diff`, restore it. Returns the unified diff."""
    target = _manifest_path(repo, deployment)
    original = {target: target.read_text(encoding="utf-8")}
    if kind in {"good", "harmful"}:
        edited = set_container_resource(
            original[target], container, "limits", "memory", double_quantity(min_memory)
        )
    else:
        cpu = get_container_resource(original[target], container, "limits", "cpu")
        edited = set_container_resource(
            original[target], container, "limits", "cpu", double_quantity(cpu)
        )
    target.write_text(edited, encoding="utf-8")
    if kind == "harmful":
        cm = _manifest_path(repo, HARMFUL_CONFIGMAP[0].removesuffix(".yaml"))
        original[cm] = cm.read_text(encoding="utf-8")
        cm.write_text(set_configmap_value(original[cm], *HARMFUL_CONFIGMAP[1:]), encoding="utf-8")
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "diff", "--", "platform/manifests"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    finally:
        for path, text in original.items():
            path.write_text(text, encoding="utf-8")


def fault_visible(kube: Kube, deployment: str) -> bool:
    """A container of the deployment's pods was OOMKilled or is crash-looping."""
    for pod in list_items(kube, "pods", config.APP_NAMESPACE):
        if not pod["metadata"].get("name", "").startswith(f"{deployment}-"):
            continue
        for cs in pod.get("status", {}).get("containerStatuses", []) or []:
            last = (cs.get("lastState") or {}).get("terminated") or {}
            now = (cs.get("state") or {}).get("terminated") or {}
            waiting = (cs.get("state") or {}).get("waiting") or {}
            if "OOMKilled" in {last.get("reason"), now.get("reason")}:
                return True
            if waiting.get("reason") == "CrashLoopBackOff":
                return True
    return False


def wait_for_fault(kube: Kube, deployment: str, timeout_s: float = FAULT_WAIT_S) -> float:
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        if fault_visible(kube, deployment):
            return time.monotonic() - start
        time.sleep(5)
    raise TimeoutError(f"no OOM or crash loop on {deployment} after {timeout_s:.0f}s")


def run_scenario(kind: str, variant_id: str) -> dict[str, Any]:
    """One scenario, holding the cluster lock throughout so no other session can change
    the cluster between the snapshot and the clear (the injector re-enters the lock)."""
    from verify.locking import held_cluster_lock

    with held_cluster_lock("verify demo"):
        return _run_scenario(kind, variant_id)


def _run_scenario(kind: str, variant_id: str) -> dict[str, Any]:
    import faults  # P2; imported here so the rest of verify never depends on it
    from verdict_common.ids import new_id
    from verify import apply_and_check, write_snapshot

    incident_id = new_id("inc")
    rdir = config.run_dir(incident_id)
    write_snapshot(rdir / "snapshot.json")
    rec = faults.inject(variant_id)
    summary: dict[str, Any] = {
        "scenario": kind,
        "incident_id": incident_id,
        "expected": EXPECTED[kind],
    }
    try:
        gt = faults.resolved_ground_truth(rec.run_id)
        cause = gt.root_causes[0]
        resource, container = cause.resource, cause.container or ""
        deployment = resource.split("/")[-1]
        min_memory = next(
            f["min_value"] for f in gt.acceptable_fixes if f.get("class") == "raise_memory_limit"
        )
        kube = Kube()
        summary["fault_visible_after_s"] = round(wait_for_fault(kube, deployment), 1)
        repo = config.manifests_repo()
        patch = rdir / "fix.patch"
        patch.write_text(
            build_patch(kind, repo, deployment, container, min_memory), encoding="utf-8"
        )
        result = apply_and_check(
            patch,
            gt.verify_contract[0],
            incident_id,
            targets=(resource,),
            message=f"{deployment}: adjust resources for {incident_id}",
        )
        apply_doc = json.loads(Path(result.path).read_text(encoding="utf-8"))
        time.sleep(20 if kind != "good" else 0)  # let a restored pod crash again
        present = fault_visible(kube, deployment)
        summary |= {
            "outcome": result.outcome,
            "applied": result.applied,
            "verified": result.verified,
            "reverted": result.reverted,
            "back_to_prefix_state": result.back_to_prefix_state,
            "failed_checks": failed_checks(apply_doc),
            "fault_present_after": present,
            "verify_duration_s": _duration(_verify_doc(apply_doc)),
            "as_expected": as_expected(kind, apply_doc, present),
        }
    finally:
        try:
            faults.clear(rec.run_id)  # raises if the cluster is not healthy afterwards
            summary["fault_cleared"] = True
        except Exception as exc:  # noqa: BLE001 - record it; the scenario result still counts
            summary["fault_cleared"] = f"{type(exc).__name__}: {exc}"
        (rdir / "scenario.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def _verify_doc(apply_doc: dict[str, Any]) -> dict[str, Any] | None:
    path = (apply_doc.get("verify") or {}).get("path")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def _duration(verify_doc: dict[str, Any] | None) -> float | None:
    if not verify_doc or not verify_doc.get("started") or not verify_doc.get("ended"):
        return None
    from datetime import datetime

    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    return round(
        (
            datetime.strptime(verify_doc["ended"], fmt)
            - datetime.strptime(verify_doc["started"], fmt)
        ).total_seconds(),
        1,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m verify.demo", description=__doc__)
    parser.add_argument("scenarios", nargs="+", choices=sorted(EXPECTED))
    args = parser.parse_args(argv)
    variant_id = sys.stdin.readline().strip()
    if not variant_id:
        parser.error("pass the OOM train variant id on stdin")
    ok = True
    for kind in args.scenarios:
        summary = run_scenario(kind, variant_id)
        print(json.dumps(summary, indent=2))
        ok = ok and bool(summary.get("as_expected"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
