"""audit/prereg_check.py: pre-registration committed (and pushed) before the first baseline call."""

import json
import os
import subprocess
from pathlib import Path

import prereg_check
import pytest

REPO = Path(__file__).resolve().parents[2]


PREREG_V1 = "# Pre-registration\n\nN = 100 runs.\n\n## Deviations\n\nNone yet.\n"


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
    }
    if date:
        env |= {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str], date: str, msg: str = "c") -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", msg, date=date)
    return _git(repo, "rev-parse", "HEAD")


def _baseline_log(runs: Path, *stamps: str) -> None:
    runs.mkdir(parents=True, exist_ok=True)
    lines = [{"tier": "1", "ts": "2026-12-01T00:00:00.000Z"}]
    lines += [{"tier": "baseline", "ts": ts} for ts in stamps]
    (runs / "run-aaaaaaaaaaaa.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _commit(r, {"README.md": "x\n"}, "2026-11-30T10:00:00Z")
    return r


def _check(repo: Path, runs: Path, **kw) -> prereg_check.Report:
    return prereg_check.check(
        repo=repo,
        prereg="eval/PREREGISTRATION.md",
        heldout_hash="faults/heldout.sha256",
        runs=runs,
        **kw,
    )


def test_prereg_and_hash_before_first_baseline_pass(repo: Path, tmp_path: Path) -> None:
    _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "abc  x.yaml\n"},
        "2026-12-02T09:00:00Z",
    )
    _baseline_log(tmp_path / "runs", "2026-12-03T12:00:00.000Z", "2026-12-02T18:00:00.000Z")
    report = _check(repo, tmp_path / "runs")
    assert report.status == "ok", report.findings
    assert report.first_baseline == "2026-12-02T18:00:00.000Z"


def test_prereg_committed_after_first_baseline_is_a_finding(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {"faults/heldout.sha256": "abc  x.yaml\n"}, "2026-12-02T09:00:00Z")
    _commit(repo, {"eval/PREREGISTRATION.md": PREREG_V1}, "2026-12-03T09:00:00Z")
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    report = _check(repo, tmp_path / "runs")
    assert report.status == "finding"
    assert any("eval/PREREGISTRATION.md" in f and "after" in f for f in report.findings)


def test_missing_prereg_is_a_finding(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {"faults/heldout.sha256": "abc  x.yaml\n"}, "2026-12-02T09:00:00Z")
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    report = _check(repo, tmp_path / "runs")
    assert report.status == "finding"
    assert any("never committed" in f for f in report.findings)


def test_no_baseline_runs_is_not_checkable(repo: Path, tmp_path: Path) -> None:
    _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "a\n"},
        "2026-12-02T09:00:00Z",
    )
    report = _check(repo, tmp_path / "missing-runs")
    assert report.status == "not_checkable"


def test_edit_after_first_baseline_needs_a_deviations_entry(repo: Path, tmp_path: Path) -> None:
    _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "a\n"},
        "2026-12-02T09:00:00Z",
    )
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    sneaky = _commit(
        repo, {"eval/PREREGISTRATION.md": PREREG_V1.replace("100", "60")}, "2026-12-03T09:00:00Z"
    )
    report = _check(repo, tmp_path / "runs")
    assert report.status == "finding"
    assert any(sneaky[:12] in f and "Deviations" in f for f in report.findings)


def test_edit_after_first_baseline_with_deviations_entry_passes(repo: Path, tmp_path: Path) -> None:
    _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "a\n"},
        "2026-12-02T09:00:00Z",
    )
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    honest = PREREG_V1.replace("100", "60").replace(
        "None yet.", "- Dec 3: N cut to 60 (cluster time)."
    )
    _commit(repo, {"eval/PREREGISTRATION.md": honest}, "2026-12-03T09:00:00Z")
    report = _check(repo, tmp_path / "runs")
    assert report.status == "ok", report.findings


def test_extract_section_stops_at_next_heading_of_same_level() -> None:
    text = "# T\n## Deviations\n- a\n### detail\n- b\n## Next\n- c\n"
    assert (
        prereg_check.extract_section(text, "Deviations") == "## Deviations\n- a\n### detail\n- b\n"
    )
    assert prereg_check.extract_section(text, "Missing") == ""


@pytest.mark.parametrize("heading", ["## 8. Deviations", "## 8 Deviations", "## 3.2) Deviations"])
def test_extract_section_ignores_a_section_number(heading: str) -> None:
    text = f"# T\n## 7. Machines\n- m\n{heading}\n- a\n## 9. Next\n- c\n"
    assert prereg_check.extract_section(text, "Deviations") == f"{heading}\n- a\n"
    # a number is only skipped in front: these are other titles
    assert prereg_check.extract_section("## Deviations 2\n- x\n", "Deviations") == ""
    assert prereg_check.extract_section("## 8.Deviations\n- x\n", "Deviations") == ""


def test_real_preregistration_has_a_deviations_section() -> None:
    text = (REPO / "eval" / "verdict_eval" / "PREREGISTRATION.md").read_text(encoding="utf-8")
    section = prereg_check.extract_section(text, prereg_check.DEVIATIONS)
    assert section.startswith("## 8. Deviations")
    assert "| 2026-12-03" in section  # the table rows, not just the heading


def test_numbered_deviations_entry_passes(repo: Path, tmp_path: Path) -> None:
    numbered = PREREG_V1.replace("## Deviations", "## 8. Deviations")
    _commit(
        repo,
        {"eval/PREREGISTRATION.md": numbered, "faults/heldout.sha256": "a\n"},
        "2026-12-02T09:00:00Z",
    )
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    honest = numbered.replace("100", "60").replace("None yet.", "- Dec 3: N cut to 60.")
    _commit(repo, {"eval/PREREGISTRATION.md": honest}, "2026-12-03T09:00:00Z")
    sneaky = _commit(
        repo,
        {"eval/PREREGISTRATION.md": honest.replace("N = 60 runs.", "N = 50 runs.")},
        "2026-12-03T10:00:00Z",
    )
    report = _check(repo, tmp_path / "runs")
    assert report.status == "finding"
    flagged = [f for f in report.findings if "Deviations" in f]
    assert len(flagged) == 1 and sneaky[:12] in flagged[0]  # the honest edit is not flagged


def test_push_after_first_baseline_is_a_finding_even_with_old_commit_date(
    repo: Path, tmp_path: Path
) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    sha = _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "a\n"},
        "2026-12-01T09:00:00Z",
    )  # backdated
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    events = [
        {
            "pushed_at": "2026-12-04T08:00:00Z",
            "before": before,
            "after": sha,
            "ref": "refs/heads/main",
            "push_type": "normal",
        }
    ]

    def fake_gh(cmd: list[str]) -> tuple[int, str]:
        assert cmd[:2] == ["gh", "api"]
        return 0, json.dumps(events)

    report = _check(repo, tmp_path / "runs", github_repo="o/r", gh=fake_gh)
    assert report.status == "finding"
    assert any("pushed" in f and "2026-12-04T08:00:00Z" in f for f in report.findings)


def test_push_before_first_baseline_passes(repo: Path, tmp_path: Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    sha = _commit(
        repo,
        {"eval/PREREGISTRATION.md": PREREG_V1, "faults/heldout.sha256": "a\n"},
        "2026-12-01T09:00:00Z",
    )
    _baseline_log(tmp_path / "runs", "2026-12-02T18:00:00.000Z")
    events = [
        {
            "pushed_at": "2026-12-01T09:05:00Z",
            "before": before,
            "after": sha,
            "ref": "refs/heads/main",
            "push_type": "normal",
        }
    ]
    report = _check(
        repo, tmp_path / "runs", github_repo="o/r", gh=lambda cmd: (0, json.dumps(events))
    )
    assert report.status == "ok", report.findings
