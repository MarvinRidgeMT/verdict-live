"""`make results` / `results-check` / `eval-full` / `eval-sie-off` per held-out set: v1 runs
exactly the commands it always ran; v2 touches only results/v2/ and results/heldout-v2.md."""

from pathlib import Path

import pytest

from verdict_demo import config, tasks


def test_v1_plan_is_the_original_constants() -> None:
    for name in (None, "", "v1"):
        p = config.results_plan(name)
        assert p.raw_dir == config.RESULTS_RAW_DIR
        assert p.report_cmd == config.REPORT_CMD
        assert p.compared == config.RESULTS_COMPARED_FILES
        assert p.compare_cmd is None and p.combine_cmd is None
        assert p.budget_cmd == config.EVAL_BUDGET_CMD
        assert p.full_cmd == config.EVAL_FULL_CMD


def test_v2_plan_writes_only_under_results_v2_and_the_comparison() -> None:
    p = config.results_plan("v2")
    assert p.raw_dir == "results/v2/raw"
    assert p.report_cmd[-2:] == ("--results-dir", "results/v2")
    assert all(f.startswith("results/v2/") for f in p.compared[:-1])
    assert p.compared[-1] == config.COMPARISON_FILE == "results/heldout-v2.md"
    assert p.full_cmd[-2:] == ("--results-dir", "results/v2/headline")
    assert p.sie_off_cmd[-2:] == ("--results-dir", "results/v2/sie-off")
    assert ("--systems", "verdict") == p.sie_off_cmd[10:12]
    assert ("--sie", "off") == p.sie_off_cmd[12:14]
    tail = ("results/v2/headline", "results/v2/sie-off", "--out", "results/v2")
    assert p.combine_cmd[-4:] == tail


def test_sie_off_arm_is_verdict_only_with_n_1() -> None:
    cmd = config.results_plan("v1").sie_off_cmd
    assert cmd[cmd.index("--n") + 1] == "1" and cmd[cmd.index("--systems") + 1] == "verdict"
    budget = config.EVAL_BUDGET_SIE_OFF_CMD
    assert budget[budget.index("--n") + 1] == "1" and budget[-2:] == ("--sie", "off")


def test_unknown_set_is_an_error() -> None:
    with pytest.raises(ValueError):
        config.results_plan("v9")


def test_v2_results_runs_report_then_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "results" / "v2" / "raw").mkdir(parents=True)
    (tmp_path / "results" / "v2" / "raw" / "runs.jsonl").write_text("{}\n")
    calls: list[tuple[str, ...]] = []
    monkeypatch.setenv("HELDOUT_SET", "v2")
    monkeypatch.setattr(tasks, "_run", lambda cmd, repo, env: calls.append(tuple(cmd)) or 0)
    assert tasks.results(tmp_path, check=False) == 0
    assert calls == [config.results_plan("v2").report_cmd, config.COMPARE_CMD]


def test_v2_results_without_raw_rows_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HELDOUT_SET", "v2")
    monkeypatch.setattr(tasks, "_run", lambda *a: pytest.fail("must not run"))
    assert tasks.results(tmp_path, check=False) == 1


def test_eval_sie_off_runs_the_ablation_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setenv("HELDOUT_SET", "v2")
    monkeypatch.setattr(tasks, "_run", lambda cmd, repo, env: calls.append(tuple(cmd)) or 0)
    assert tasks.eval_full(tmp_path, assume_yes=True, arm="sie-off") == 0
    assert calls == [config.EVAL_BUDGET_SIE_OFF_CMD, config.results_plan("v2").sie_off_cmd]


def test_eval_combine_refuses_v1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HELDOUT_SET", raising=False)
    monkeypatch.setattr(tasks, "_run", lambda *a: pytest.fail("must not run"))
    assert tasks.eval_combine(tmp_path) == 2
