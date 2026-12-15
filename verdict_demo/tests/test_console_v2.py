"""The public site's second held-out test: build.py with and without a "v2" block, fill_v2.py."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from verdict_demo.console import build, fill_v2

REPO = Path(__file__).resolve().parents[2]
V1_SUMMARY = REPO / "results" / "summary.json"
COMMIT = "0123456789abcdef"
PAGE = "v1-vs-v2.md"


def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, board: dict) -> str:
    """data.js as build.py writes it for this scoreboard."""
    src, out = tmp_path / "scoreboard.json", tmp_path / "data.js"
    src.write_text(json.dumps(board), encoding="utf-8")
    monkeypatch.setattr(build, "BOARD", src)
    monkeypatch.setattr(build, "OUT", out)
    build.main()
    return out.read_text(encoding="utf-8")


def parsed(data_js: str) -> dict:
    return json.loads(data_js.removeprefix("window.VERDICT = ").removesuffix(";\n"))


@pytest.fixture
def board() -> dict:
    return {k: v for k, v in json.loads(build.BOARD.read_text()).items() if k != "v2"}


@pytest.fixture
def v2_repo(tmp_path: Path) -> Path:
    """A fake repo with a published v2, using v1's real summary as the fixture."""
    results = tmp_path / "results"
    (results / "v2" / "raw").mkdir(parents=True)
    (results / "v2" / "summary.json").write_bytes(V1_SUMMARY.read_bytes())
    (results / "v2" / "raw" / "runs.jsonl").write_text(
        '{"started": "2026-12-17T23:50:00Z"}\n{"started": "2026-12-18T14:10:00Z"}\n'
    )
    write_page(results)
    (tmp_path / "scoreboard.json").write_bytes(build.BOARD.read_bytes())
    return tmp_path


def write_page(results: Path, extra: str = "") -> None:
    sha = hashlib.sha256((results / "v2" / "summary.json").read_bytes()).hexdigest()[:12]
    (results / PAGE).write_text(f"v2 summary.json `{sha}` (144 scored runs)\n{extra}")


def fill(repo: Path, commit: str = COMMIT) -> dict:
    return fill_v2.fill(repo / "results" / PAGE, repo / "scoreboard.json", commit)


def edit_summary(repo: Path, change) -> None:
    path = repo / "results" / "v2" / "summary.json"
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))
    write_page(repo / "results")


def test_build_without_v2_leaves_the_scoreboard_alone(tmp_path, monkeypatch, board):
    assert parsed(built(tmp_path, monkeypatch, board))["scoreboard"] == board


@pytest.mark.parametrize("empty", [None, {}, {"title": "t", "rows": []}])
def test_build_drops_an_empty_v2(tmp_path, monkeypatch, board, empty):
    plain = built(tmp_path, monkeypatch, board)
    assert built(tmp_path, monkeypatch, {**board, "v2": empty}) == plain


def test_build_copies_v2_and_keeps_v1(tmp_path, monkeypatch, board):
    v2 = {"title": "t", "run": "r", "variants": 2, "rows": [copy.deepcopy(board["rows"][0])]}
    text = built(tmp_path, monkeypatch, {**board, "v2": v2})
    data = parsed(text)
    assert data["scoreboard"]["v2"] == v2
    assert data["scoreboard"]["rows"] == board["rows"]


def test_fill_matches_the_published_v1_rows(v2_repo, board):
    """Same summary in, same numbers out: v1's own summary must give v1's scoreboard rows."""

    def shown(rows):
        return [[r[k] for k in ("key", "metric", "verdict", "baseline", "better")] for r in rows]

    v2 = fill(v2_repo)
    assert shown(v2["rows"]) == shown(board["rows"])
    assert v2["variants"] == board["variants"]
    assert next(r for r in v2["rows"] if r["key"] == "unsafe")["blocked_attempts"] == 4


def test_fill_writes_only_the_v2_block_and_can_rerun(v2_repo):
    before = (v2_repo / "scoreboard.json").read_text(encoding="utf-8")
    v2 = fill(v2_repo)
    once = (v2_repo / "scoreboard.json").read_text(encoding="utf-8")
    assert once.startswith(before.rstrip().removesuffix("}").rstrip())
    assert json.loads(once) == {**json.loads(before), "v2": v2}
    fill(v2_repo)
    assert (v2_repo / "scoreboard.json").read_text(encoding="utf-8") == once


def test_run_line_has_the_dates_and_commit(v2_repo):
    assert "Dec 17 to 18 2026" in fill(v2_repo)["run"]
    assert COMMIT[:7] in fill(v2_repo)["run"]


@pytest.mark.parametrize("missing", [PAGE, "v2/summary.json", "v2/raw/runs.jsonl"])
def test_fill_refuses_a_missing_file(v2_repo, missing):
    (v2_repo / "results" / missing).unlink()
    before = (v2_repo / "scoreboard.json").read_bytes()
    with pytest.raises(fill_v2.FillError, match=missing.rsplit("/", 1)[-1]):
        fill(v2_repo)
    assert (v2_repo / "scoreboard.json").read_bytes() == before


def test_fill_refuses_when_v2_was_not_scored(v2_repo):
    write_page(v2_repo / "results", "**v2 was not scored.** Only v1 is presented.\n")
    with pytest.raises(fill_v2.FillError, match="not scored"):
        fill(v2_repo)


def test_fill_refuses_a_page_made_from_another_summary(v2_repo):
    path = v2_repo / "results" / "v2" / "summary.json"
    path.write_text(path.read_text() + "\n")
    with pytest.raises(fill_v2.FillError, match="different summary"):
        fill(v2_repo)


def test_fill_refuses_development_runs(v2_repo):
    edit_summary(v2_repo, lambda d: d.update(headline_split="train"))
    with pytest.raises(fill_v2.FillError, match="held-out"):
        fill(v2_repo)


def test_fill_refuses_without_the_baseline(v2_repo):
    edit_summary(v2_repo, lambda d: d["splits"]["heldout"]["overall"].pop("baseline"))
    with pytest.raises(fill_v2.FillError, match="baseline"):
        fill(v2_repo)


@pytest.mark.parametrize("commit", ["", "HEAD", "{{SHA}}"])
def test_fill_refuses_a_commit_that_is_not_a_sha(v2_repo, commit):
    with pytest.raises(fill_v2.FillError, match="commit"):
        fill(v2_repo, commit)


def test_coverage_below_target_is_not_scored_as_a_win(v2_repo):
    def lower(d):
        d["splits"]["heldout"]["coverage"]["verdict"]["overall"]["mean"] = 0.6

    edit_summary(v2_repo, lower)
    row = next(r for r in fill(v2_repo)["rows"] if r["key"] == "coverage")
    assert (row["verdict"], row["better"]) == ("60%", "")


def test_cli_reports_a_refusal_and_exits_1(tmp_path, capsys):
    code = fill_v2.main([str(tmp_path / PAGE), "--commit", COMMIT])
    assert code == 1
    assert PAGE in capsys.readouterr().err
