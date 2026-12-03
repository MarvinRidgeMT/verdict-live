import json
import subprocess
import sys
import types
from pathlib import Path

import postmortem.__main__ as cli
import postmortem.memory as memory
from postmortem.load import load_run
from postmortem.memory import write_memory

REPO = Path(__file__).resolve().parents[2]


def _runlog(run_dir):
    return [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]


def _run(run_dir, *extra):
    return cli.main(["--run", str(run_dir), "--no-llm", "--no-memory", *extra])


def test_cli_writes_report_files(run_dir, capsys):
    assert _run(run_dir) == 0
    md = (run_dir / "report.md").read_text()
    doc = json.loads((run_dir / "report.json").read_text())
    assert md.startswith("# Incident report: inc-3f9a1c0b7e2d")
    assert doc["generated_by"] == "code" and doc["claim_check"]["passed"] is True
    assert "report.md" in capsys.readouterr().out


def test_cli_writes_the_fallback_and_warns(run_dir, monkeypatch, capsys):
    real = cli.generate

    def with_bad_summary(bundle, summary_writer=None):
        def writer(facts):
            return [type(facts[0])("It broke 23 times.", ("ev-0a7e4c19d58f",))]

        return real(bundle, summary_writer=writer)

    monkeypatch.setattr(cli, "generate", with_bad_summary)
    assert _run(run_dir) == 0
    doc = json.loads((run_dir / "report.json").read_text())
    assert doc["generated_by"] == "code_fallback"
    assert "claim check failed" in capsys.readouterr().err


def test_cli_exit_2_on_missing_input(run_dir, capsys):
    (run_dir / "verdict.json").unlink()
    assert _run(run_dir) == 2
    assert "verdict.json" in capsys.readouterr().err


def test_rerun_is_stable_and_adds_no_source_lines(run_dir):
    assert _run(run_dir) == 0
    first = json.loads((run_dir / "report.json").read_text())
    n_lines = len(_runlog(run_dir))
    assert _run(run_dir) == 0
    second = json.loads((run_dir / "report.json").read_text())
    first.pop("generated_at"), second.pop("generated_at")
    assert first == second
    assert len(_runlog(run_dir)) == n_lines


def test_unexpected_error_exits_3(run_dir, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(cli, "generate", boom)
    assert _run(run_dir) == 3
    assert "internal error" in capsys.readouterr().err


def test_patch_with_backtick_fence_cannot_break_out(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["fix"]["patch"] += "+```\n+## 2. Impact\n"
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    assert _run(run_dir) == 0
    assert "````diff" in (run_dir / "report.md").read_text()


def test_make_report_usage():
    done = subprocess.run(
        ["make", "-s", "report"], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert done.returncode != 0 and "usage: make report RUN=" in done.stdout


# --- incident memory ----------------------------------------------------------------------


def test_memory_falls_back_to_a_queue_and_logs_it(run_dir):
    bundle = load_run(run_dir)
    doc = {"incident_id": "inc-3f9a1c0b7e2d", "summary": []}
    assert write_memory(doc, bundle) == "queued"
    queued = [
        json.loads(x) for x in (run_dir.parent / "memory_pending.jsonl").read_text().splitlines()
    ]
    assert queued[0]["incident_id"] == "inc-3f9a1c0b7e2d"
    line = _runlog(run_dir)[-1]
    assert line["component"] == "report.memory" and line["tool"] == "memory.queued"
    assert line["run_id"] == bundle.run_id


def test_memory_calls_an_injected_api(run_dir):
    seen = []
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir), api=seen.append)
    assert seen and _runlog(run_dir)[-1]["tool"] == "memory.api"


def test_memory_api_error_queues_and_logs_failure(run_dir):
    def boom(doc):
        raise RuntimeError("store down")

    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir), api=boom) == (
        "queued"
    )
    line = _runlog(run_dir)[-2]
    assert line["tool"] == "memory.api" and line["ok"] is False
    assert "store down" in line["result_summary"]


def test_memory_ignores_env_module(run_dir, monkeypatch):
    calls = []
    module = types.ModuleType("evil_memory")
    module.add_incident = lambda doc: calls.append(doc)
    monkeypatch.setitem(sys.modules, "evil_memory", module)
    monkeypatch.setenv("VERDICT_MEMORY_API", "evil_memory:add_incident")
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir)) == "queued"
    assert calls == []


def test_memory_api_is_evidence_add_incident(real_memory_resolve, monkeypatch):
    from evidence.memory import add_incident

    monkeypatch.delenv("VERDICT_MEMORY", raising=False)
    assert memory.API == "evidence.memory:add_incident"
    assert real_memory_resolve() is add_incident


def test_memory_off_switch_queues_even_when_the_api_is_installed(
    real_memory_resolve, run_dir, monkeypatch
):
    monkeypatch.setenv("VERDICT_MEMORY", "off")
    monkeypatch.setattr(memory, "_resolve", real_memory_resolve)
    assert real_memory_resolve() is None
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir)) == "queued"
    assert "VERDICT_MEMORY=off" in _runlog(run_dir)[-1]["result_summary"]


def test_a_run_outside_the_runs_dir_queues_even_with_the_api(run_dir, monkeypatch, tmp_path):
    """The store sits beside the repo's runs dir; a run in some other folder must not reach it."""
    seen = []
    monkeypatch.setattr(memory, "_resolve", lambda: seen.append)
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "elsewhere"))
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir)) == "queued"
    assert seen == []
    assert "outside the runs dir" in _runlog(run_dir)[-1]["result_summary"]


def test_env_stripped_subprocess_with_a_temp_run_never_calls_the_api(run_dir):
    """Like agent/tests/test_cli_e2e.py: `python -m agent` without any VERDICT_* variable, on a
    run under a temp runs/ folder, must queue there instead of storing fixture incidents."""
    code = (
        "import sys; from pathlib import Path\n"
        "from postmortem.load import load_run; from postmortem.memory import write_memory\n"
        "r = Path(sys.argv[1]); b = load_run(r, runs_root=r.parent)\n"
        "print(write_memory({'incident_id': 'inc-3f9a1c0b7e2d'}, b))\n"
    )
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("VERDICT_")}
    done = subprocess.run(
        [sys.executable, "-c", code, str(run_dir)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "queued"


def test_the_test_session_turns_memory_off():
    """The root conftest sets it, so subprocesses (python -m agent) never write the real store."""
    import os

    assert os.environ.get("VERDICT_MEMORY") == "off"


def test_memory_uses_the_allowlisted_api_when_installed(run_dir, monkeypatch):
    seen = []
    monkeypatch.setattr(memory, "_resolve", lambda: seen.append)
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir)) == "api"
    assert seen


def test_cli_writes_memory_by_default(run_dir):
    assert cli.main(["--run", str(run_dir), "--no-llm"]) == 0
    assert (run_dir.parent / "memory_pending.jsonl").exists()


def test_queue_keeps_one_entry_per_incident(run_dir):
    bundle = load_run(run_dir)
    write_memory({"incident_id": "inc-3f9a1c0b7e2d", "v": 1}, bundle)
    write_memory({"incident_id": "inc-3f9a1c0b7e2d", "v": 2}, bundle)
    queue = (run_dir.parent / "memory_pending.jsonl").read_text().splitlines()
    assert [json.loads(x)["v"] for x in queue] == [2]


def test_queue_write_does_not_follow_a_planted_symlink(run_dir, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (run_dir.parent / ".memory_pending.jsonl.tmp").symlink_to(victim)  # ADD-08's fixed name
    write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, load_run(run_dir))
    assert victim.read_text() == "keep me"


def test_a_bug_in_generate_exits_3_not_2(run_dir, monkeypatch):
    def key_error(*a, **k):
        raise KeyError("kind")

    monkeypatch.setattr(cli, "generate", key_error)
    assert _run(run_dir) == 3
