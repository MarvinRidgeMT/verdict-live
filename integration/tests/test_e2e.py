"""The E2E pipeline with fake teammate commands: ordering, timeouts, cleanup, report."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from integration.config import load_config
from integration.e2e import E2EOptions, run_e2e
from integration.report import render_report
from integration.steps import run_command

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "docs" / "examples" / "oom-train"
PY = sys.executable


def _script(path: Path, body: str) -> list[str]:
    path.write_text(body)
    return ["{python}", str(path)]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A config whose cluster-side components are fakes writing recorded fixtures."""
    root = tmp_path / "repo"
    (root / "runs").mkdir(parents=True)
    shutil.copytree(FIXTURE / "manifests", root / "platform" / "manifests")
    monkeypatch.setenv("VERDICT_MANIFESTS_ROOT", str(root / "platform" / "manifests"))
    for var in ("VERDICT_AGENT_CMD", "VERDICT_EVIDENCE_CMD", "VERDICT_VERIFY_APPLY_CMD"):
        monkeypatch.delenv(var, raising=False)
    cfg = load_config()
    comps = cfg["components"]
    incidents_log = root / "runs" / "incidents.jsonl"
    marker = tmp_path / "cleared"
    inject = _script(
        tmp_path / "inject.py",
        f"""
import json, shutil, pathlib
d = pathlib.Path({str(root)!r}) / "runs" / "inc-src"
d.mkdir(exist_ok=True)
shutil.copy({str(FIXTURE / "incident.json")!r}, d / "incident.json")
shutil.copytree({str(FIXTURE / "logs")!r}, d / "logs", dirs_exist_ok=True)
with open({str(incidents_log)!r}, "a") as fh:
    row = {{"incident_id": "inc-3f9a1c0b7e2d", "path": str(d / "incident.json")}}
    fh.write(json.dumps(row) + "\\n")
""",
    )
    copy = "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2])"
    comps["status"]["real"] = {"cmd": ["{python}", "-c", "print('all green')"]}
    comps["receiver_check"]["real"] = {"cmd": ["{python}", "-c", "pass"]}
    comps["inject"]["real"] = {"cmd": inject + ["{fault}", "{run_id}"]}
    comps["clear"]["real"] = {"cmd": ["{python}", "-c", f"open({str(marker)!r}, 'w').write('x')"]}
    comps["verify_apply"]["real"] = {
        "cmd": ["{python}", "-c", copy, str(FIXTURE / "apply.json"), "{out}"]
    }
    comps["verify_run"]["real"] = {
        "cmd": ["{python}", "-c", copy, str(FIXTURE / "verify.json"), "{out}"]
    }
    comps["score"]["real"]["module"] = "no_such_scorer_p11"
    cfg["e2e"]["default_time_to_alert_s"] = 5
    cfg["e2e"]["incident_grace_s"] = 0
    return {"root": root, "cfg": cfg, "cleared": marker}


def _run(world: dict, **kw) -> object:
    opts = E2EOptions(
        fault="oom-train-1",
        evidence="mock",
        agent="mock",
        root=world["root"],
        hold_lock=False,
        poll_s=0.1,
        **kw,
    )
    return run_e2e(opts, world["cfg"])


def _step(result, name: str):
    return next(s for s in result.steps if s.name == name)


def test_happy_path_every_step_passes_and_scorer_is_skipped(world: dict) -> None:
    result = _run(world)
    statuses = {s.name: s.status for s in result.steps}
    assert statuses == {
        "status": "ok",
        "receiver": "ok",
        "inject": "ok",
        "incident": "ok",
        "evidence": "ok",
        "agent": "ok",
        "apply": "ok",
        "verify": "ok",
        "score": "skip",
        "clear": "ok",
        "status_after": "ok",
    }
    assert result.passed
    assert result.facts["cause"] == "memory_limit_too_low"
    assert result.facts["fixed"] is True and result.facts["verified"] is True
    assert result.facts["frontier_tokens"] == 0
    assert result.modes == {"evidence": "mock", "agent": "mock"}


def test_fault_id_stays_out_of_the_agent_run_folder(world: dict) -> None:
    result = _run(world)
    for path in result.run_dir.rglob("*"):
        if path.is_file():
            assert "oom-train-1" not in path.read_text(), f"fault id leaked into {path}"
    record = json.loads((result.results_dir / "e2e.json").read_text())
    assert record["fault"] == "oom-train-1"


def test_failing_agent_skips_dependents_but_still_clears(world: dict) -> None:
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = ["{python}", "-c", "raise SystemExit(3)"]
    result = _run(world)
    agent = _step(result, "agent")
    assert agent.status == "fail"
    assert "agent (Sid)" in agent.detail and "exited 3" in agent.detail
    assert agent.log and Path(agent.log).exists()
    assert _step(result, "apply").status == "skip"
    assert _step(result, "verify").status == "skip"
    assert _step(result, "clear").status == "ok" and world["cleared"].exists()
    assert not result.passed


def test_invalid_verdict_fails_the_agent_step_naming_the_field(world: dict) -> None:
    bad = (
        "import json,sys; a=dict(zip(sys.argv[1::2],sys.argv[2::2])); "
        "open(a['--run-dir']+'/verdict.json','w').write(json.dumps({'tier': 0}))"
    )
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = [
        "{python}",
        "-c",
        bad,
        "--run-dir",
        "{run_dir}",
    ]
    agent = _step(_run(world), "agent")
    assert agent.status == "fail"
    assert "agent (Sid) -> verify/eval (Anish)" in agent.detail
    assert "field '" in agent.detail


def test_status_not_implemented_counts_as_red(world: dict) -> None:
    world["cfg"]["components"]["status"]["real"]["cmd"] = [
        "{python}",
        "-c",
        "print('TODO (P1/P3)')",
    ]
    result = _run(world)
    assert _step(result, "status").status == "fail"
    assert "not implemented" in _step(result, "status").detail
    assert _step(result, "inject").status == "skip"
    assert _step(result, "clear").status == "skip"  # nothing was injected


def test_incident_that_never_arrives_times_out_and_clears(world: dict) -> None:
    world["cfg"]["components"]["inject"]["real"]["cmd"] = ["{python}", "-c", "pass"]
    world["cfg"]["e2e"]["default_time_to_alert_s"] = 1
    result = _run(world)
    incident = _step(result, "incident")
    assert incident.status == "fail" and "no incident" in incident.detail
    assert "runs/incidents.jsonl" in incident.detail
    assert _step(result, "clear").status == "ok"


def test_clear_failure_fails_the_run_even_if_everything_else_passed(world: dict) -> None:
    world["cfg"]["components"]["clear"]["real"]["cmd"] = ["{python}", "-c", "raise SystemExit(1)"]
    result = _run(world)
    assert _step(result, "verify").status == "ok"
    assert _step(result, "clear").status == "fail"
    assert not result.passed


def test_missing_real_agent_fails_naming_owner_and_command(world: dict) -> None:
    world["cfg"]["components"]["agent"]["real"]["module"] = "no_such_agent_p11"
    opts = E2EOptions(
        fault="oom-train-1",
        evidence="mock",
        agent="real",
        root=world["root"],
        hold_lock=False,
        poll_s=0.1,
    )
    result = run_e2e(opts, world["cfg"])
    assert result.steps[0].name == "preflight" and result.steps[0].status == "fail"
    assert "Sid" in result.steps[0].detail and "-m agent" in result.steps[0].detail
    assert not result.passed


def test_step_timeout_kills_the_command_and_says_so(tmp_path: Path) -> None:
    result = run_command(
        "agent",
        "agent (Sid)",
        [PY, "-c", "import time; time.sleep(5)"],
        timeout_s=1,
        log_path=tmp_path / "agent.log",
    )
    assert result.status == "fail"
    assert "timed out after 1s" in result.detail
    assert result.seconds < 4


def test_waiting_on_the_held_lock_is_diagnosed(tmp_path: Path) -> None:
    script = (
        "import sys,time; print('[cluster-lock] waiting (0s) for lock', file=sys.stderr, "
        "flush=True); time.sleep(5)"
    )
    result = run_command(
        "inject",
        "faults (Anish, P2)",
        [PY, "-c", script],
        timeout_s=1,
        log_path=tmp_path / "inject.log",
    )
    assert "VERDICT_CLUSTER_LOCK_HELD" in result.detail


def test_report_fits_one_screen_and_points_to_folders(world: dict) -> None:
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = ["{python}", "-c", "raise SystemExit(3)"]
    result = _run(world)
    text = render_report(result)
    assert len(text.splitlines()) <= 40
    assert str(result.run_dir) in text and "e2e.json" in text
    assert "✗ agent" in text and "FAIL" in text.splitlines()[0]
    assert "first failure: agent" in text


def test_silent_command_detail_is_not_the_command_header(tmp_path: Path) -> None:
    ok = run_command(
        "clear",
        "faults clear (Anish, P2)",
        [PY, "-c", "pass"],
        timeout_s=10,
        log_path=tmp_path / "clear.log",
    )
    bad = run_command(
        "clear",
        "faults clear (Anish, P2)",
        [PY, "-c", "raise SystemExit(2)"],
        timeout_s=10,
        log_path=tmp_path / "clear2.log",
    )
    assert ok.detail == "done (no output)"
    assert "exited 2: (no output)" in bad.detail


def test_paths_under_the_working_directory_are_shown_relative(monkeypatch, tmp_path: Path):
    from integration.steps import short_path

    monkeypatch.chdir(tmp_path)
    assert short_path(tmp_path / "runs" / "run-x") == "runs/run-x"
    assert short_path(Path("/elsewhere/x")) == "/elsewhere/x"


def test_agent_folder_is_runs_incident_id_and_runlog_carries_the_run_id(world: dict) -> None:
    result = _run(world)
    assert result.run_dir == world["root"] / "runs" / "inc-3f9a1c0b7e2d"
    lines = [json.loads(x) for x in (result.run_dir / "runlog.jsonl").read_text().splitlines()]
    assert {ln["run_id"] for ln in lines} == {result.run_id}


def test_verify_contract_comes_from_the_variant_family(world: dict) -> None:
    spec_dir = world["root"] / "faults" / "suite" / "train"
    spec_dir.mkdir(parents=True)
    (spec_dir / "oom-train-1.yaml").write_text("id: oom-train-1\nfamily: oom\n")
    seen = world["root"] / "contract.txt"
    world["cfg"]["components"]["verify_run"]["real"]["cmd"] = [
        "{python}",
        "-c",
        "import shutil,sys; open(sys.argv[3],'w').write(sys.argv[1]); "
        "shutil.copy(sys.argv[2], sys.argv[4])",
        "{contract}",
        str(FIXTURE / "verify.json"),
        str(seen),
        "{out}",
    ]
    _run(world)
    assert seen.read_text() == "oom"


def test_reverted_fix_fails_apply_with_outcome_and_failed_checks(world: dict, tmp_path: Path):
    doc = json.loads((FIXTURE / "apply.json").read_text())
    doc.update(
        outcome="reverted",
        verified=False,
        reverted=True,
        verify={**doc["verify"], "pass": False, "failed_checks": ["no_oom_kills"]},
    )
    bad = tmp_path / "apply-reverted.json"
    bad.write_text(json.dumps(doc))
    world["cfg"]["components"]["verify_apply"]["real"]["cmd"] = [
        "{python}",
        "-c",
        "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2])",
        str(bad),
        "{out}",
    ]
    step = _step(_run(world), "apply")
    assert step.status == "fail"
    assert "reverted" in step.detail and "no_oom_kills" in step.detail


def test_status_failure_shows_a_relative_log_and_no_phantom_run_folder(world: dict, monkeypatch):
    monkeypatch.chdir(world["root"])
    world["cfg"]["components"]["status"]["real"]["cmd"] = ["{python}", "-c", "print('TODO')"]
    result = _run(world)
    assert "log: results/e2e/" in _step(result, "status").detail
    assert "run folder: none (no incident)" in render_report(result)
