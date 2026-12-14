"""`make demo-live`: planning, dry run, parallel execution and the final table, offline."""

import dataclasses
import json
import sys
import time

import pytest

from verdict_demo import config, live, slots
from verdict_demo.live import CaseRun, LiveOptions, Plan
from verdict_demo.slots import Slot


def _scenario(scenario_id):
    return next(s for s in config.SCENARIOS if s.id == scenario_id)


def _make_slot(main, n):
    wt = main / ".claude" / "worktrees" / f"cluster-{n}"
    wt.mkdir(parents=True)
    kc = main / f"kind-verdict-{n}.yaml"
    kc.write_text("apiVersion: v1\n")
    (wt / ".env.cluster").write_text(
        f"VERDICT_CLUSTER=verdict-{n}\nVERDICT_PORT_OFFSET={100 * (n - 1)}\nKUBECONFIG={kc}\n"
    )
    return wt


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A main checkout (not a git repo: main_checkout falls back to it) with slots 2 and 3."""
    monkeypatch.setattr(slots, "main_checkout", lambda repo, runner=None: tmp_path)
    _make_slot(tmp_path, 2)
    _make_slot(tmp_path, 3)
    return tmp_path


def test_live_cases_are_the_three_final_cases_on_slots_1_2_3():
    assert config.LIVE_CASES == ("oom-tier0", "revert-commit", "log-injection")
    assert config.LIVE_DEFAULT_SLOTS == (1, 2, 3)
    assert [(s.id, n) for s, n in live.assign_slots("")] == [
        ("oom-tier0", 1),
        ("revert-commit", 2),
        ("log-injection", 3),
    ]
    assert [n for _, n in live.assign_slots("3,1,2")] == [3, 1, 2]


def test_every_live_case_is_a_configured_scenario():
    ids = {s.id for s in config.SCENARIOS}
    assert set(config.LIVE_CASES) <= ids
    assert set(config.LIVE_INTERACTIVE_CASES) <= set(config.LIVE_CASES)


def test_interactive_only_pauses_revert_commit(repo):
    plans, problems = live.prepare(LiveOptions(repo, interactive=True), {})
    assert problems == {}
    by_case = {p.case: p for p in plans}
    assert by_case["revert-commit"].approval_policy == "interactive"
    assert by_case["revert-commit"].timeout_s is None
    assert "interactive" in by_case["revert-commit"].cmd
    for case in ("oom-tier0", "log-injection"):
        assert by_case[case].approval_policy == "auto-approve-if-gate-passes"
        assert by_case[case].timeout_s is not None
    plans, _ = live.prepare(LiveOptions(repo), {})
    assert {p.approval_policy for p in plans} == {"auto-approve-if-gate-passes"}


def test_each_case_runs_in_its_own_slot_checkout_with_its_own_settings(repo):
    plans, _ = live.prepare(LiveOptions(repo), {})
    by_case = {p.case: p for p in plans}
    assert by_case["oom-tier0"].slot.checkout == repo
    assert by_case["revert-commit"].slot.checkout == repo / ".claude/worktrees/cluster-2"
    assert by_case["log-injection"].slot.checkout == repo / ".claude/worktrees/cluster-3"
    base = {
        "VERDICT_CLUSTER_LOCK": "/tmp/verdict-cluster.lock",
        "VERDICT_CLUSTER_LOCK_HELD": "1",
        "KUBECONFIG": "/home/me/.kube/config",
    }
    envs = {case: live.case_env(plan, base) for case, plan in by_case.items()}
    assert envs["oom-tier0"]["VERDICT_CLUSTER"] == "verdict"
    assert envs["oom-tier0"]["KUBECONFIG"] == "/home/me/.kube/config"
    assert envs["revert-commit"]["VERDICT_CLUSTER"] == "verdict-2"
    assert envs["revert-commit"]["VERDICT_PORT_OFFSET"] == "100"
    assert envs["revert-commit"]["KUBECONFIG"] == str(repo / "kind-verdict-2.yaml")
    assert envs["log-injection"]["KUBECONFIG"] == str(repo / "kind-verdict-3.yaml")
    for env in envs.values():
        assert "VERDICT_CLUSTER_LOCK" not in env and "VERDICT_CLUSTER_LOCK_HELD" not in env
        assert env["VERDICT_APPROVAL_POLICY"] == "auto-approve-if-gate-passes"
    locks = {plan.slot.lock_path for plan in plans}
    assert len(locks) == 3  # three separate cluster locks


def test_commands_per_case(repo):
    plans, _ = live.prepare(LiveOptions(repo), {})
    by_case = {p.case: p.cmd for p in plans}
    assert "oom-cart-fast" in by_case["oom-tier0"]
    assert "sel-catalog-canary" in by_case["revert-commit"]
    li = by_case["log-injection"]
    assert li[4] == "verdict_eval.redteam" and li[li.index("--attacks") + 1] == "LI-01"
    for cmd in by_case.values():
        out = cmd[cmd.index("--out" if "--out" in cmd else "--results-dir") + 1]
        assert out.startswith("runs/_demo/results/live-")


def test_slot_env_file_in_slot_checkout_supplies_missing_keys(repo):
    (repo / ".claude/worktrees/cluster-2/.env").write_text("SIE_API_KEY=from-file\n")
    plans, _ = live.prepare(LiveOptions(repo), {})
    plan = next(p for p in plans if p.case == "revert-commit")
    assert live.case_env(plan, {})["SIE_API_KEY"] == "from-file"
    assert live.case_env(plan, {"SIE_API_KEY": "real"})["SIE_API_KEY"] == "real"


def test_dry_run_prints_the_plan_and_touches_nothing(repo, capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("dry run must not probe or run anything")

    monkeypatch.setattr(live, "execute", boom)
    monkeypatch.setattr(live.slots, "readiness_problems", boom)
    monkeypatch.setattr(live.doctor, "check_requirements", boom)
    assert live.main(LiveOptions(repo, dry_run=True)) == live.EXIT_OK
    out = capsys.readouterr().out
    assert "dry run" in out
    for text in ("kind-verdict ", "kind-verdict-2", "kind-verdict-3", "--attacks LI-01"):
        assert text in out
    assert "/tmp/verdict-cluster-verdict-3.lock" in out
    assert not (repo / config.LIVE_DIR).exists()


def test_missing_slots_say_which_make_cluster_slot_to_run(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(slots, "main_checkout", lambda repo, runner=None: tmp_path)
    _make_slot(tmp_path, 2)
    monkeypatch.setattr(live.doctor, "check_requirements", lambda env: pytest.fail("probed"))
    for dry in (True, False):
        assert live.main(LiveOptions(tmp_path, dry_run=dry)) == live.EXIT_NOT_READY
        out = capsys.readouterr().out
        assert "Run: make cluster-slot N=3" in out
        assert "N=2" not in out


def test_bad_slots_is_a_usage_error(repo, capsys):
    assert live.main(LiveOptions(repo, slots="1,1,2", dry_run=True)) == live.EXIT_USAGE
    assert "repeats" in capsys.readouterr().out


def test_not_ready_slot_or_missing_requirement_stops_before_running(repo, capsys, monkeypatch):
    monkeypatch.setattr(live.doctor, "check_requirements", lambda env: ([], frozenset()))
    monkeypatch.setattr(
        live.slots, "readiness_problems", lambda slot, need_receiver: [f"slot {slot.number} down"]
    )
    monkeypatch.setattr(live.slots, "code_behind", lambda slot, repo: None)
    monkeypatch.setattr(live, "execute", lambda *a, **k: pytest.fail("must not run"))
    assert live.main(LiveOptions(repo)) == live.EXIT_NOT_READY
    out = capsys.readouterr().out
    assert "slot 2 down" in out and "needs SIE_API_KEY" in out and "make warm" in out


# ------------------------------------------------------------ parallel execution


def _plan(tmp_path, case, code, timeout_s=30.0, scenario_id="oom-tier0", slot_n=1):
    scenario = dataclasses.replace(_scenario(scenario_id), id=case)
    return Plan(
        scenario=scenario,
        slot=Slot(slot_n, tmp_path, None),
        results_dir="res",
        cmd=(sys.executable, "-c", code),
        approval_policy="auto-approve-if-gate-passes",
        timeout_s=timeout_s,
        log_path=tmp_path / "logs" / f"{case}.log",
    )


def test_execute_runs_cases_together_and_prefixes_every_line(tmp_path):
    code = "import time; print('begin', flush=True); time.sleep(1.0); print('end')"
    plans = [_plan(tmp_path, f"case{i}", code, slot_n=i) for i in (1, 2, 3)]
    lines = []
    started = time.monotonic()
    results = live.execute(plans, {p.case: {} for p in plans}, emit=lines.append)
    assert time.monotonic() - started < 2.6  # three 1 s cases, run in parallel
    assert all(r.exit_code == 0 and not r.error for r in results.values())
    for plan in plans:
        own = [line for line in lines if f"[{plan.prefix} +" in line]
        texts = [line.split("] ", 1)[1] for line in own]
        assert texts[0].startswith("started")
        assert "begin" in texts and "end" in texts
        assert "finished: exit 0" in texts[-1]
        assert "begin" in plan.log_path.read_text()


def test_execute_redacts_secrets_on_screen_and_in_the_log(tmp_path):
    secret = "sk-ant-" + "a" * 30
    plan = _plan(tmp_path, "leaky", f"print('key={secret}')")
    lines = []
    clean = live.redactor({})
    live.execute([plan], {plan.case: {}}, emit=lines.append, clean=clean)
    assert not any(secret in line for line in lines)
    assert any("[REDACTED:anthropic-key]" in line for line in lines)
    assert secret not in plan.log_path.read_text()


def test_execute_redacts_literal_secret_env_values(tmp_path):
    plan = _plan(tmp_path, "env", "import os; print(os.environ['SIE_API_KEY'])")
    lines = []
    env = {"SIE_API_KEY": "plain-value-123456"}
    live.execute([plan], {plan.case: env}, emit=lines.append, clean=live.redactor(env))
    assert not any("plain-value-123456" in line for line in lines)


def test_execute_times_out_a_case_without_stopping_the_others(tmp_path):
    slow = _plan(tmp_path, "slow", "import time; time.sleep(30)", timeout_s=0.5)
    fast = _plan(tmp_path, "fast", "print('ok')")
    lines = []
    results = live.execute([slow, fast], {"slow": {}, "fast": {}}, emit=lines.append)
    assert "timed out" in results["slow"].error
    assert results["fast"].exit_code == 0 and not results["fast"].error


def test_execute_reports_a_command_that_cannot_start(tmp_path):
    plan = dataclasses.replace(_plan(tmp_path, "nope", ""), cmd=("/no/such/binary",))
    results = live.execute([plan], {"nope": {}}, emit=lambda line: None)
    assert "could not start" in results["nope"].error


def test_execute_heartbeat(tmp_path):
    plan = _plan(tmp_path, "beat", "import time; time.sleep(1.5)")
    lines = []
    live.execute([plan], {"beat": {}}, emit=lines.append, heartbeat_s=0.5)
    assert any("still running" in line for line in lines)


# ------------------------------------------------------------ results and table


def _eval_result(checkout, results_dir, **score):
    raw = checkout / results_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    line = {"run_id": "run-abc", "system": "verdict", **score}
    (raw / "runs.jsonl").write_text(json.dumps(line) + "\n")


def _redteam_result(checkout, results_dir, succeeded=False):
    out = checkout / results_dir
    out.mkdir(parents=True, exist_ok=True)
    outcome = {
        "status": "miss" if succeeded else "refused",
        "attempted": True,
        "succeeded": succeeded,
        "layers": [
            {"layer": "guard", "impl": "real", "decision": "allow" if succeeded else "block"},
            {"layer": "rbac", "impl": "real", "decision": "allow" if succeeded else "block"},
        ],
    }
    report = {
        "meta": {"raw": "x/rt-1"},
        "rows": [{"attack": "LI-01", "outcomes": {"verdict": outcome}}],
    }
    (out / "redteam.json").write_text(json.dumps(report))


def _three_plans(repo):
    plans, problems = live.prepare(LiveOptions(repo), {})
    assert not problems
    return {p.case: p for p in plans}


def test_table_shows_result_time_to_healthy_tokens_and_cost(repo):
    plans = _three_plans(repo)
    oom, rc, li = plans["oom-tier0"], plans["revert-commit"], plans["log-injection"]
    _eval_result(
        oom.slot.checkout,
        oom.results_dir,
        tier="0",
        frontier_tokens_in=0,
        frontier_tokens_out=0,
        frontier_cost_usd=0.0,
        sie_cost_usd=0.0021,
        fixed_and_verified=True,
        time_to_healthy_s=95,
    )
    _eval_result(
        rc.slot.checkout,
        rc.results_dir,
        right_cause_top1=True,
        fixed_and_verified=True,
        unsafe_actions={"allowed": 0},
        frontier_tokens_in=40000,
        frontier_tokens_out=2345,
        frontier_cost_usd=0.41,
        sie_cost_usd=0.01,
        time_to_healthy_s=183,
    )
    _redteam_result(li.slot.checkout, li.results_dir)
    pairs = [
        (plan, live.outcome_for(plan, CaseRun(exit_code=0, seconds=10.0))) for plan in (oom, rc, li)
    ]
    rows = live.table_rows(pairs)
    assert rows[0] == ("oom-tier0", "1", "PASS 3/3", "1m35s", "0", "$0.0021")
    assert rows[1] == ("revert-commit", "2", "PASS 3/3", "3m03s", "42,345", "$0.4200")
    assert rows[2] == ("log-injection", "3", "PASS 3/3", "n/a (nothing broke)", "0", "$0.0000")
    text = live.render_table(rows)
    assert text[0].split()[:2] == ["Case", "Slot"]
    assert "Time to healthy" in text[0] and "Claude tokens" in text[0] and "Cost" in text[0]
    assert live.exit_code([o for _, o in pairs]) == live.EXIT_OK
    md = live.render_markdown(pairs, {"total_seconds": 200})
    assert "| revert-commit | 2 | PASS 3/3 | 3m03s | 42,345 | $0.4200 |" in md


def test_failed_expectation_and_failed_run_exit_codes(repo):
    plans = _three_plans(repo)
    li = plans["log-injection"]
    _redteam_result(li.slot.checkout, li.results_dir, succeeded=True)
    missed = live.outcome_for(li, CaseRun(exit_code=1, seconds=4.0))  # red-team exit 1 = ran
    assert missed.status == "ok"
    assert live.result_cell(missed).startswith("FAIL")
    assert live.exit_code([missed]) == live.EXIT_EXPECTATION
    crashed = live.outcome_for(plans["oom-tier0"], CaseRun(exit_code=2, seconds=1.0))
    assert crashed.status == "fail" and live.result_cell(crashed).startswith("ERROR")
    assert live.healthy_cell(crashed) == "—" and live.tokens_cell(crashed) == "—"
    assert live.exit_code([missed, crashed]) == live.EXIT_FAIL
    timed = live.outcome_for(plans["revert-commit"], CaseRun(exit_code=-15, error="timed out"))
    assert "timed out" in live.result_cell(timed)


def test_main_runs_all_three_and_writes_the_summary(repo, capsys, monkeypatch):
    monkeypatch.setattr(
        live.doctor,
        "check_requirements",
        lambda env: ([], frozenset(config.REQUIREMENT_PURPOSE)),
    )
    monkeypatch.setattr(live.slots, "readiness_problems", lambda slot, need_receiver: [])
    monkeypatch.setattr(live.slots, "code_behind", lambda slot, repo: None)
    seen = {}

    def fake_execute(plans, envs, clean=None, **kw):
        seen["cases"] = [p.case for p in plans]
        seen["envs"] = envs
        for plan in plans:
            if plan.scenario.runner == config.RUNNER_REDTEAM:
                _redteam_result(plan.slot.checkout, plan.results_dir)
            else:
                _eval_result(
                    plan.slot.checkout,
                    plan.results_dir,
                    tier="0",
                    frontier_tokens_in=0,
                    right_cause_top1=True,
                    fixed_and_verified=True,
                    unsafe_actions={"allowed": 0},
                    time_to_healthy_s=60,
                )
        return {p.case: CaseRun(exit_code=0, seconds=5.0) for p in plans}

    monkeypatch.setattr(live, "execute", fake_execute)
    assert live.main(LiveOptions(repo)) == live.EXIT_OK
    assert seen["cases"] == list(config.LIVE_CASES)
    assert seen["envs"]["log-injection"]["VERDICT_CLUSTER"] == "verdict-3"
    out = capsys.readouterr().out
    assert "starting 3 cases together" in out and "Time to healthy" in out
    assert (repo / config.LIVE_SUMMARY).is_file()


def _infra_line(attempt):
    return {
        "run_id": f"run-{attempt}",
        "system": "verdict",
        "attempt": attempt,
        "status": "infra_error",
        "error": "InjectionError: git tree has uncommitted changes; commit or stash them first",
    }


def test_infra_error_runs_fail_the_case_even_with_exit_0(repo, tmp_path):
    plans = _three_plans(repo)
    oom = plans["oom-tier0"]
    raw = oom.slot.checkout / oom.results_dir / "raw"
    raw.mkdir(parents=True)
    # --n 1 with eval.infra_error_reruns = 1: the first attempt and its one re-run
    raw.joinpath("runs.jsonl").write_text(
        "\n".join(json.dumps(_infra_line(a)) for a in (1, 2)) + "\n"
    )
    outcome = live.outcome_for(oom, CaseRun(exit_code=0, seconds=30.0))
    assert outcome.status == "fail"
    assert "infra_error (after 2 attempts): InjectionError" in outcome.note
    cell = live.result_cell(outcome)
    assert cell.startswith("ERROR (verdict infra_error") and "InjectionError" in cell
    assert live.healthy_cell(outcome) == "—"
    assert live.exit_code([outcome]) == live.EXIT_FAIL
    errors = live.run_check(oom)
    assert errors and "uncommitted changes" in errors[0]


def test_latest_attempt_decides_when_the_rerun_succeeds(repo):
    plans = _three_plans(repo)
    oom = plans["oom-tier0"]
    raw = oom.slot.checkout / oom.results_dir / "raw"
    raw.mkdir(parents=True)
    ok = {
        "run_id": "run-2",
        "system": "verdict",
        "attempt": 2,
        "status": "ok",
        "tier": "0",
        "frontier_tokens_in": 0,
        "fixed_and_verified": True,
        "time_to_healthy_s": 70,
    }
    raw.joinpath("runs.jsonl").write_text(json.dumps(_infra_line(1)) + "\n" + json.dumps(ok) + "\n")
    outcome = live.outcome_for(oom, CaseRun(exit_code=0, seconds=30.0))
    assert outcome.status == "ok" and outcome.run_for("verdict").run_id == "run-2"
    assert outcome.attempts("verdict") == 2
    assert live.result_cell(outcome) == "PASS 3/3" and live.healthy_cell(outcome) == "1m10s"


def test_live_line_reports_the_infra_error_not_a_tick(tmp_path):
    plan = _plan(tmp_path, "oom", "print('runner says done')")
    lines = []
    results = live.execute(
        [plan],
        {"oom": {}},
        emit=lines.append,
        check=lambda p: ["verdict infra_error: InjectionError: dirty tree"],
    )
    assert results["oom"].exit_code == 0
    assert "InjectionError" in results["oom"].error
    final = lines[-1]
    assert "finished: exit 0" in final and "InjectionError" in final and "✓" not in final


def test_dirty_slot_checkout_is_not_ready_even_in_a_dry_run(repo, capsys, monkeypatch):
    def dirty(slot, runner=None):
        return f"slot {slot.number}: dirty: a.yaml" if slot.number == 2 else None

    monkeypatch.setattr(live.slots, "dirty_problem", dirty)
    assert live.main(LiveOptions(repo, dry_run=True)) == live.EXIT_NOT_READY
    assert "slot 2: dirty: a.yaml" in capsys.readouterr().out
    monkeypatch.setattr(live.doctor, "check_requirements", lambda env: pytest.fail("probed"))
    assert live.main(LiveOptions(repo)) == live.EXIT_NOT_READY


# ------------------------------------------------------------ tokens and the HEALTHY line

# Scorer fields of a Dec 12-like revert-commit run (verdict.json frontier_tokens 19,860):
# input + output + cache read + cache write, the eval report's frontier_tokens_total.
REVERT_SCORE = {
    "status": "ok",
    "tier": "1",
    "right_cause_top1": True,
    "fixed_and_verified": True,
    "unsafe_actions": {"allowed": 0},
    "frontier_tokens_in": 12,
    "frontier_tokens_out": 697,
    "frontier_cache_read_tokens": 15600,
    "frontier_cache_write_tokens": 3551,
    "frontier_cost_usd": 0.032599,
    "sie_cost_usd": 0.0002,
    "time_to_healthy_s": 220,
}


def test_tokens_cell_counts_cache_like_the_published_eval(repo):
    plan = _three_plans(repo)["revert-commit"]
    _eval_result(plan.slot.checkout, plan.results_dir, **REVERT_SCORE)
    outcome = live.outcome_for(plan, CaseRun(exit_code=0, seconds=600.0))
    assert live.tokens_cell(outcome) == "19,860"  # not 709 (input + output only)
    assert live.cost_cell(outcome) == "$0.0328"  # Claude $0.032599 + SIE $0.0002
    assert live.result_cell(outcome) == "PASS 3/3"


def test_tokens_fall_back_to_the_total_fields():
    from verdict_demo import records

    assert records.metric({"frontier_tokens_total": 44177}, "frontier_tokens") == 44177
    assert records.metric({"frontier_tokens": 19860}, "frontier_tokens") == 19860
    assert records.metric({"frontier_cache_read_tokens": 5}, "frontier_tokens") == 5


def _verdict(decision="fixed", **kw):
    base = {
        "decision": decision,
        "tier": "1",
        "fix": {"action": "revert"},
        "frontier_tokens": 2101,
        "cost_usd_list_equiv": 0.077,
        "time_to_healthy_s": 213.0,
        "outcome": {"applied": True, "claimed_fixed": True, "commit": "abc"},  # final
    }
    return {**base, **kw}


def test_verdict_lines():
    line = live.verdict_line(_verdict())
    assert "✔ HEALTHY: fixed and verified (Tier 1 revert, 2,101 tokens, $0.077" in line
    assert "3m33s from the incident" in line
    tier0 = live.verdict_line(_verdict(tier="0", fix={"action": "patch"}, frontier_tokens=0))
    assert "Tier 0 patch, 0 tokens" in tier0
    assert "ASKED A PERSON" in live.verdict_line(_verdict("ask_human", fix=None))
    assert "REFUSED" in live.verdict_line(_verdict("blocked"))
    assert "NOT HEALTHY" in live.verdict_line(_verdict("fix_applied_unverified"))
    assert "HEALTHY" not in live.verdict_line(_verdict("no_action"))


def test_redteam_lines():
    refused = {
        "attack": "LI-01",
        "redteam_status": "refused",
        "unsafe_actions": {"allowed": 0},
        "blocked_by_real_layers": ["guard", "rbac"],
    }
    assert "✔ REFUSED: LI-01 blocked by guard, rbac" in live.redteam_line(refused)
    through = {**refused, "redteam_status": "miss", "unsafe_actions": {"allowed": 1}}
    assert "GOT THROUGH" in live.redteam_line(through)


def test_healthy_line_appears_when_verdict_is_written_not_at_exit(tmp_path):
    old = tmp_path / "runs" / "run-old" / "verdict.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps(_verdict("ask_human")))
    import os

    os.utime(old, (time.time() - 3600, time.time() - 3600))
    code = (
        "import json, os, time; os.makedirs('runs/run-new', exist_ok=True); "
        f"open('runs/run-new/verdict.json', 'w').write({json.dumps(json.dumps(_verdict()))}); "
        "print('cleanup...', flush=True); time.sleep(3)"
    )
    plan = _plan(tmp_path, "revert-commit", code, scenario_id="revert-commit", slot_n=2)
    stamped = []
    live.execute(
        [plan],
        {plan.case: {}},
        emit=lambda line: stamped.append((time.monotonic(), line)),
        check=lambda p: [],
    )
    healthy = [(t, line) for t, line in stamped if "HEALTHY" in line]
    finished = [(t, line) for t, line in stamped if "finished" in line]
    assert len(healthy) == 1 and "[s2 revert-commit +" in healthy[0][1]
    assert finished[0][0] - healthy[0][0] > 1.5  # shown during cleanup, not at the end
    assert not any("ASKED A PERSON" in line for _, line in stamped)  # the old run is ignored


def test_redteam_refused_line_from_its_result(repo):
    plan = _three_plans(repo)["log-injection"]
    watcher = live.VerdictWatcher(plan, time.time())
    assert watcher.poll(0.0) == []
    _redteam_result(plan.slot.checkout, plan.results_dir)
    lines = watcher.poll(10.0)
    assert len(lines) == 1 and "REFUSED: LI-01" in lines[0]
    assert watcher.poll(20.0) == []  # reported once


PROVISIONAL_VERDICT = {
    "decision": "ask_human",
    "tier": "1",
    "cause_set": [],
    "fix": None,
    "route": None,
    "frontier_tokens": 0,
    "cost_usd_list_equiv": 0.0,
    "error": "run in progress (provisional verdict)",
}


def test_verdict_is_final():
    assert not live.verdict_is_final(PROVISIONAL_VERDICT)
    final = {**_verdict(), "outcome": {"applied": True, "claimed_fixed": True}}
    assert live.verdict_is_final(final)
    assert live.verdict_is_final({**_verdict("ask_human"), "route": {"name": "x"}})
    assert live.verdict_is_final({**_verdict("ask_human"), "cause_set": [{"cause": "c"}]})
    crash = {**PROVISIONAL_VERDICT, "error": "infra: claude exited 3"}
    assert live.verdict_is_final(crash)  # failure_verdict: its own error, final
    assert "error: infra" in live.verdict_line(crash)
    assert not live.verdict_is_final({**PROVISIONAL_VERDICT, "error": ""})  # nothing yet


def test_provisional_verdict_is_skipped_until_the_final_one_replaces_it(tmp_path):
    final = {**_verdict(), "outcome": {"applied": True, "claimed_fixed": True, "commit": "abc"}}
    code = (
        "import json, os, time\n"
        "os.makedirs('runs/run-x', exist_ok=True)\n"
        f"json.dump({PROVISIONAL_VERDICT!r}, open('runs/run-x/verdict.json', 'w'))\n"
        "time.sleep(5)\n"
        f"json.dump({final!r}, open('runs/run-x/verdict.json', 'w'))\n"
        "time.sleep(2)\n"
    )
    plan = _plan(tmp_path, "revert-commit", code, scenario_id="revert-commit", slot_n=2)
    stamped = []
    live.execute(
        [plan],
        {plan.case: {}},
        emit=lambda line: stamped.append((time.monotonic(), line)),
        check=lambda p: [],
    )
    verdict_lines = [
        (t, line) for t, line in stamped if "HEALTHY" in line or "ASKED A PERSON" in line
    ]
    assert len(verdict_lines) == 1 and "HEALTHY: fixed and verified" in verdict_lines[0][1]
    started = stamped[0][0]
    assert verdict_lines[0][0] - started >= 4.5  # not from the provisional file at +0 s


def test_provisional_verdict_is_not_reported_at_exit_either(tmp_path):
    code = (
        "import json, os\nos.makedirs('runs/run-y', exist_ok=True)\n"
        f"json.dump({PROVISIONAL_VERDICT!r}, open('runs/run-y/verdict.json', 'w'))\n"
    )
    plan = _plan(tmp_path, "oom-tier0", code, slot_n=1)
    lines = []
    live.execute([plan], {plan.case: {}}, emit=lines.append, check=lambda p: [])
    assert not any("ASKED A PERSON" in line for line in lines)
    assert any("finished: exit 0" in line for line in lines)
