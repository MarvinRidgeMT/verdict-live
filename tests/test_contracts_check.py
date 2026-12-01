"""scripts/ci/contracts_check.py: examples and team samples/fixtures validate against contracts/."""

import json
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "ci"))

import contracts_check  # noqa: E402


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copytree(REPO / "contracts", tmp_path / "contracts")
    return tmp_path


def _example(name: str) -> dict:
    return json.loads((REPO / "contracts" / "examples" / f"{name}.example.json").read_text())


def test_repo_contracts_pass() -> None:
    assert contracts_check.main([str(REPO)]) == 0


def test_finds_samples_and_fixtures_but_not_venv(tree: Path) -> None:
    rels = ("agent/samples/verdict.json", "sie/fixtures/runlog.jsonl", ".venv/x/samples/a.json")
    for rel in rels:
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text("{}")
    found = {p.relative_to(tree).as_posix() for p in contracts_check.find_samples(tree)}
    assert {"agent/samples/verdict.json", "sie/fixtures/runlog.jsonl"} <= found
    assert "contracts/examples/verdict.example.json" in found
    assert not any(p.startswith(".venv") for p in found)


def test_schema_for_matches_first_name_token(tree: Path) -> None:
    schemas = contracts_check.load_schemas(tree / "contracts")
    assert contracts_check.schema_for(Path("verdict.json"), schemas) == "verdict"
    assert contracts_check.schema_for(Path("verdict_oom-2.json"), schemas) == "verdict"
    assert contracts_check.schema_for(Path("runlog-day1.jsonl"), schemas) == "runlog"
    assert contracts_check.schema_for(Path("evidence.json"), schemas) is None


def test_invalid_sample_fails(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = {k: v for k, v in _example("verdict").items() if k != "schema_version"}
    (tree / "agent" / "samples").mkdir(parents=True)
    (tree / "agent" / "samples" / "verdict.json").write_text(json.dumps(bad))
    assert contracts_check.main([str(tree)]) == 1
    assert "agent/samples/verdict.json" in capsys.readouterr().out


def test_bad_jsonl_line_is_named(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = json.dumps(_example("runlog"))
    (tree / "fixtures").mkdir()
    (tree / "fixtures" / "runlog.jsonl").write_text(f"{good}\n{{}}\n")
    assert contracts_check.main([str(tree)]) == 1
    assert "fixtures/runlog.jsonl:2" in capsys.readouterr().out


def test_unparseable_json_fails(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "samples").mkdir()
    (tree / "samples" / "incident.json").write_text("{not json")
    assert contracts_check.main([str(tree)]) == 1
    assert "samples/incident.json" in capsys.readouterr().out


def test_sample_without_schema_is_skipped(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "samples").mkdir()
    (tree / "samples" / "evidence.json").write_text("{}")
    assert contracts_check.main([str(tree)]) == 0
    assert "skipped samples/evidence.json" in capsys.readouterr().out


def test_unmatched_contract_example_fails(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "contracts" / "examples" / "evidnce.example.json").write_text("{}")
    assert contracts_check.main([str(tree)]) == 1
    assert "contracts/examples/evidnce.example.json" in capsys.readouterr().out


def test_jsonl_contract_examples_are_checked(tree: Path) -> None:
    (tree / "contracts" / "examples" / "runlog.day1.jsonl").write_text("{}\n")
    assert contracts_check.main([str(tree)]) == 1


def test_no_schemas_fails(tmp_path: Path) -> None:
    (tmp_path / "contracts").mkdir()
    assert contracts_check.main([str(tmp_path)]) == 1


def test_other_worktrees_are_not_walked(tree: Path) -> None:
    bad = tree / ".claude" / "worktrees" / "x" / "samples" / "verdict.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{}")
    assert contracts_check.main([str(tree)]) == 0
