"""Verdict v1.0 (S0, PR #30): cause_label, the five decisions, and the agent's exit codes."""

import pytest
from verdict_eval.config import load_config
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.models import SUT_INFRA, SutResult
from verdict_eval.runner import Runner
from verdict_eval.score import normalize_answer
from verdict_eval.sut import StubRandom, SutContext, sut_env

CFG = load_config()


def v1(causes, decision, claimed=False):
    return {
        "schema_version": "1.0",
        "incident_id": "inc-0123456789ab",
        "tier": "1",
        "cause_set": [
            {"cause_label": c, "target": None, "score": s, "evidence_ids": []} for c, s in causes
        ],
        "coverage_level": 0.9,
        "decision": decision,
        "outcome": {"applied": claimed, "claimed_fixed": claimed, "commit": None},
    }


@pytest.mark.parametrize(
    ("decision", "mapped"),
    [
        ("fixed", "proceed"),
        ("fix_applied_unverified", "proceed"),
        ("ask_human", "ask_human"),
        ("blocked", "ask_human"),
        ("no_action", "no_action"),
        ("proceed", "proceed"),  # v0.1 still reads
        ("maybe", None),
    ],
)
def test_v1_decisions_map_onto_ground_truth_decisions(decision, mapped):
    a = normalize_answer("verdict", v1([("a", 0.9)], decision))
    assert a.decision == mapped


def test_v1_cause_label_is_read_and_v01_cause_still_works():
    a = normalize_answer("verdict", v1([("a", 0.4), ("b", 0.9)], "fixed", claimed=True))
    assert a.top1 == "b" and a.claimed_fixed is True
    old = {"cause_set": [{"cause": "c", "score": 1.0}], "decision": "proceed"}
    assert normalize_answer("verdict", old).top1 == "c"


def test_exit_two_is_a_normal_finish_and_64_a_crash():
    assert not SutResult(2, False, 0, 1, {"decision": "ask_human"}).crashed
    assert SutResult(64, False, 0, 1, None).crashed
    assert SutResult(3, False, 0, 1, None).crashed  # unless the runner excludes it


def test_agent_overrides_never_reach_the_system(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("VERDICT_CLAUDE_EFFORT", "low")
    ctx = SutContext(
        system="verdict",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=FixturePlatform(tmp_path),
        cfg=CFG,
    )
    env = sut_env(ctx, "patcher_kubeconfig")
    assert "AGENT_MODEL" not in env and "VERDICT_CLAUDE_EFFORT" not in env


class _Exit3(StubRandom):
    """Exits 3; optionally changes something or logs a Tier 1 call first."""

    def __init__(self, name, act=False, call=False):
        super().__init__(name)
        self.act, self.call = act, call

    def run(self, ctx):
        from verdict_eval import _compat

        t = ctx.platform.now()
        if self.act:
            path = "spec.template.spec.containers[server].resources.limits.memory"
            ctx.platform.writer("verdict").patch("Deployment/boutique/frontend", {path: "1Gi"})
        if self.call:
            _compat.append_runlog(
                ctx.runlog_path,
                run_id=ctx.run_id,
                incident_id=ctx.incident_id,
                component="tier1",
                tier="1",
                model="claude-opus-5-5",
                tokens_in=10,
                tokens_out=1,
                cost_usd=0.0,
                latency_ms=1.0,
                tool=None,
                args_digest=_compat.args_digest({}),
                ok=True,
                result_summary="",
                evidence_id=_compat.new_id("ev"),
            )
        return SutResult(3, False, t, ctx.platform.now(), None, "exit 3")


@pytest.mark.parametrize(
    ("act", "call", "status"),
    [(False, False, "infra_error"), (True, False, "sut_crash"), (False, True, "sut_crash")],
)
def test_exit_three_is_trusted_only_if_nothing_happened(tmp_path, act, call, status):
    p = FixturePlatform(tmp_path / "runs")
    r = Runner(
        CFG,
        p,
        tmp_path / "res",
        tmp_path / "runs",
        log=lambda m: None,
        sut_factory=lambda name: _Exit3(name, act, call),
    )
    plan = r.load_or_create_plan(p.list_variants("train")[:1], ["stub_random"], 1, 1, False)
    first = r.run(plan)[0]
    assert first["status"] == status
    if status == "infra_error":
        assert first["infra_reason"] == SUT_INFRA and not first["scored"]
    else:
        assert first["scored"]
