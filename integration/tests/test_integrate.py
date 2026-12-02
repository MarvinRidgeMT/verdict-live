"""Evening integration routine: gate status, blockers by owner, report, dry run."""

import json
from datetime import datetime
from pathlib import Path

from integration.config import load_config
from integration.integrate import (
    CommandResult,
    DailyData,
    MergeOutcome,
    blockers_by_owner,
    gate_status,
    main,
    render_daily_report,
    update_gate_state,
)

CFG = load_config()
E2E_FAIL = {
    "passed": False,
    "fault": "oom-train-1",
    "modes": {"evidence": "mock", "agent": "real"},
    "facts": {
        "parts": {
            "evidence": "mock",
            "agent": "real",
            "inject": "real",
            "verify_apply": "missing",
            "score": "missing",
        }
    },
    "steps": [
        {
            "name": "agent",
            "component": "agent (Sid)",
            "status": "fail",
            "detail": "agent (Sid) exited 3: boom; log: results/e2e/run-x/logs/agent.log",
        },
        {"name": "clear", "component": "faults clear (Anish, P2)", "status": "ok", "detail": ""},
    ],
}


def _at(day: str, hour: int) -> datetime:
    return datetime.fromisoformat(f"{day}T{hour:02d}:30:00")


def test_gate_is_at_risk_only_after_midday_on_its_date() -> None:
    morning = {g.date: g.state for g in gate_status(CFG["gates"], _at("2026-12-02", 9), {})}
    afternoon = {g.date: g.state for g in gate_status(CFG["gates"], _at("2026-12-02", 13), {})}
    assert morning["2026-12-02"] == "open" and afternoon["2026-12-02"] == "at_risk"
    assert afternoon["2026-12-01"] == "missed" and afternoon["2026-12-03"] == "upcoming"


def test_passed_gate_keeps_its_evidence_link() -> None:
    state = {"2026-12-02": {"status": "passed", "evidence": "docs/integration/2026-12-02.md"}}
    [gate] = [
        g for g in gate_status(CFG["gates"], _at("2026-12-02", 15), state) if g.date == "2026-12-02"
    ]
    assert (gate.state, gate.evidence) == ("passed", "docs/integration/2026-12-02.md")


def test_dec2_gate_passes_only_with_real_agent_on_a_passing_e2e() -> None:
    passing_mock = {**E2E_FAIL, "passed": True}
    passing_real = {
        **E2E_FAIL,
        "passed": True,
        "modes": {"evidence": "mock", "agent": "real"},
        "facts": {**E2E_FAIL["facts"], "fixed": True},
    }
    passing_mock["modes"] = {"evidence": "mock", "agent": "mock"}
    assert update_gate_state({}, passing_mock, "docs/integration/x.md") == {}
    state = update_gate_state({}, passing_real, "docs/integration/x.md")
    assert state["2026-12-02"]["status"] == "passed"


def test_blockers_group_conflicts_failures_and_mocks_by_owner() -> None:
    merges = [MergeOutcome(14, "sid/agent", "Agent v1", "sidk", False, "conflict in agent/run.py")]
    ci = CommandResult(["make", "ci"], 0, "ok")
    blockers = blockers_by_owner(merges, ci, E2E_FAIL, CFG)
    assert any("#14" in b and "conflict" in b for b in blockers["sidk"])
    assert any("exited 3" in b for b in blockers["Sid"])
    assert any("still mocked" in b for b in blockers["Abhinav"])
    assert any("verify apply-and-check" in b for b in blockers["Anish, P3"])


def _data(now: datetime, **kw) -> DailyData:
    base = dict(
        date=now.date().isoformat(),
        now=now,
        branch=f"integration/{now.date()}",
        base_sha="abc1234",
        active=["anish/faults 1a2b3c4 Train variants"],
        merges=[
            MergeOutcome(12, "anish/faults", "Faults", "anish", True, "merged"),
            MergeOutcome(14, "sid/agent", "Agent v1", "sidk", False, "conflict in agent/run.py"),
        ],
        ci=CommandResult(["make", "ci"], 0, "113 passed"),
        e2e=E2E_FAIL,
        e2e_report="Verdict Live E2E  run-x  FAIL",
        contracts_changed=["contracts/verdict.schema.json (0.1 -> 0.2)"],
        gates=gate_status(CFG["gates"], now, {}),
        cut=None,
        notes=[],
    )
    base.update(kw)
    return DailyData(**base)


def test_report_puts_at_risk_banner_first_after_midday() -> None:
    text = render_daily_report(_data(_at("2026-12-02", 14)), CFG)
    first = text.splitlines()[0]
    assert "AT RISK" in first and "Tier 0 fixes OOMKilled live" in first
    assert "cut order" in text.splitlines()[1].lower()


def test_report_has_no_banner_in_the_morning_and_lists_everything() -> None:
    text = render_daily_report(_data(_at("2026-12-02", 9)), CFG)
    assert "AT RISK" not in text.splitlines()[0]
    for needle in (
        "#12",
        "#14",
        "conflict in agent/run.py",
        "make ci",
        "FAIL",
        "contracts/verdict.schema.json (0.1 -> 0.2)",
        "*Still mocked*",
        "*Blockers by owner*",
        "Sid:",
        "```",
    ):
        assert needle in text, needle


class FakeRunner:
    """Records commands; answers gh/git queries with canned output."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(
        self, cmd: list[str], cwd: Path | None = None, timeout: float = 60
    ) -> CommandResult:
        self.calls.append(cmd)
        if cmd[:3] == ["gh", "pr", "list"]:
            prs = [
                {
                    "number": 14,
                    "title": "Agent v1",
                    "headRefName": "sid/agent",
                    "author": {"login": "sidk"},
                    "isDraft": False,
                }
            ]
            return CommandResult(cmd, 0, json.dumps(prs))
        if cmd[:2] == ["git", "rev-parse"]:
            return CommandResult(cmd, 0, "abc1234")
        return CommandResult(cmd, 0, "")


def test_dry_run_changes_nothing_and_prints_the_plan(tmp_path: Path, capsys) -> None:
    runner = FakeRunner()
    code = main(["--dry-run", "--date", "2026-12-02", "--out-dir", str(tmp_path)], runner=runner)
    assert code == 0
    mutating = [
        c
        for c in runner.calls
        if c[:2] in (["git", "merge"], ["git", "worktree"], ["git", "branch"])
        or "merge" in c
        or c[:1] == ["make"]
    ]
    assert mutating == []
    assert not any(tmp_path.iterdir())  # no report file written
    out = capsys.readouterr().out
    assert "would merge #14 sid/agent" in out
    assert any(c[:3] == ["gh", "pr", "list"] and "ready-to-integrate" in c for c in runner.calls)


def test_open_gate_shows_its_note_when_no_evidence_yet() -> None:
    state = {"2026-12-01": {"status": "open", "note": "cluster control plane up; stack pending"}}
    [gate] = [
        g for g in gate_status(CFG["gates"], _at("2026-11-30", 22), state) if g.date == "2026-12-01"
    ]
    assert (gate.state, gate.evidence) == ("upcoming", "cluster control plane up; stack pending")


class ScriptedRunner(FakeRunner):
    """FakeRunner whose answers can be overridden per command prefix."""

    def __init__(self, answers: dict[tuple[str, ...], CommandResult]) -> None:
        super().__init__()
        self.answers = answers

    def __call__(self, cmd, cwd=None, timeout=60):
        for prefix, result in self.answers.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                self.calls.append(cmd)
                return result
        return super().__call__(cmd, cwd, timeout)


def test_failed_fetch_stops_before_any_worktree(tmp_path: Path) -> None:
    runner = ScriptedRunner({("git", "fetch"): CommandResult(["git", "fetch"], 128, "no network")})
    code = main(["--date", "2026-12-02", "--out-dir", str(tmp_path)], runner=runner)
    assert code != 0
    assert not any(c[:2] == ["git", "worktree"] for c in runner.calls)


def test_ci_failure_skips_live_e2e_and_exits_nonzero(tmp_path: Path, monkeypatch) -> None:
    import integration.integrate as integ

    monkeypatch.setattr(integ, "_prepare_worktree", lambda r, root, day: (tmp_path / "wt", "b"))
    runner = ScriptedRunner(
        {
            ("make", "-n", "ci"): CommandResult(["make"], 0, ""),
            ("make", "ci"): CommandResult(["make", "ci"], 2, "1 failed"),
        }
    )
    code = main(["--date", "2026-12-02", "--out-dir", str(tmp_path)], runner=runner)
    assert code != 0
    assert not any(c[:2] == ["make", "e2e"] for c in runner.calls)
    report = (tmp_path / "2026-12-02.md").read_text()
    assert "E2E*: not run" in report and "CI failed" in report


def test_run_kills_the_whole_process_group_on_timeout(tmp_path: Path) -> None:
    import sys
    import time

    from integration.integrate import run

    marker = tmp_path / "child-survived"
    child = f"import time; time.sleep(2); open({str(marker)!r}, 'w').write('x')"
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    )
    result = run([sys.executable, "-c", parent], timeout=1)
    assert result.code == 124
    time.sleep(2.5)
    assert not marker.exists()


def test_integration_worktree_shares_the_checkouts_tools_and_secrets(tmp_path: Path) -> None:
    # .tools/ (P1's pinned kind, which `make status` needs) and .secrets/ (P3's scoped
    # kubeconfigs) are per checkout and gitignored; a fresh worktree has neither.
    from integration.integrate import _prepare_worktree

    root = tmp_path / "repo"
    (root / ".tools" / "bin").mkdir(parents=True)
    (root / ".tools" / "bin" / "kind").write_text("")
    (root / ".secrets").mkdir()

    class Runner(FakeRunner):
        def __call__(self, cmd, cwd=None, timeout=60):
            if cmd[:3] == ["git", "worktree", "add"]:
                Path(cmd[5]).mkdir(parents=True)
            return super().__call__(cmd, cwd, timeout)

    worktree, _ = _prepare_worktree(Runner(), root, "2026-12-02")
    assert (worktree / ".tools" / "bin" / "kind").exists()
    assert (worktree / ".tools").resolve() == (root / ".tools").resolve()
    assert (worktree / ".secrets").resolve() == (root / ".secrets").resolve()


def test_gitignore_hides_the_linked_tools_and_secrets(tmp_path: Path) -> None:
    # make integrate links .tools and .secrets into its worktree; a "dir/" pattern does not
    # match a symlink, so without a slash-less pattern they show up as untracked, committable.
    import shutil
    import subprocess

    repo, elsewhere = tmp_path / "repo", tmp_path / "checkout"
    repo.mkdir()
    for name in (".tools", ".secrets"):
        (elsewhere / name).mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    shutil.copy(Path(__file__).resolve().parents[2] / ".gitignore", repo / ".gitignore")
    for name in (".tools", ".secrets"):
        (repo / name).symlink_to(elsewhere / name, target_is_directory=True)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    )
    assert status.stdout.split() == ["??", ".gitignore"]
