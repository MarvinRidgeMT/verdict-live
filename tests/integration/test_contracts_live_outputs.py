"""Contract conformance on recorded fixtures (Part B). No cluster; part of fast CI.

Runs the evidence step and the agent (real if installed, else mock; force with
VERDICT_CONTRACT_EVIDENCE / VERDICT_CONTRACT_AGENT = real|mock|auto, or swap in any
command with VERDICT_EVIDENCE_CMD / VERDICT_AGENT_CMD) on docs/examples/oom-train/, then
validates every artifact against its contract and checks the cross-references. Every
failure names the producer, the consumer and the exact field.

Inputs that need a live cluster (incident.json, verify.json, apply.json) are recorded.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from integration.config import load_config, render, repo_path, resolve_mode
from integration.contracts import read_runlog, runlog_violations, violations
from integration.crossref import (
    cause_violations,
    evidence_id_violations,
    incident_id_violations,
    load_cause_labels,
    patch_violations,
)
from integration.mocks.manifests import double_memory_limit

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "docs" / "examples" / "oom-train"
CFG = load_config()
REAL_MANIFESTS = repo_path(CFG, "manifests_root")


def _manifests_root() -> Path:
    """platform/manifests once it holds the fixture's Deployment; until then, the fixture copy."""
    if double_memory_limit(REAL_MANIFESTS, "boutique", "cartservice", "server") is not None:
        return REAL_MANIFESTS
    return FIXTURE / "manifests"


def _run(component: str, mode_env: str, out: Path, **values: str) -> str:
    mode, template = resolve_mode(CFG, component, os.environ.get(mode_env, "auto"))
    env = {**os.environ, "VERDICT_MANIFESTS_ROOT": str(_manifests_root())}
    # Offline apply: copy the recorded apply.json instead of touching a cluster.
    env["VERDICT_VERIFY_APPLY_CMD"] = (
        f"{sys.executable} -c 'import shutil,sys; shutil.copy(sys.argv[1], sys.argv[2])' "
        f"{FIXTURE / 'apply.json'} {{out}}"
    )
    argv = render(template, approval_policy=CFG["e2e"]["approval_policy"], **values)
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=300, cwd=REPO, env=env)
    owner = CFG["components"][component]["owner"]
    assert proc.returncode == 0, (
        f"{component} ({mode}, owner {owner}) exited {proc.returncode} on the recorded fixture\n"
        f"command: {' '.join(argv)}\nstderr:\n{proc.stderr[-2000:]}"
    )
    assert out.exists(), f"{component} ({mode}, owner {owner}) did not write {out.name}"
    return mode


@pytest.fixture(scope="module")
def outputs(tmp_path_factory: pytest.TempPathFactory) -> dict:
    root = tmp_path_factory.mktemp("conformance")
    shutil.copy(FIXTURE / "incident.json", root / "incident.json")
    shutil.copytree(FIXTURE / "logs", root / "logs")
    run_dir = root / "run-c0ffee000001"
    incident = root / "incident.json"
    modes = {
        "evidence": _run(
            "evidence",
            "VERDICT_CONTRACT_EVIDENCE",
            run_dir / "evidence.json",
            incident=str(incident),
            run_dir=str(run_dir),
        ),
        "agent": _run(
            "agent",
            "VERDICT_CONTRACT_AGENT",
            run_dir / "verdict.json",
            incident=str(incident),
            evidence=str(run_dir / "evidence.json"),  # only for overrides that take it
            run_dir=str(run_dir),
        ),
    }
    print(f"\n[conformance] components: {modes}; manifests: {_manifests_root()}")
    load = lambda p: json.loads(p.read_text())  # noqa: E731
    # P3 writes apply.json next to the incident (runs/<incident_id>/), not in the agent folder.
    written = incident.parent / "apply.json"
    apply_path = written if written.exists() else FIXTURE / "apply.json"
    return {
        "modes": modes,
        "run_dir": run_dir,
        "docs": {
            "incident": load(incident),
            "evidence": load(run_dir / "evidence.json"),
            "verdict": load(run_dir / "verdict.json"),
            "apply": load(apply_path),
            "verify": load(FIXTURE / "verify.json"),
        },
        "runlog": read_runlog(run_dir / "runlog.jsonl"),
    }


@pytest.mark.parametrize("name", ["incident", "evidence", "verdict", "apply", "verify"])
def test_artifact_matches_its_contract(outputs: dict, name: str) -> None:
    assert violations(name, outputs["docs"][name], f"{name}.json") == []


def test_every_runlog_line_matches_the_runlog_contract(outputs: dict) -> None:
    path = outputs["run_dir"] / "runlog.jsonl"
    assert outputs["runlog"], "no run-log lines written by the evidence step or the agent"
    assert runlog_violations(path) == []


def test_evidence_facts_are_backed_by_runlog_lines(outputs: dict) -> None:
    known = {line["evidence_id"] for line in outputs["runlog"]}
    missing = [
        f"evidence ({outputs['modes']['evidence']}) -> agent (Sid): evidence.json field "
        f"'facts[{i}].evidence_id': {f['evidence_id']} has no run-log line"
        for i, f in enumerate(outputs["docs"]["evidence"]["facts"])
        if f["evidence_id"] not in known
    ]
    assert missing == []


def test_verdict_cites_only_evidence_ids_in_the_runlog(outputs: dict) -> None:
    assert evidence_id_violations(outputs["docs"]["verdict"], outputs["runlog"]) == []


def test_verdict_causes_are_labels_in_causes_yaml(outputs: dict) -> None:
    labels = load_cause_labels(repo_path(CFG, "causes"))
    if labels is None:
        pytest.skip("faults/causes.yaml not on this branch yet (P2)")
    assert cause_violations(outputs["docs"]["verdict"], labels) == []


def test_verdict_patch_applies_cleanly_to_manifests(outputs: dict) -> None:
    assert patch_violations(outputs["docs"]["verdict"], _manifests_root()) == []


def test_verdict_patch_applies_to_the_real_platform_manifests(outputs: dict) -> None:
    if _manifests_root() != REAL_MANIFESTS:
        pytest.skip("platform/manifests has no boutique/cartservice Deployment yet (P1/P3)")
    assert patch_violations(outputs["docs"]["verdict"], REAL_MANIFESTS) == []


def test_all_artifacts_agree_on_the_incident_id(outputs: dict) -> None:
    assert incident_id_violations(outputs["docs"], outputs["runlog"]) == []


def test_oom_fixture_gets_a_tier0_fix(outputs: dict) -> None:
    verdict = outputs["docs"]["verdict"]
    # v1.0: the decision follows the receipts (fixed after a passing verify, else ask_human
    # or fix_applied_unverified); a Tier 0 fix is "a fix was proposed at tier 0".
    assert (verdict["tier"], verdict["decision"]) != ("0", "no_action"), (
        f"agent ({outputs['modes']['agent']}) -> gate: the recorded OOM incident should get a "
        f"Tier 0 fix, got decision {verdict['decision']!r}"
    )
    assert verdict["tier"] == "0"
    assert verdict["fix"] is not None
