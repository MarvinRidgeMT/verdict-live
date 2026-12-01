import json
import sys
import types
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

import postmortem.__main__ as cli
from postmortem import link_for
from postmortem.memory import write_memory

SCHEMA = Path(__file__).resolve().parents[2] / "contracts" / "postmortem.schema.json"


def _runlog(run_dir):
    return [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]


def test_cli_writes_markdown_and_schema_valid_json(run_dir, capsys):
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 0
    md = (run_dir / "postmortem.md").read_text()
    doc = json.loads((run_dir / "postmortem.json").read_text())
    assert md.startswith("# Postmortem: inc-3f9a1c0b7e2d")
    validator = Draft202012Validator(json.loads(SCHEMA.read_text()), format_checker=FormatChecker())
    assert list(validator.iter_errors(doc)) == []
    assert "postmortem.md" in capsys.readouterr().out


def test_cli_refuses_to_write_when_a_sentence_is_uncited(run_dir, monkeypatch, capsys):
    real = cli.to_markdown
    monkeypatch.setattr(cli, "to_markdown", lambda pm: real(pm) + "\n## 2. Impact\n\n- Made up.\n")
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 1
    assert not (run_dir / "postmortem.md").exists()
    assert not (run_dir / "postmortem.json").exists()
    assert "no evidence id" in capsys.readouterr().err


def test_cli_exit_2_on_missing_input(run_dir, capsys):
    (run_dir / "verdict.json").unlink()
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 2
    assert "verdict.json" in capsys.readouterr().err


def test_rerun_is_stable_and_adds_no_source_lines(run_dir):
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 0
    first = json.loads((run_dir / "postmortem.json").read_text())
    n_lines = len(_runlog(run_dir))
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 0
    second = json.loads((run_dir / "postmortem.json").read_text())
    first.pop("generated_at"), second.pop("generated_at")
    assert first == second
    assert len(_runlog(run_dir)) == n_lines


def test_memory_falls_back_to_a_queue_and_logs_it(run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_MEMORY_API", "no_such_module_xyz:add_incident")
    doc = {"incident_id": "inc-3f9a1c0b7e2d", "summary": []}
    assert write_memory(doc, run_dir) == "queued"
    queued = [
        json.loads(x) for x in (run_dir.parent / "memory_pending.jsonl").read_text().splitlines()
    ]
    assert queued[0]["incident_id"] == "inc-3f9a1c0b7e2d"
    line = _runlog(run_dir)[-1]
    assert line["component"] == "postmortem.memory" and line["tool"] == "memory.queued"


def test_memory_calls_the_api_when_installed(run_dir, monkeypatch):
    seen = []
    module = types.ModuleType("fake_memory_api")
    module.add_incident = lambda doc: seen.append(doc) or "mem-1"
    monkeypatch.setitem(sys.modules, "fake_memory_api", module)
    monkeypatch.setenv("VERDICT_MEMORY_API", "fake_memory_api:add_incident")
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, run_dir) == "api"
    assert seen and _runlog(run_dir)[-1]["tool"] == "memory.api"


def test_memory_api_error_queues_and_logs_failure(run_dir, monkeypatch):
    module = types.ModuleType("broken_memory_api")

    def boom(doc):
        raise RuntimeError("store down")

    module.add_incident = boom
    monkeypatch.setitem(sys.modules, "broken_memory_api", module)
    monkeypatch.setenv("VERDICT_MEMORY_API", "broken_memory_api:add_incident")
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, run_dir) == "queued"
    line = _runlog(run_dir)[-2]
    assert line["tool"] == "memory.api" and line["ok"] is False
    assert "store down" in line["result_summary"]


def test_cli_writes_memory_by_default(run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_MEMORY_API", "no_such_module_xyz:add_incident")
    assert cli.main(["--run-dir", str(run_dir)]) == 0
    assert (run_dir.parent / "memory_pending.jsonl").exists()


def test_link_for_points_at_the_markdown():
    assert link_for("inc-3f9a1c0b7e2d") == "runs/inc-3f9a1c0b7e2d/postmortem.md"


def test_queue_keeps_one_entry_per_incident(run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_MEMORY_API", "no_such_module_xyz:add_incident")
    write_memory({"incident_id": "inc-3f9a1c0b7e2d", "v": 1}, run_dir)
    write_memory({"incident_id": "inc-3f9a1c0b7e2d", "v": 2}, run_dir)
    queue = (run_dir.parent / "memory_pending.jsonl").read_text().splitlines()
    assert [json.loads(x)["v"] for x in queue] == [2]


def test_import_error_inside_the_memory_module_is_a_failure_not_absence(
    run_dir, monkeypatch, tmp_path
):
    pkg = tmp_path / "pkg_with_bad_import"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("import does_not_exist_xyz\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("VERDICT_MEMORY_API", "pkg_with_bad_import:add_incident")
    assert write_memory({"incident_id": "inc-3f9a1c0b7e2d"}, run_dir) == "queued"
    line = _runlog(run_dir)[-2]
    assert line["tool"] == "memory.api" and line["ok"] is False


def test_unexpected_error_exits_3_not_1(run_dir, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(cli, "build_postmortem", boom)
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 3
    assert "internal error" in capsys.readouterr().err


def test_patch_with_backtick_fence_cannot_break_out(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["fix"]["patch"] += "+```\n+## 2. Impact\n"
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    assert cli.main(["--run-dir", str(run_dir), "--no-memory"]) == 0
    assert "````diff" in (run_dir / "postmortem.md").read_text()
