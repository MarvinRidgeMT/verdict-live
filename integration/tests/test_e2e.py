"""The E2E pipeline with fake teammate commands: ordering, timeouts, cleanup, report."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from integration.config import load_config
from integration.e2e import E2EOptions, run_e2e
from integration.report import render_report
from integration.steps import run_command
from verify import http as verify_http

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "docs" / "examples" / "oom-train"
PY = sys.executable


class _QuietPrometheus:
    """No boutique alert pending or firing."""

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url

    def vector(self, query: str, label: str = "service_name") -> dict[str, float]:
        return {}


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
    # The pre-inject quiet check (_wait_quiet) asks Prometheus for boutique alerts. Fixture
    # runs must not depend on the cluster on this machine, so it always sees a quiet one.
    monkeypatch.setattr(verify_http, "Prometheus", _QuietPrometheus)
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
    cfg["e2e"]["incidents_url"] = None  # never the real receiver that may run on this machine
    cfg["e2e"]["default_time_to_alert_s"] = 5
    cfg["e2e"]["incident_grace_s"] = 0
    return {"root": root, "cfg": cfg, "cleared": marker}


def _run(world: dict, **kw) -> object:
    base = {"fault": "oom-train-1", "evidence": "mock", "agent": "mock", "poll_s": 0.1}
    base = {"hold_lock": False, **base}
    opts = E2EOptions(root=world["root"], **{**base, **kw})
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


def test_agent_folder_is_runs_run_id_like_p5_and_incident_stays_in_its_own(world: dict) -> None:
    # P5 (eval runner): agent folder runs/<run_id>/; P4 and P3 use runs/<incident_id>/.
    result = _run(world)
    assert result.run_dir == world["root"] / "runs" / result.run_id
    assert result.incident_dir == world["root"] / "runs" / "inc-3f9a1c0b7e2d"
    assert (result.incident_dir / "apply.json").exists()
    assert not (result.run_dir / "apply.json").exists()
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


# ---------------------------------------------------------------- review fixes (final review)

DUMP_ENV = "import json, os, sys; open(sys.argv[1], 'w').write(json.dumps(dict(os.environ)))"


def test_fault_id_never_reaches_evidence_or_agent_env(world: dict, monkeypatch, tmp_path):
    # GNU make exports command-line variables (make e2e FAULT=...) to the recipe.
    monkeypatch.setenv("FAULT", "oom-train-1")
    monkeypatch.setenv("MAKEFLAGS", " -- FAULT=oom-train-1")
    dump = tmp_path / "evidence-env.json"
    world["cfg"]["components"]["evidence"]["mock"]["cmd"] = ["{python}", "-c", DUMP_ENV, str(dump)]
    _run(world)
    env = json.loads(dump.read_text())
    assert "oom-train-1" not in json.dumps(env)
    assert env["VERDICT_RUN_ID"].startswith("run-") and "PATH" in env


def test_lock_held_marker_is_exactly_what_cluster_lock_compares(monkeypatch) -> None:
    # verdict_common.cluster skips re-locking only if the env value == lock_path() (abspath,
    # NOT symlink-resolved: on macOS /tmp -> /private/tmp would never match).
    from integration.e2e import held_marker
    from verdict_common.cluster import lock_path

    monkeypatch.setenv("VERDICT_CLUSTER_LOCK", "/tmp/p11-marker-test.lock")
    assert held_marker() == lock_path() == "/tmp/p11-marker-test.lock"


def test_children_get_the_env_cluster_lock_pins_while_held(world: dict, monkeypatch, tmp_path):
    import contextlib

    import integration.e2e as e2e_mod

    @contextlib.contextmanager
    def fake_lock(holder):
        monkeypatch.setenv("VERDICT_CLUSTER_LOCK_HELD", "/tmp/verdict-cluster.lock")
        monkeypatch.setenv("KUBECONFIG", "/pinned/kubeconfig")
        yield 3

    monkeypatch.setattr(e2e_mod, "cluster_lock", fake_lock)
    dump = tmp_path / "inject-env.json"
    world["cfg"]["components"]["inject"]["real"]["cmd"] = ["{python}", "-c", DUMP_ENV, str(dump)]
    opts = E2EOptions(
        fault="oom-train-1",
        evidence="mock",
        agent="mock",
        root=world["root"],
        hold_lock=True,
        poll_s=0.1,
    )
    run_e2e(opts, world["cfg"])
    env = json.loads(dump.read_text())
    assert env["VERDICT_CLUSTER_LOCK_HELD"] == "/tmp/verdict-cluster.lock"
    assert env["KUBECONFIG"] == "/pinned/kubeconfig"


def test_no_fix_means_no_pass_even_if_verify_passes(world: dict, monkeypatch, tmp_path):
    empty = tmp_path / "no-manifests"
    empty.mkdir()
    monkeypatch.setenv("VERDICT_MANIFESTS_ROOT", str(empty))  # mock agent finds nothing: ask_human
    result = _run(world)
    assert _step(result, "apply").status == "skip"
    assert _step(result, "verify").status == "ok"
    assert not result.passed


def test_clear_failure_is_headlined_even_after_an_earlier_failure(world: dict) -> None:
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = ["{python}", "-c", "raise SystemExit(3)"]
    world["cfg"]["components"]["clear"]["real"]["cmd"] = ["{python}", "-c", "raise SystemExit(1)"]
    result = _run(world)
    text = render_report(result)
    assert "CLUSTER LEFT DIRTY" in text.splitlines()[1]
    assert result.run_id in text.splitlines()[1] and "faults clear" in text.splitlines()[1]


def test_unparseable_verdict_fails_the_agent_step_not_the_lock(world: dict) -> None:
    bad = "import sys; open(sys.argv[1] + '/verdict.json', 'w').write('{not json')"
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = ["{python}", "-c", bad, "{run_dir}"]
    result = _run(world)
    agent = _step(result, "agent")
    assert agent.status == "fail" and "not valid JSON" in agent.detail
    assert "agent (Sid)" in agent.detail
    assert not any(s.name == "lock" for s in result.steps)
    assert _step(result, "clear").status == "ok"
    assert (result.results_dir / "report.txt").exists()


@pytest.mark.parametrize("row_id", ["../../etc", "inc-000000000000"])
def test_incident_row_id_must_be_valid_and_match_the_document(world: dict, row_id: str):
    log = world["root"] / "runs" / "incidents.jsonl"
    script = (
        "import json, sys; open(sys.argv[1], 'a').write(json.dumps({'incident_id': sys.argv[2], "
        "'path': sys.argv[3]}) + '\\n')"
    )
    world["cfg"]["components"]["inject"]["real"]["cmd"] = [
        "{python}",
        "-c",
        script,
        str(log),
        row_id,
        str(FIXTURE / "incident.json"),
    ]
    result = _run(world)
    incident = _step(result, "incident")
    assert incident.status == "fail"
    assert "inc-3f9a1c0b7e2d" in incident.detail
    assert not (world["root"] / "etc").exists()


def test_pipeline_apply_reads_apply_json_even_when_verify_exits_nonzero(world: dict, tmp_path):
    doc = json.loads((FIXTURE / "apply.json").read_text())
    doc.update(
        outcome="reverted",
        verified=False,
        reverted=True,
        verify={**doc["verify"], "pass": False, "failed_checks": ["no_restarts"]},
    )
    src = tmp_path / "reverted.json"
    src.write_text(json.dumps(doc))
    script = "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2]); sys.exit(1)"
    world["cfg"]["components"]["agent"]["mock"]["agent_applies"] = False
    world["cfg"]["components"]["agent"]["mock"]["cmd"] += ["--no-apply"]
    world["cfg"]["components"]["verify_apply"]["real"]["cmd"] = [
        "{python}",
        "-c",
        script,
        str(src),
        "{out}",
    ]
    step = _step(_run(world), "apply")
    assert step.status == "fail"
    assert "reverted" in step.detail and "no_restarts" in step.detail


def test_verify_apply_budget_fits_inside_the_agent_step() -> None:
    cfg = load_config()
    cmd = cfg["components"]["verify_apply"]["real"]["cmd"]
    assert "--window" in cmd and "--timeout" in cmd
    e2e = cfg["e2e"]
    apply_budget = e2e["verify_window_s"] + e2e["verify_timeout_s"]
    assert e2e["timeouts"]["agent"] >= apply_budget + 120
    assert e2e["timeouts"]["apply"] >= apply_budget + 60


def test_receiver_started_by_e2e_gets_the_allowlisted_env(world: dict, monkeypatch, tmp_path):
    # The receiver outlives the run; its environment is readable by same-user processes.
    monkeypatch.setenv("FAULT", "oom-train-1")
    up = tmp_path / "receiver-up"
    dump = tmp_path / "receiver-env.json"
    comps = world["cfg"]["components"]
    check = f"import os, sys; sys.exit(0 if os.path.exists({str(up)!r}) else 1)"
    comps["receiver_check"]["real"] = {"cmd": ["{python}", "-c", check]}
    start = DUMP_ENV + f"; open({str(up)!r}, 'w').write('x')"
    comps["receiver_start"]["real"] = {"cmd": ["{python}", "-c", start, str(dump)]}
    result = _run(world)
    assert _step(result, "receiver").status == "ok"
    env = json.loads(dump.read_text())
    assert "oom-train-1" not in json.dumps(env)
    # P4's receiver writes runs/incidents.jsonl under VERDICT_RUNS_DIR (default: its own
    # checkout); point it at the runs/ this run reads, e.g. inside .integration/<date>.
    assert env["VERDICT_RUNS_DIR"] == str(world["root"] / "runs")


def _never_healthy_receiver(world: dict, body: str, timeout_s: float) -> None:
    comps = world["cfg"]["components"]
    comps["receiver_check"]["real"] = {"cmd": ["{python}", "-c", "raise SystemExit(7)"]}
    comps["receiver_start"]["real"] = {"cmd": ["{python}", "-c", body]}
    world["cfg"]["e2e"]["timeouts"]["receiver_start"] = timeout_s


def test_receiver_that_never_turns_healthy_is_killed(world: dict, tmp_path: Path) -> None:
    # Left running, it would hold :9095 and the next run would talk to a dead receiver.
    pid_file = tmp_path / "receiver.pid"
    body = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    _never_healthy_receiver(world, body, 1.5)
    result = _run(world)
    step = _step(result, "receiver")
    assert step.status == "fail" and "stopped" in step.detail
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_receiver_that_exits_at_once_fails_fast_with_its_exit_code(world: dict) -> None:
    _never_healthy_receiver(world, "raise SystemExit(3)", 30)
    result = _run(world)
    step = _step(result, "receiver")
    assert step.status == "fail" and "exited with code 3" in step.detail
    assert step.seconds < 10


@pytest.mark.parametrize("tail", ["sys.exit(1)", "time.sleep(30)"])
def test_failed_apply_process_never_counts_as_verified(world: dict, tail: str) -> None:
    # verify wrote outcome=verified, then crashed or hung until killed: not a success.
    script = f"import shutil, sys, time; shutil.copy(sys.argv[1], sys.argv[2]); {tail}"
    world["cfg"]["components"]["agent"]["mock"]["agent_applies"] = False
    world["cfg"]["components"]["agent"]["mock"]["cmd"] += ["--no-apply"]
    world["cfg"]["components"]["verify_apply"]["real"]["cmd"] = [
        "{python}",
        "-c",
        script,
        str(FIXTURE / "apply.json"),
        "{out}",
    ]
    world["cfg"]["e2e"]["timeouts"]["apply"] = 2
    result = _run(world)
    step = _step(result, "apply")
    assert step.status == "fail" and "verified" in step.detail
    assert not result.passed


SCAN = """
import pathlib, sys
root, out = pathlib.Path(sys.argv[1]), sys.argv[3]
needle = pathlib.Path(sys.argv[2]).read_text()
hits = [str(p) for p in root.rglob('*') if p.is_file() and needle in p.read_text(errors='ignore')]
open(out, 'w').write('\\n'.join(hits))
"""


def test_fault_id_is_not_on_disk_under_results_while_the_agent_runs(world: dict, tmp_path):
    # Components run as the same OS user and know VERDICT_RUN_ID, so results/e2e/<run_id>/
    # must not hold the fault id until they have exited.
    with (tmp_path / "inject.py").open("a") as fh:
        fh.write("\nimport sys; print('injected variant', sys.argv[1])\n")
    hits = tmp_path / "hits.txt"
    needle = tmp_path / "needle.txt"  # not in argv: the agent log records the command line
    needle.write_text("oom-train-1")
    world["cfg"]["components"]["agent"]["mock"]["cmd"] = [
        "{python}",
        "-c",
        SCAN,
        str(world["root"] / "results"),
        str(needle),
        str(hits),
    ]
    result = _run(world)
    assert _step(result, "inject").status == "ok"
    assert hits.read_text() == ""
    record = json.loads((result.results_dir / "e2e.json").read_text())
    assert record["fault"] == "oom-train-1"  # the operator still gets it afterwards


WRAP = (
    "import json, subprocess, sys; open(sys.argv[1], 'w').write(json.dumps("
    "{'argv': sys.argv[2:], 'env': dict(__import__('os').environ)})); "
    "sys.exit(subprocess.call(sys.argv[2:]))"
)


def _wrap(world: dict, comp: str, dump: Path) -> None:
    """Run the mock as before, but record its argv and env first."""
    mock = world["cfg"]["components"][comp]["mock"]
    mock["cmd"] = ["{python}", "-c", WRAP, str(dump), *mock["cmd"]]


def test_agent_gets_p5s_sut_environment(world: dict, tmp_path: Path) -> None:
    dump = tmp_path / "agent.json"
    _wrap(world, "agent", dump)
    result = _run(world)
    assert result.passed
    env = json.loads(dump.read_text())["env"]
    rd = result.run_dir
    assert env["RUN_ID"] == env["VERDICT_RUN_ID"] == result.run_id
    assert env["INCIDENT_ID"] == "inc-3f9a1c0b7e2d"
    assert env["VERDICT_RUN_DIR"] == str(rd)
    assert env["VERDICT_RUNLOG"] == str(rd / "runlog.jsonl")
    assert env["VERDICT_APPROVAL_POLICY"] == "auto-approve-if-gate-passes"
    assert env["VERDICT_SIE"] == "on"
    assert env["VERDICT_MCP_CONFIG"] == str(world["root"] / ".mcp.json")
    assert float(env["VERDICT_BUDGET_USD"]) > 0 and float(env["VERDICT_BUDGET_WALL_S"]) > 0


def test_components_get_the_canonical_incident_path_not_the_receivers(world: dict, tmp_path):
    # Codex round 2: the receiver's path could name the variant; pass runs/<incident_id>/.
    inject = tmp_path / "inject.py"
    inject.write_text(inject.read_text().replace('"inc-src"', '"oom-train-1-src"'))
    dumps = {c: tmp_path / f"{c}.json" for c in ("evidence", "agent")}
    for comp, dump in dumps.items():
        _wrap(world, comp, dump)
    result = _run(world)
    for comp, dump in dumps.items():
        argv = json.loads(dump.read_text())["argv"]
        assert "oom-train-1" not in json.dumps(argv), comp
        assert str(result.incident_dir / "incident.json") in argv, comp


def test_only_named_verdict_vars_reach_components(world: dict, monkeypatch, tmp_path) -> None:
    # Codex round 2: VERDICT_REVEAL_HELDOUT and VERDICT_SECRETS_DIR exist on teammate branches.
    for key, value in {
        "VERDICT_REVEAL_HELDOUT": "1",
        "VERDICT_SECRETS_DIR": "/somewhere/.secrets",
        "SIE_EXPECTED_CAUSE": "memory_limit_too_low",
        "VERDICT_PROM_URL": "http://127.0.0.1:9090",
        # Model calls go through `claude -p` on the Max plan: an API key in the env would
        # silently take precedence over the login, so it must not reach components.
        "ANTHROPIC_API_KEY": "test-key",
        "CLAUDE_CONFIG_DIR": "/home/someone/.claude",
        "CLAUDE_CODE_OAUTH_TOKEN": "test-oauth",
    }.items():
        monkeypatch.setenv(key, value)
    dump = tmp_path / "evidence.json"
    _wrap(world, "evidence", dump)
    _run(world)
    env = json.loads(dump.read_text())["env"]
    for dropped in (
        "VERDICT_REVEAL_HELDOUT",
        "VERDICT_SECRETS_DIR",
        "SIE_EXPECTED_CAUSE",
        "ANTHROPIC_API_KEY",
    ):
        assert dropped not in env, dropped
    assert env["VERDICT_PROM_URL"] == "http://127.0.0.1:9090"
    assert env["CLAUDE_CONFIG_DIR"] == "/home/someone/.claude"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "test-oauth"


def test_agent_acts_as_the_patcher_and_its_apply_reads_as_admin(world, monkeypatch, tmp_path):
    # P5: the agent's KUBECONFIG is .secrets/patcher.kubeconfig. P3's verify reads with
    # --context kind-verdict, which only the admin kubeconfig has, so its command carries it.
    secrets = world["root"] / ".secrets"
    secrets.mkdir()
    for name in ("patcher", "reader"):
        (secrets / f"{name}.kubeconfig").write_text("apiVersion: v1\n")
    monkeypatch.setenv("KUBECONFIG", "/admin/kubeconfig")
    dumps = {c: tmp_path / f"{c}.json" for c in ("evidence", "agent")}
    for comp, dump in dumps.items():
        _wrap(world, comp, dump)
    assert _run(world).passed
    agent = json.loads(dumps["agent"].read_text())["env"]
    evidence = json.loads(dumps["evidence"].read_text())["env"]
    assert agent["KUBECONFIG"] == str(secrets / "patcher.kubeconfig")
    assert evidence["KUBECONFIG"] == str(secrets / "reader.kubeconfig")
    assert agent["VERDICT_VERIFY_APPLY_CMD"].startswith("env KUBECONFIG=/admin/kubeconfig ")


def test_real_agent_without_its_scoped_kubeconfig_fails_naming_the_fix(world, monkeypatch):
    monkeypatch.setenv("VERDICT_AGENT_CMD", f"{PY} -c pass")
    result = _run(world, agent="real")
    step = _step(result, "agent")
    assert step.status == "fail"
    assert "patcher.kubeconfig" in step.detail and "make kubeconfigs" in step.detail


def test_incident_is_found_through_the_receivers_api_wherever_it_writes(world, tmp_path):
    # Alertmanager posts to one receiver per machine (:9095), often started from another
    # checkout, so its runs/incidents.jsonl is not ours. Its GET /incidents lists id + path.
    import http.server
    import threading

    elsewhere = tmp_path / "other-checkout" / "runs" / "inc-3f9a1c0b7e2d"
    old = tmp_path / "other-checkout" / "runs" / "inc-0000000000aa" / "incident.json"
    listed: list[dict] = [{"incident_id": "inc-0000000000aa", "path": str(old), "status": "frozen"}]

    class Receiver(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps(listed).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    inject = f"""
import json, pathlib, shutil, sys, urllib.request
d = pathlib.Path({str(elsewhere)!r}); d.mkdir(parents=True, exist_ok=True)
shutil.copy({str(FIXTURE / "incident.json")!r}, d / "incident.json")
"""
    comps = world["cfg"]["components"]
    comps["inject"]["real"] = {"cmd": ["{python}", "-c", inject, "{fault}"]}
    world["cfg"]["e2e"]["incidents_url"] = f"http://127.0.0.1:{server.server_port}/incidents"
    real_run = run_command

    def after_inject(name, *args, **kwargs):  # the receiver lists the incident once it exists
        step = real_run(name, *args, **kwargs)
        if name == "inject":
            listed.append(
                {
                    "incident_id": "inc-3f9a1c0b7e2d",
                    "path": str(elsewhere / "incident.json"),
                    "status": "frozen",
                }
            )
        return step

    import integration.e2e as e2e_mod

    e2e_mod.run_command = after_inject
    try:
        result = _run(world)
    finally:
        e2e_mod.run_command = real_run
        server.shutdown()
    assert _step(result, "incident").status == "ok", _step(result, "incident").detail
    assert result.incident_dir == world["root"] / "runs" / "inc-3f9a1c0b7e2d"
    assert (result.incident_dir / "incident.json").exists()
    assert not (world["root"] / "runs" / "incidents.jsonl").exists()


def test_cluster_status_is_checked_while_holding_the_lock(world: dict, monkeypatch, tmp_path):
    # On a shared cluster another session's fault may be live until it releases the lock:
    # checking status before the lock aborts runs that should queue, and proves nothing.
    import contextlib

    import integration.e2e as e2e_mod

    @contextlib.contextmanager
    def fake_lock(holder):
        monkeypatch.setenv("VERDICT_CLUSTER_LOCK_HELD", "/tmp/verdict-cluster.lock")
        yield 3

    monkeypatch.setattr(e2e_mod, "cluster_lock", fake_lock)
    seen = tmp_path / "status-seen.txt"
    record = (
        "import os, sys; open(sys.argv[1], 'a')"
        ".write(os.environ.get('VERDICT_CLUSTER_LOCK_HELD', 'NOT HELD') + '\\n')"
    )
    world["cfg"]["components"]["status"]["real"] = {"cmd": ["{python}", "-c", record, str(seen)]}
    result = _run(world, hold_lock=True)
    assert seen.read_text().splitlines() == ["/tmp/verdict-cluster.lock"] * 2
    assert _step(result, "status").status == "ok" and _step(result, "status_after").status == "ok"


def test_lock_timeout_lists_every_step_it_skipped(world: dict, monkeypatch) -> None:
    import contextlib

    import integration.e2e as e2e_mod
    from verdict_common.cluster import ClusterLockTimeout

    @contextlib.contextmanager
    def busy_lock(holder):
        raise ClusterLockTimeout("cluster lock still held by pid=1 pytest after 1800s")
        yield

    monkeypatch.setattr(e2e_mod, "cluster_lock", busy_lock)
    result = _run(world, hold_lock=True)
    statuses = {s.name: s.status for s in result.steps}
    assert statuses["lock"] == "fail"
    for name in ("status", "inject", "incident", "evidence", "agent", "clear", "status_after"):
        assert statuses.get(name) == "skip", name


def test_red_status_names_the_failing_rows_not_makes_error_line(world: dict) -> None:
    table = (
        "print(' FAIL  pods boutique            not Ready: frontend-x (of 13)'); "
        "print('  OK   alertmanager             healthy'); "
        "print('1 check(s) red'); print('make[1]: *** [status] Error 1'); raise SystemExit(2)"
    )
    world["cfg"]["components"]["status"]["real"] = {"cmd": ["{python}", "-c", table]}
    step = _step(_run(world), "status")
    assert step.status == "fail"
    assert "pods boutique" in step.detail and "frontend-x" in step.detail
    assert "Error 1" not in step.detail


def test_failed_verify_names_its_failed_checks_even_when_it_exits_nonzero(world, tmp_path):
    # P3's verify exits 1 when the contract fails; its last output line is JSON ("}").
    doc = json.loads((FIXTURE / "verify.json").read_text())
    doc["pass"] = False
    doc["checks"][0]["pass"] = False
    src = tmp_path / "failed-verify.json"
    src.write_text(json.dumps(doc))
    script = "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2]); print('}'); sys.exit(1)"
    world["cfg"]["components"]["verify_run"]["real"]["cmd"] = [
        "{python}",
        "-c",
        script,
        str(src),
        "{out}",
    ]
    step = _step(_run(world), "verify")
    assert step.status == "fail"
    assert doc["checks"][0]["name"] in step.detail and "exited 1: }" not in step.detail


THEN_EXIT = "import subprocess, sys; subprocess.call(sys.argv[2:]); sys.exit(int(sys.argv[1]))"


def _agent_exits(world: dict, code: int) -> None:
    """Run the mock agent as before, then exit with `code` (the real agent's exit codes)."""
    mock = world["cfg"]["components"]["agent"]["mock"]
    mock["cmd"] = ["{python}", "-c", THEN_EXIT, str(code), *mock["cmd"]]


def test_agent_exit_2_with_ask_human_is_a_normal_finish(world, monkeypatch, tmp_path):
    # S0 spec: 0 handled, 2 asked a human, 3 infra error. Exit 2 is not a crash.
    empty = tmp_path / "no-manifests"
    empty.mkdir()
    monkeypatch.setenv("VERDICT_MANIFESTS_ROOT", str(empty))  # mock agent: ask_human
    _agent_exits(world, 2)
    result = _run(world)
    agent = _step(result, "agent")
    assert agent.status == "ok" and "ask_human" in agent.detail
    assert _step(result, "apply").status == "skip"
    assert not result.passed  # an ask_human verdict never passes


def test_agent_exit_2_without_ask_human_fails_naming_the_decision(world: dict) -> None:
    _agent_exits(world, 2)  # mock agent applies a fix (verdict v1.0 decision: fixed)
    agent = _step(_run(world), "agent")
    assert agent.status == "fail"
    assert "exit 2" in agent.detail and "decision" in agent.detail and "'fixed'" in agent.detail


def test_agent_infra_exit_3_is_a_failure(world: dict) -> None:
    _agent_exits(world, 3)
    assert _step(_run(world), "agent").status == "fail"


def test_fixture_runs_ignore_alerts_firing_on_the_machines_cluster(world: dict, monkeypatch):
    # A Prometheus answering "boutique alerts firing", as the live one does while another
    # session's fault is in: fixture runs must still pass (6 tests failed this way).
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    body = json.dumps(
        {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {"alertname": "HighErrorRate"}, "value": [0, "1"]}],
            },
        }
    ).encode()

    class Loud(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Loud)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("VERDICT_PROM_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("VERDICT_E2E_QUIET_S", "0")
        assert _step(_run(world), "status").status == "ok"
    finally:
        server.shutdown()
