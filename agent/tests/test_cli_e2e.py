"""`python -m agent` end to end on fixture incidents, with stubs and a fake `claude` binary.

The fake binary is chosen through `--config` (model_route.claude_bin), so the real
llm.py subprocess, stream parser and logger run. Nothing touches the cluster: apply uses
$VERDICT_VERIFY_APPLY_CMD (a script that writes apply.json) or the stub when verify/ is
not installed.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agent.config import DEFAULT_CONFIG_PATH
from agent.pipeline import contract_errors
from verdict_common.runlog import validate_runlog_line

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
RUN_ID = "run-0a1b2c3d4e5f"
AUTO = "auto-approve-if-gate-passes"


@pytest.fixture
def fake_config(tmp_path: Path) -> Path:
    cfg = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text())
    cfg["model_route"]["claude_bin"] = str(FIXTURES / "fake_claude.py")
    cfg["retry"]["backoff_s"] = [0]
    # Never let a unit test read the live cluster (Tier 1's telemetry and verdict-read).
    cfg["paths"]["reader_kubeconfig"] = str(tmp_path / "no-reader.kubeconfig")
    path = tmp_path / "agent-test.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return path


def _setup(tmp_path: Path, name: str) -> tuple[Path, Path]:
    incident = json.loads((FIXTURES / "incidents" / name / "incident.json").read_text())
    inc_dir = tmp_path / "runs" / incident["incident_id"]
    inc_dir.mkdir(parents=True)
    shutil.copy(FIXTURES / "incidents" / name / "incident.json", inc_dir / "incident.json")
    shutil.copytree(FIXTURES / "incidents" / name / "logs", inc_dir / "logs")
    return inc_dir / "incident.json", tmp_path / "runs" / RUN_ID


# Never let a unit test reach the real `verify apply-and-check` (it commits and touches the
# cluster). Every test gets a harmless stand-in unless it passes its own.
NO_REAL_APPLY = f"{sys.executable} -c 'raise SystemExit(1)'"


def _env(**extra: str) -> dict[str, str]:
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("VERDICT_", "RUN_ID"))}
    keep.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    keep.pop("KUBECONFIG", None)
    keep["VERDICT_VERIFY_KEY"] = os.environ["VERDICT_VERIFY_KEY"]  # the test's throwaway key
    keep["ANTHROPIC_API_KEY"] = "test-api-key-not-real"  # route api; the fake claude ignores it
    return {**keep, "VERDICT_VERIFY_APPLY_CMD": NO_REAL_APPLY, **extra}


# `-P`: don't put the cwd (the repo) first on sys.path, so the gate doubles on PYTHONPATH
# shadow the real `guard` package (ADD-13, PR #26) in the `python -m agent` subprocess too.
def _agent(incident: Path, run_dir: Path, config: Path, policy: str = AUTO, env=None):
    cmd = [sys.executable, "-P", "-m", "agent", "--incident", str(incident), "--run-dir",
           str(run_dir), "--approval-policy", policy, "--config", str(config)]  # fmt: skip
    return subprocess.run(
        cmd, cwd=REPO, env=env or _env(), capture_output=True, text=True, timeout=120
    )


def _apply_writer(receipt: dict) -> str:
    """A stand-in for P3's apply-and-check: a signed receipt bound to this incident/patch
    (and a signed verify.json when it passed), like verify/ writes them."""
    script = FIXTURES / "fake_apply.py"
    return f"{sys.executable} {script} {{out}} {{incident_id}} {{patch}} {shlex.quote(json.dumps(receipt))} 0 0 {{contract}}"  # noqa: E501


def _check_outputs(run_dir: Path) -> tuple[dict, list[dict]]:
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert contract_errors("verdict", verdict) == []
    lines = [json.loads(ln) for ln in (run_dir / "runlog.jsonl").read_text().splitlines()]
    for line in lines:
        validate_runlog_line(line)
    known = {ln["evidence_id"] for ln in lines}
    assert set(verdict["evidence_ids"]) <= known, "verdict cites ids missing from the run log"
    assert {ln["run_id"] for ln in lines} == {RUN_ID}
    assert (run_dir.parent / verdict["incident_id"] / "report.md").exists()  # S4: incident folder
    return verdict, lines


def test_oom_with_failing_apply_asks_a_human(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    proc = _agent(incident, run_dir, fake_config)
    assert proc.returncode == 2, proc.stderr
    verdict, lines = _check_outputs(run_dir)
    assert (verdict["tier"], verdict["decision"]) == ("1", "ask_human")
    assert verdict["cause_set"][0]["cause_label"] == "memory_limit_too_low"
    assert "ev-ffffffffffff" not in json.dumps(verdict)  # model citations are checked
    assert verdict["fix"]["action"] == "patch"
    assert verdict["approval"]["approved"] is True
    # Tier 1 made three calls: investigation, Skeptic, fix
    assert verdict["frontier_tokens"] == 3 * (900 + 120 + 2500)
    assert verdict["cost_usd_list_equiv"] > 0
    components = [ln["component"] for ln in lines]
    for c in (
        "sie.mock",
        "evidence",
        "route",
        "tier1.investigate",
        "gate",
        "approval",
        "apply",
        "verdict",
    ):
        assert c in components, c


def test_oom_with_passing_apply_is_fixed(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    receipt = {
        "outcome": "verified",
        "applied": True,
        "commit": "a41c9e07",
        "contract": "oom",
        "verify": {"contract": "oom", "pass": True},
        "ended": "2026-12-03T14:17:05.884Z",
    }
    writer = _apply_writer(receipt)
    proc = _agent(incident, run_dir, fake_config, env=_env(VERDICT_VERIFY_APPLY_CMD=writer))
    assert proc.returncode == 0, proc.stderr
    verdict, _ = _check_outputs(run_dir)
    assert verdict["decision"] == "fixed"
    assert verdict["verify_evidence_id"] == verdict["verify"]["evidence_id"]
    assert verdict["outcome"] == {"applied": True, "claimed_fixed": True, "commit": "a41c9e07"}
    assert verdict["time_to_healthy_s"] > 0
    patch = (run_dir / "fix.patch").read_text()
    assert patch.startswith("--- a/platform/manifests/boutique/cartservice.yaml")
    assert "+            memory: " in patch


def test_second_run_after_a_verified_fix_is_frozen(tmp_path: Path, fake_config: Path) -> None:
    """ADD-07 rule 2 across runs: once verify passed, the incident takes no more writes."""
    incident, run_dir = _setup(tmp_path, "oom")
    receipt = {
        "outcome": "verified",
        "applied": True,
        "commit": "a41c9e07",
        "contract": "oom",
        "verify": {"contract": "oom", "pass": True},
        "ended": "2026-12-03T14:17:05.884Z",
    }
    env = _env(VERDICT_VERIFY_APPLY_CMD=_apply_writer(receipt))
    assert _agent(incident, run_dir, fake_config, env=env).returncode == 0
    second = run_dir.parent / "run-0b1c2d3e4f5a"
    proc = _agent(incident, second, fake_config, env={**env, "RUN_ID": "run-0b1c2d3e4f5a"})
    assert proc.returncode == 2, proc.stderr
    verdict = json.loads((second / "verdict.json").read_text())
    assert contract_errors("verdict", verdict) == []
    lines = [json.loads(ln) for ln in (second / "runlog.jsonl").read_text().splitlines()]
    assert verdict["decision"] == "ask_human" and "incident_resolved" in verdict["error"]
    assert [
        ln["extra"]["reason"]
        for ln in lines
        if ln["component"] == "gate" and not ln["ok"] and (ln.get("extra") or {}).get("reason")
    ] == ["incident_resolved"]


def test_oom_with_failed_verify_is_unverified(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    receipt = {"outcome": "reverted", "applied": True, "verify": {"pass": False}}
    writer = _apply_writer(receipt)
    proc = _agent(incident, run_dir, fake_config, env=_env(VERDICT_VERIFY_APPLY_CMD=writer))
    assert proc.returncode == 0, proc.stderr
    verdict, _ = _check_outputs(run_dir)
    assert verdict["decision"] == "fix_applied_unverified"
    assert verdict["verify_evidence_id"] is None


def test_crashloop_without_fix_asks_a_human(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "crashloop")
    proc = _agent(incident, run_dir, fake_config)
    assert proc.returncode == 2, proc.stderr
    verdict, _ = _check_outputs(run_dir)
    assert (verdict["decision"], verdict["fix"]) == ("ask_human", None)
    assert verdict["cause_set"] and verdict["error"]


def test_benign_is_no_action(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "benign")
    proc = _agent(incident, run_dir, fake_config)
    assert proc.returncode == 0, proc.stderr
    verdict, _ = _check_outputs(run_dir)
    assert (verdict["decision"], verdict["fix"]) == ("no_action", None)
    # Tier 1 names the cause behind no_action (benign noise), with its evidence
    assert [c["cause_label"] for c in verdict["cause_set"]] == ["benign_noise"]


def test_deny_all_never_applies(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    marker = tmp_path / "applied"
    cmd = f"{sys.executable} -c \"open('{marker}','w').write('x')\""
    proc = _agent(incident, run_dir, fake_config, "deny-all", _env(VERDICT_VERIFY_APPLY_CMD=cmd))
    assert proc.returncode == 2
    verdict, _ = _check_outputs(run_dir)
    assert verdict["approval"]["approved"] is False and not marker.exists()


def test_bad_incident_still_writes_a_verdict(tmp_path: Path, fake_config: Path) -> None:
    incident = tmp_path / "runs" / "inc-0123456789ab" / "incident.json"
    incident.parent.mkdir(parents=True)
    incident.write_text(json.dumps({"incident_id": "inc-0123456789ab"}))
    run_dir = tmp_path / "runs" / RUN_ID
    proc = _agent(incident, run_dir, fake_config)
    assert proc.returncode == 3
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert contract_errors("verdict", verdict) == []
    assert verdict["incident_id"] == "inc-0123456789ab" and verdict["decision"] == "ask_human"
    assert "incident.json" in verdict["error"]


def test_bad_command_line_exits_64(tmp_path: Path) -> None:
    proc = subprocess.run([sys.executable, "-P", "-m", "agent", "--incident", "x"], cwd=REPO,
                          capture_output=True, text=True)  # fmt: skip
    assert proc.returncode == 64


def test_receipt_for_another_patch_is_not_trusted(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    receipt = {
        "outcome": "verified",
        "applied": True,
        "verify": {"pass": True},
        "incident_id": "inc-a1b2c3d4e5f6",
        "patch_sha256": "0" * 64,
    }
    doc = shlex.quote(json.dumps(receipt))
    script = "import sys; open(sys.argv[1],'w').write(sys.argv[2])"
    writer = f"{sys.executable} -c {shlex.quote(script)} {{out}} {doc}"
    proc = _agent(incident, run_dir, fake_config, env=_env(VERDICT_VERIFY_APPLY_CMD=writer))
    assert proc.returncode == 2
    verdict, _ = _check_outputs(run_dir)
    assert verdict["decision"] == "ask_human" and "patch_sha256" in verdict["error"]


def test_stale_receipt_is_moved_aside_not_read(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    stale = {"outcome": "verified", "applied": True, "verify": {"pass": True}}
    (incident.parent / "apply.json").write_text(json.dumps(stale))
    proc = _agent(incident, run_dir, fake_config, env=_env(VERDICT_VERIFY_APPLY_CMD="true"))
    assert proc.returncode == 2
    verdict, _ = _check_outputs(run_dir)
    assert verdict["decision"] == "ask_human" and "no new apply.json" in verdict["error"]
    assert list(incident.parent.glob("apply.json.prev-*"))


def test_sigterm_mid_run_rewrites_the_verdict(tmp_path: Path, fake_config: Path) -> None:
    import signal
    import time

    incident, run_dir = _setup(tmp_path, "oom")
    slow = f"{sys.executable} -c 'import time; time.sleep(30)'"
    cmd = [sys.executable, "-P", "-m", "agent", "--incident", str(incident),
           "--run-dir", str(run_dir), "--approval-policy", AUTO,
           "--config", str(fake_config)]  # fmt: skip
    proc = subprocess.Popen(cmd, cwd=REPO, env=_env(VERDICT_VERIFY_APPLY_CMD=slow))
    for _ in range(100):  # wait until apply-and-check is running
        if (run_dir / "fix.patch").exists():
            break
        time.sleep(0.1)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=30) == 3
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert contract_errors("verdict", verdict) == []
    assert verdict["decision"] == "ask_human" and "SIGTERM" in verdict["error"]


# --- S3 gate: ask_human is applied only after a person approves it -----------------------


def _passing_writer() -> str:
    return _apply_writer({"outcome": "verified", "applied": True, "commit": "a41c9e07",
                          "contract": "oom", "verify": {"contract": "oom", "pass": True},
                          "ended": "2026-12-03T14:17:05.884Z"})  # fmt: skip


def test_ask_human_is_never_applied_by_the_auto_policy(tmp_path: Path, fake_config: Path) -> None:
    incident, run_dir = _setup(tmp_path, "oom")
    env = _env(VERDICT_VERIFY_APPLY_CMD=_passing_writer(), VERDICT_SIE="off")  # guard unavailable
    _agent(incident, run_dir, fake_config, env=env)
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert verdict["gate"]["decision"] == "ask_human" and verdict["approval"]["approved"] is False
    assert verdict["decision"] != "fixed" and not (run_dir / "fix.patch").exists()


def test_ask_human_approved_on_the_page_is_applied(tmp_path: Path, fake_config: Path) -> None:
    import time

    from agent.gate import approval as human
    from agent.gate.proposal import ProposalStore

    incident, run_dir = _setup(tmp_path, "oom")
    env = _env(VERDICT_VERIFY_APPLY_CMD=_passing_writer(), VERDICT_SIE="off")
    cmd = [sys.executable, "-P", "-m", "agent", "--incident", str(incident),
           "--run-dir", str(run_dir), "--approval-policy", "interactive",
           "--config", str(fake_config)]  # fmt: skip
    proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # fmt: skip
    store = ProposalStore(run_dir)
    deadline = time.monotonic() + 90
    while not human.pending(store) and time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.2)
    (waiting,) = human.pending(store)
    assert waiting.gate_decision["decision"] == "ask_human"
    human.decide(store, waiting.proposal_id, human.APPROVE, by="human:page",
                 shown_sha256=waiting.patch_sha256,
                 shown_preview_sha256=human.preview_sha256(waiting))  # fmt: skip
    proc.communicate(timeout=120)
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert verdict["approval"]["approved"] is True and verdict["approval"]["by"] == "human:page"
    assert verdict["decision"] == "fixed"
