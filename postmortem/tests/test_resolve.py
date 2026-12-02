"""Run resolution and run identity (S4 Task 1): which folder, which run, which lines."""

import json
import shutil
from pathlib import Path

import pytest

from postmortem import load
from postmortem.load import RunInputError, load_run, reload, resolve_run

INCIDENT = "inc-3f9a1c0b7e2d"
RUN = "run-8c41e07b2a9d"
AGENT_FILES = ("verdict.json", "evidence.json", "runlog.jsonl")
INCIDENT_FILES = ("incident.json", "apply.json", "verify.json")


def _lines(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines() if x]


def _write_lines(run_dir: Path, lines: list[dict]) -> None:
    (run_dir / "runlog.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))


@pytest.fixture
def split_layout(run_dir: Path) -> tuple[Path, Path]:
    """The live layout: agent files in runs/<run_id>/, incident files in runs/<incident_id>/."""
    agent = run_dir.parent / RUN
    agent.mkdir()
    for name in AGENT_FILES:
        shutil.move(run_dir / name, agent / name)
    for name in ("approval.json",):
        (run_dir / name).unlink(missing_ok=True)
    return agent, run_dir


def test_resolves_two_folder_layout(split_layout):
    agent, incident = split_layout
    assert resolve_run(agent) == (agent.resolve(), incident.resolve())
    bundle = load_run(agent)
    assert bundle.run_dir == agent.resolve()
    assert bundle.incident_dir == incident.resolve()
    assert bundle.apply["outcome"] == "verified"  # read from the incident folder
    assert bundle.run_id == RUN


def test_resolves_run_id_argument(split_layout):
    agent, _ = split_layout
    assert load_run(RUN).run_dir == agent.resolve()


def test_incident_folder_argument_refused(split_layout):
    with pytest.raises(RunInputError, match="pass the run folder or run id"):
        resolve_run(INCIDENT)


def test_single_folder_layout_still_works(run_dir):
    bundle = load_run(run_dir)
    assert bundle.run_dir == bundle.incident_dir == run_dir.resolve()
    assert bundle.run_id == RUN


def test_run_id_from_folder_name(split_layout):
    agent, _ = split_layout
    lines = _lines(agent)
    other = {**lines[0], "run_id": "run-aaaaaaaaaaaa", "evidence_id": "ev-aaaaaaaaaaaa"}
    _write_lines(agent, [*lines, other])
    bundle = load_run(agent)
    assert bundle.run_id == RUN
    assert "ev-aaaaaaaaaaaa" not in {x["evidence_id"] for x in bundle.runlog}


def test_folder_run_id_without_lines_refused(split_layout):
    agent, _ = split_layout
    renamed = agent.with_name("run-bbbbbbbbbbbb")
    agent.rename(renamed)
    with pytest.raises(RunInputError, match="no run-log line"):
        load_run(renamed)


def test_env_run_id_mismatch_refused(run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_RUN_ID", "run-cccccccccccc")
    with pytest.raises(RunInputError, match="VERDICT_RUN_ID"):
        load_run(run_dir)


def test_env_run_id_matching_is_fine(run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_RUN_ID", RUN)
    assert load_run(run_dir).run_id == RUN


def test_mixed_runs_refused(run_dir):
    lines = _lines(run_dir)
    other = {**lines[0], "run_id": "run-dddddddddddd", "evidence_id": "ev-dddddddddddd"}
    _write_lines(run_dir, [*lines, other])
    with pytest.raises(RunInputError, match="mixed runs"):
        load_run(run_dir)


def test_report_lines_do_not_count_as_another_run(run_dir):
    lines = _lines(run_dir)
    mine = {
        **lines[0],
        "run_id": "run-eeeeeeeeeeee",
        "component": "report.source",
        "evidence_id": "ev-eeeeeeeeeeee",
    }
    _write_lines(run_dir, [*lines, mine])
    assert load_run(run_dir).run_id == RUN


def test_other_run_lines_excluded(split_layout):
    agent, _ = split_layout
    lines = _lines(agent)
    other = {**lines[1], "run_id": "run-ffffffffffff", "evidence_id": "ev-ffffffffffff"}
    _write_lines(agent, [*lines, other])
    ids = {x["evidence_id"] for x in load_run(agent).runlog}
    assert "ev-ffffffffffff" not in ids and lines[1]["evidence_id"] in ids


def test_duplicate_evidence_id_refused(run_dir):
    lines = _lines(run_dir)
    _write_lines(run_dir, [*lines, {**lines[0], "result_summary": "forged 23"}])
    with pytest.raises(RunInputError, match="duplicate evidence_id"):
        load_run(run_dir)


def test_invalid_runlog_line_refused(run_dir):
    lines = _lines(run_dir)
    bad = {**lines[0], "incident_id": "inc-999999999999", "evidence_id": "ev-999999999999"}
    del bad["args_digest"]  # another incident's line, still malformed: refused before filtering
    _write_lines(run_dir, [*lines, bad])
    with pytest.raises(RunInputError, match="runlog.jsonl line"):
        load_run(run_dir)


@pytest.mark.parametrize(
    "forbidden", ["faults/ground_truth", "faults/heldout", "faults/.runs", "results"]
)
def test_symlinked_file_into_forbidden_root_refused(run_dir, forbidden, monkeypatch, tmp_path):
    fake_repo = tmp_path / "repo"
    target_dir = fake_repo / forbidden / "deep"
    target_dir.mkdir(parents=True)
    target = target_dir / "apply.json"
    shutil.copy(run_dir / "apply.json", target)
    (run_dir / "apply.json").unlink()
    (run_dir / "apply.json").symlink_to(target)
    monkeypatch.setattr(load, "FORBIDDEN", tuple(fake_repo / p for p in load.FORBIDDEN_PARTS))
    with pytest.raises(RunInputError, match="refusing to read"):
        load_run(run_dir)


def test_dotdot_path_into_forbidden_root_refused(run_dir, monkeypatch, tmp_path):
    secret = tmp_path / "results" / "e2e"
    shutil.copytree(run_dir, secret)
    monkeypatch.setattr(load, "FORBIDDEN", (tmp_path / "results",))
    with pytest.raises(RunInputError, match="refusing to read"):
        load_run(run_dir / ".." / "results" / "e2e")


def test_symlink_outside_runs_root_refused(run_dir, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere") / "verdict.json"
    shutil.copy(run_dir / "verdict.json", outside)
    (run_dir / "verdict.json").unlink()
    (run_dir / "verdict.json").symlink_to(outside)
    with pytest.raises(RunInputError, match="outside"):
        load_run(run_dir)


def test_external_run_dir_refused(run_dir, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "inc-3f9a1c0b7e2d"
    shutil.copytree(run_dir, elsewhere)
    with pytest.raises(RunInputError, match="outside"):
        load_run(elsewhere)


def test_reload_sees_new_lines(run_dir):
    bundle = load_run(run_dir)
    lines = _lines(run_dir)
    _write_lines(run_dir, [*lines, {**lines[0], "evidence_id": "ev-123123123123"}])
    assert "ev-123123123123" in {x["evidence_id"] for x in reload(bundle).runlog}
