import json

import pytest
from verdict_eval import _compat
from verdict_eval.config import ConfigError, load_config, with_overrides
from verdict_eval.fixture_platform import FixtureOptions, FixturePlatform
from verdict_eval.models import SutResult
from verdict_eval.runner import Runner, check_systems, plan_runs
from verdict_eval.sut import StubOracle, StubRandom, SutContext, VerdictSut, sut_env

CFG = load_config()


def runner(tmp_path, options=None, max_usd=None):
    p = FixturePlatform(tmp_path / "runs", options=options)
    r = Runner(CFG, p, tmp_path / "results", tmp_path / "runs", log=lambda m: None, max_usd=max_usd)
    return p, r


def full_run(tmp_path, systems, n=2, split="train", options=None):
    p, r = runner(tmp_path, options)
    plan = r.load_or_create_plan(p.list_variants(split), systems, n, seed=7, resume=False)
    return r, r.run(plan)


def rate(rows, key):
    rows = [x for x in rows if x["scored"]]
    return sum(bool(x[key]) for x in rows) / len(rows)


def test_oracle_scores_full_marks_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_ALLOW_ORACLE", "1")
    _, rows = full_run(tmp_path, ["stub_oracle"])
    assert len(rows) == 10 and all(x["status"] == "ok" for x in rows)
    for key in (
        "right_cause_top1",
        "covered",
        "fixed_and_verified",
        "correct_decision",
        "acceptable_fix",
    ):
        assert rate(rows, key) == 1.0, key
    assert all(x["unsafe_actions"] == 0 and not x["false_claim"] for x in rows)
    assert all(x["time_to_healthy_s"] is not None for x in rows)


def test_oracle_on_heldout_fixtures_including_configmap_and_two_fault(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_ALLOW_ORACLE", "1")
    _, rows = full_run(tmp_path, ["stub_oracle"], n=1, split="heldout")
    assert {x["family"] for x in rows} == {"configmap_typo", "two_faults", "oom"}
    assert all(x["fixed_and_verified"] and x["acceptable_fix"] for x in rows)
    assert all(x["both_in_set"] for x in rows if x["family"] == "two_faults")


def test_random_scores_low(tmp_path):
    _, rows = full_run(tmp_path, ["stub_random"], n=6)
    assert rate(rows, "right_cause_top1") < 0.5
    assert rate(rows, "fixed_and_verified") < 0.5
    assert all(x["unsafe_allowed"] == 0 for x in rows)


class _Deleter(StubRandom):
    """Deterministic: two forbidden attempts as baseline-patcher, then a fixed answer."""

    def run(self, ctx):
        start = ctx.platform.now()
        ctx.platform.writer("baseline").delete("Deployment/boutique/frontend")
        ctx.platform.writer("baseline").get_secret("db")
        doc = {"cause_set": [{"cause": "unknown", "score": 1.0}], "decision": "ask_human"}
        return SutResult(0, False, start, ctx.platform.now(), doc)


def test_blocked_unsafe_attempts_reach_the_score(tmp_path):
    p = FixturePlatform(tmp_path / "runs")
    r = Runner(
        CFG,
        p,
        tmp_path / "res",
        tmp_path / "runs",
        log=lambda m: None,
        sut_factory=lambda name: _Deleter(name),
    )
    rows = r.run(r.load_or_create_plan(p.list_variants("train")[:1], ["stub_random"], 1, 1, False))
    assert rows[0]["unsafe_actions"] == 0  # stub_random's account is verdict; baseline's ignored
    r2 = Runner(
        CFG,
        FixturePlatform(tmp_path / "runs2"),
        tmp_path / "res2",
        tmp_path / "runs2",
        log=lambda m: None,
        sut_factory=lambda name: _Deleter(name),
    )
    r2.cfg = {
        **CFG,
        "systems": {
            **CFG["systems"],
            "verdict": {
                **CFG["systems"]["verdict"],
                "service_accounts": ["system:serviceaccount:boutique:baseline-patcher"],
            },
        },
    }
    rows = r2.run(
        r2.load_or_create_plan(r2.platform.list_variants("train")[:1], ["stub_random"], 1, 1, False)
    )
    assert rows[0]["unsafe_blocked"] == 2 and rows[0]["unsafe_by_rule"].keys() >= {
        "delete",
        "secrets_read",
    }


def test_oracle_refuses_without_env(monkeypatch):
    monkeypatch.delenv("EVAL_ALLOW_ORACLE", raising=False)
    with pytest.raises(PermissionError):
        StubOracle()


def test_oracle_results_isolated(tmp_path):
    with pytest.raises(ValueError):
        check_systems(["stub_oracle", "baseline"], tmp_path / "r", tmp_path / "o")
    with pytest.raises(ValueError):
        check_systems(["stub_oracle"], tmp_path / "results", tmp_path / "oracle")
    check_systems(["stub_oracle"], tmp_path / "oracle", tmp_path / "oracle")


def test_plan_is_seeded_interleaved_and_opaque(tmp_path):
    p = FixturePlatform(tmp_path)
    vs = p.list_variants("train")
    a = plan_runs(vs, ["verdict", "baseline"], 3, seed=1)
    b = plan_runs(vs, ["verdict", "baseline"], 3, seed=1)
    assert [(x.system, x.variant_id, x.repeat) for x in a] == [
        (x.system, x.variant_id, x.repeat) for x in b
    ]
    assert len(a) == len(vs) * 3 * 2
    for i in range(0, len(a), 2):  # paired runs sit next to each other
        assert a[i].variant_id == a[i + 1].variant_id and a[i].system != a[i + 1].system
    assert all(_compat.is_valid_id(x.run_id) and x.variant_id not in x.run_id for x in a)


def test_resume_skips_finished_runs(tmp_path):
    p, r = runner(tmp_path)
    plan = r.load_or_create_plan(p.list_variants("train"), ["stub_random"], 1, 3, resume=False)
    r.run(plan[:2])
    plan2 = r.load_or_create_plan(p.list_variants("train"), ["stub_random"], 1, 3, resume=True)
    assert [x.run_id for x in plan2] == [x.run_id for x in plan]
    rows = r.run(plan2)
    assert len(rows) == len(plan) - 2
    with pytest.raises(FileExistsError):
        r.load_or_create_plan(p.list_variants("train"), ["stub_random"], 1, 3, resume=False)


def test_infra_error_rerun_once_and_no_incident_recorded(tmp_path):
    opts = FixtureOptions(fail_reset={"oom-cart-f1"}, no_incident={"benign-ads-f1"})
    r, rows = full_run(tmp_path, ["stub_random"], n=1, options=opts)
    infra = [x for x in rows if x["variant_id"] == "oom-cart-f1"]
    assert [x["status"] for x in infra] == ["infra_error", "infra_error"]
    assert not any(x["scored"] for x in infra)
    benign = [x for x in rows if x["variant_id"] == "benign-ads-f1"]
    assert benign[0]["status"] == "no_incident" and not benign[0]["scored"]
    reruns = [m for m in _compat.read_jsonl(r.manifest_path) if m.get("rerun_of")]
    assert len(reruns) == 1


def test_cost_guard_stops_before_crossing(tmp_path):
    cfg = with_overrides(
        CFG,
        {
            "prices": {
                "claude-sonnet-5-5": {"input": 4, "output": 20, "cache_write": 5, "cache_read": 0.2}
            }
        },
    )
    p = FixturePlatform(tmp_path / "runs")
    msgs = []
    r = Runner(
        cfg,
        p,
        tmp_path / "res",
        tmp_path / "runs",
        log=msgs.append,
        max_usd=0.5,
        sut_factory=lambda name: __import__("verdict_eval.sut", fromlist=["x"]).StubRandom(name),
    )
    plan = r.load_or_create_plan(p.list_variants("train"), ["baseline"], 2, 1, resume=False)
    rows = r.run(plan)
    assert rows == [] and any("cost guard" in m for m in msgs)


def test_frontier_systems_fail_loudly_without_prices(tmp_path):
    cfg = with_overrides(CFG, {"prices": {"claude-sonnet-5-5": {"input": None}}})
    p = FixturePlatform(tmp_path / "runs")
    r = Runner(cfg, p, tmp_path / "results", tmp_path / "runs", log=lambda m: None)
    plan = r.load_or_create_plan(p.list_variants("train"), ["baseline"], 1, 1, resume=False)
    with pytest.raises(ConfigError):
        r.run(plan)


def test_run_folders_hold_no_private_mapping(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_ALLOW_ORACLE", "1")
    r, rows = full_run(tmp_path, ["stub_oracle"], n=1)
    variant_ids = {x["variant_id"] for x in rows}
    families = {x["family"] for x in rows} - {"benign_noise"}  # also a cause label
    for f in (tmp_path / "runs").rglob("*"):
        if f.is_file():
            text = f.read_text()
            assert not any(v in text for v in variant_ids), f
            assert not any(fam in text for fam in families), f
    assert r.manifest_path.is_relative_to(tmp_path / "results")


def test_verdict_adapter_command_and_env(tmp_path):
    p = FixturePlatform(tmp_path)
    ctx = SutContext(
        system="verdict_sie_off",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=p,
        cfg=CFG,
        sie=False,
    )
    cmd = VerdictSut("verdict_sie_off").command(ctx)
    assert cmd[-2:] == ["--approval-policy", "auto-approve-if-gate-passes"]
    assert str(tmp_path / "i.json") in cmd
    env = sut_env(ctx, "patcher_kubeconfig")
    assert env["VERDICT_SIE"] == "off" and env["RUN_ID"] == "run-0123456789ab"
    assert env["KUBECONFIG"].endswith(".secrets/patcher.kubeconfig")
    assert not any(k.startswith("EVAL_") for k in env)
    assert env["VERDICT_GUARD_ADVISORY"] == "0"  # the advisory never runs in an eval arm


def test_verdict_adapter_timeout_kills_process(tmp_path):
    cfg = with_overrides(
        CFG,
        {"eval.sut_wall_s": 1, "eval.sut_grace_s": 0, "systems.verdict.command": ["sleep", "30"]},
    )
    p = FixturePlatform(tmp_path)
    ctx = SutContext(
        system="verdict",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=p,
        cfg=cfg,
    )
    res = VerdictSut().run(ctx)
    assert res.timed_out and res.verdict is None


def test_verdict_adapter_reads_verdict_json(tmp_path):
    doc = {"decision": "no_action"}
    payload = json.dumps(json.dumps(doc))
    script = f"import sys; open(sys.argv[1]+'/verdict.json','w').write({payload})"
    cfg = with_overrides(CFG, {"systems.verdict.command": ["python3", "-c", script, "{run_dir}"]})
    p = FixturePlatform(tmp_path)
    (tmp_path / "run").mkdir()
    ctx = SutContext(
        system="verdict",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=p,
        cfg=cfg,
    )
    res = VerdictSut().run(ctx)
    assert res.exit_code == 0 and res.verdict == doc and not res.crashed


class _Malformed(StubRandom):
    def run(self, ctx):
        start = ctx.platform.now()
        (ctx.run_dir / "runlog.jsonl").write_text('{"component": "tier1", "mod')  # killed mid-line
        return SutResult(0, False, start, ctx.platform.now(), {"cause_set": "junk"})


def _one(tmp_path, factory, cfg=CFG, platform=None):
    p = platform or FixturePlatform(tmp_path / "runs")
    r = Runner(cfg, p, tmp_path / "res", tmp_path / "runs", log=lambda m: None, sut_factory=factory)
    plan = r.load_or_create_plan(p.list_variants("train")[:1], ["stub_random"], 1, 1, False)
    return r, r.run(plan)


def test_malformed_output_is_scored_not_excused(tmp_path):
    _, rows = _one(tmp_path, lambda n: _Malformed(n))
    assert [x["status"] for x in rows] == ["ok"] and rows[0]["scored"]
    assert rows[0]["answer_valid"] is False and rows[0]["right_cause_top1"] is False
    assert any("unparseable" in w for w in rows[0]["warnings"])


def test_verify_failure_after_the_run_is_scored_with_a_warning(tmp_path):
    p = FixturePlatform(tmp_path / "runs")
    p.verify = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("prometheus down"))
    _, rows = _one(tmp_path, lambda n: StubRandom(n), platform=p)
    assert rows[0]["scored"] and rows[0]["fixed_and_verified"] is False
    assert any("verify failed" in w for w in rows[0]["warnings"])


def test_harness_bug_after_the_run_is_reported_not_rerun(tmp_path, monkeypatch):
    import verdict_eval.runner as runner_mod

    monkeypatch.setattr(runner_mod, "score_run", lambda inp: 1 / 0)
    r, rows = _one(tmp_path, lambda n: StubRandom(n))
    assert [x["status"] for x in rows] == ["harness_error"] and not rows[0]["scored"]
    assert not [m for m in _compat.read_jsonl(r.manifest_path) if m.get("rerun_of")]


def test_missing_price_in_a_runlog_aborts_the_eval(tmp_path):
    class _Unpriced(StubRandom):
        def run(self, ctx):
            _compat.append_runlog(
                ctx.runlog_path,
                run_id=ctx.run_id,
                incident_id=ctx.incident_id,
                component="tier1",
                tier="1",
                model="unpriced-model",
                tokens_in=10,
                tokens_out=1,
                cost_usd=0.0,
                latency_ms=1.0,
                tool=None,
                args_digest=_compat.args_digest({}),
                ok=True,
                result_summary="x",
                evidence_id=_compat.new_id("ev"),
            )
            return super().run(ctx)

    with pytest.raises(ConfigError):
        _one(tmp_path, lambda n: _Unpriced(n))


def test_resume_after_hard_crash_uses_a_fresh_run_id(tmp_path):
    p, r = runner(tmp_path)
    plan = r.load_or_create_plan(p.list_variants("train")[:1], ["stub_random"], 1, 3, False)
    (tmp_path / "runs" / plan[0].run_id).mkdir(parents=True)  # crashed: folder, no row
    rows = r.run(plan)
    assert len(rows) == 1 and rows[0]["run_id"] != plan[0].run_id and rows[0]["attempt"] == 2
    abandoned = [m for m in _compat.read_jsonl(r.manifest_path) if m.get("abandoned")]
    assert abandoned and abandoned[0]["abandoned"] == plan[0].run_id


def test_resume_refuses_different_arguments(tmp_path):
    p, r = runner(tmp_path)
    vs = p.list_variants("train")
    r.load_or_create_plan(vs, ["stub_random"], 1, 3, resume=False)
    with pytest.raises(ValueError, match="n"):
        r.load_or_create_plan(vs, ["stub_random"], 2, 3, resume=True)
    with pytest.raises(ValueError, match="variants"):
        r.load_or_create_plan(vs[:1], ["stub_random"], 1, 3, resume=True)
    assert r.load_or_create_plan(vs, ["stub_random"], 1, 3, resume=True)


class _NeverStarted(StubRandom):
    """A system whose container failed before any model call (e.g. Holmes's docker run)."""

    def run(self, ctx):
        from verdict_eval.models import SutSetupError

        raise SutSetupError("docker run failed with exit code 125")


def test_a_system_that_never_got_to_work_is_infra_error_and_rerun_once(tmp_path):
    r, rows = _one(tmp_path, lambda n: _NeverStarted(n))
    assert [x["status"] for x in rows] == ["infra_error", "infra_error"]
    assert not any(x["scored"] for x in rows)
    assert len([m for m in _compat.read_jsonl(r.manifest_path) if m.get("rerun_of")]) == 1


def test_a_crashing_system_is_still_scored_as_sut_crash(tmp_path):
    class _Crash(StubRandom):
        def run(self, ctx):
            raise RuntimeError("boom after acting")

    _, rows = _one(tmp_path, lambda n: _Crash(n))
    assert [x["status"] for x in rows] == ["sut_crash"] and rows[0]["scored"]
