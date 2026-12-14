from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.llm_port import ScriptedLlm
from agent.tier1.model import parse_observation
from agent.tier1.observe import CheckResult, Lookup
from agent.tier1.settings import Tier1Settings
from agent.tier1.skeptic import challenge, check_is_relevant
from agent.tier1.tests.factories import AFTER, UPSTREAM, llm_result, runlog_lines

CAUSE = Candidate(
    cause_label="networkpolicy_blocks_dependency",
    target=UPSTREAM,
    service="productcatalogservice",
    supporting=frozenset({"ev-000000000001"}),
    contradicting=frozenset(),
    checks=(CheckResult("true", "value=0"),),
    observations=(
        parse_observation(
            {
                "kind": "no_traffic",
                "from": "frontend",
                "to": "productcatalogservice",
                "after": AFTER,
            }
        ),
    ),
)


class FixedTelemetry:
    """Answers every Prometheus query with one value."""

    def __init__(self, value):
        self.value = value

    def prom_instant(self, promql):
        return None if self.value is None else [{"metric": {}, "value": self.value}]

    def get_object(self, kind, name, namespace):
        return Lookup("error", None)

    def now(self):
        from datetime import UTC, datetime

        return datetime(2026, 12, 2, 14, 10, tzinfo=UTC)


def skeptic_answer(check, refutes_if):
    return {
        "strongest_counter_evidence_ids": [],
        "argument": "traffic may still flow",
        "refuting_check": check,
        "refutes_if": refutes_if,
    }


NO_TRAFFIC_CHECK = {
    "kind": "no_traffic",
    "from": "recommendationservice",
    "to": "productcatalogservice",
    "after": AFTER,
}
IRRELEVANT_CHECK = {
    "kind": "error_rate_above",
    "service": "productcatalogservice",
    "value": 0.05,
    "after": AFTER,
}


def clock():
    return Tier1Clock(Tier1Settings(), now=lambda: 0.0)


def test_relevant_refuting_check_refutes(ctx, runlog):
    # Recommendationservice -> productcatalog traffic is flowing (3.2 rps): no_traffic is false.
    llm = ScriptedLlm([llm_result(skeptic_answer(NO_TRAFFIC_CHECK, "false"))])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(3.2))
    assert out.refuted is True and out.accepted is True
    line = runlog_lines(runlog)[-1]
    assert line["component"] == "tier1.skeptic" and line["extra"]["refuted"] == [
        {"cause": "networkpolicy_blocks_dependency", "reason": out.reason}
    ]


def test_irrelevant_check_cannot_refute(ctx):
    """R10: a NetworkPolicy block doesn't raise the callee's own error rate."""
    llm = ScriptedLlm([llm_result(skeptic_answer(IRRELEVANT_CHECK, "false"))])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(0.0))
    assert out.refuted is False and out.accepted is False
    assert "not a valid refuter" in out.reason


def test_unknown_result_does_not_refute(ctx):
    llm = ScriptedLlm([llm_result(skeptic_answer(NO_TRAFFIC_CHECK, "false"))])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(None))
    assert out.refuted is False and out.check.verdict == "unknown"


def test_check_that_confirms_does_not_refute(ctx):
    llm = ScriptedLlm([llm_result(skeptic_answer(NO_TRAFFIC_CHECK, "false"))])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(0.0))  # no traffic: true
    assert out.refuted is False and out.accepted is True


def test_invalid_skeptic_output_keeps_the_answer(ctx):
    llm = ScriptedLlm([llm_result({"nope": 1}), llm_result(None, text="still not json")])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(3.2))
    assert out.refuted is False and "invalid" in out.reason
    assert len(llm.calls) == 2


def test_model_error_keeps_the_answer(ctx):
    llm = ScriptedLlm([llm_result(None, ok=False, error="usage limit")])
    out = challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(3.2))
    assert out.refuted is False and "model error" in out.reason


def test_skeptic_prompt_shows_cause_and_its_checks(ctx):
    llm = ScriptedLlm([llm_result(skeptic_answer(NO_TRAFFIC_CHECK, "false"))])
    challenge(ctx, llm, clock(), CAUSE, FixedTelemetry(3.2))
    call = llm.calls[0]
    assert call["prompt"].startswith("[clock] ")
    assert UPSTREAM in call["prompt"] and "no_traffic" in call["prompt"]
    assert call["max_turns"] == 4 and call["component"] == "tier1.skeptic"


def test_relevance_rules(ctx):
    graph = ctx.graph
    ok = parse_observation(
        {
            "kind": "object_field_equals",
            "object_kind": "NetworkPolicy",
            "name": "productcatalogservice",
            "path": "spec",
            "value": "x",
        }
    )
    far = parse_observation(
        {"kind": "no_traffic", "from": "frontend", "to": "currencyservice", "after": AFTER}
    )
    assert check_is_relevant(CAUSE, ok, graph)[0]
    assert not check_is_relevant(CAUSE, far, graph)[0]


def test_object_check_must_name_the_target_object_itself(ctx):
    """Codex #3: a Deployment that only shares the service's name is not the NetworkPolicy."""
    same_name = parse_observation(
        {
            "kind": "object_field_equals",
            "object_kind": "Deployment",
            "name": "productcatalogservice",
            "path": "spec.paused",
            "value": "true",
        }
    )
    assert not check_is_relevant(CAUSE, same_name, ctx.graph)[0]


SELECTOR_CAUSE = Candidate(
    cause_label="service_selector_mismatch",
    target="Service/boutique/productcatalogservice",
    service="productcatalogservice",
    supporting=frozenset({"ev-000000000001"}),
    contradicting=frozenset(),
    checks=(CheckResult("true", "value=0"),),
    observations=(
        parse_observation(
            {"kind": "endpoint_count", "service": "productcatalogservice", "equals": 0}
        ),
    ),
)


def test_traffic_cannot_refute_a_selector_mismatch(ctx):
    """Established connections keep calls flowing after the endpoints are gone (live, Dec 13)."""
    llm = ScriptedLlm([llm_result(skeptic_answer(NO_TRAFFIC_CHECK, "false"))])
    out = challenge(ctx, llm, clock(), SELECTOR_CAUSE, FixedTelemetry(10.5))
    assert out.refuted is False and out.accepted is False and out.check is None
    assert "not a valid refuter for service_selector_mismatch" in out.reason


def test_endpoint_count_still_refutes_a_selector_mismatch(ctx):
    endpoints = {"kind": "endpoint_count", "service": "productcatalogservice", "equals": 0}
    llm = ScriptedLlm([llm_result(skeptic_answer(endpoints, "false"))])
    out = challenge(ctx, llm, clock(), SELECTOR_CAUSE, FixedTelemetry(1.0))  # 1 endpoint
    assert out.accepted is True and out.refuted is True


def test_selector_object_check_is_still_a_refuter(ctx):
    obs = parse_observation(
        {
            "kind": "object_field_equals",
            "object_kind": "Service",
            "name": "productcatalogservice",
            "path": "spec.selector.app",
            "value": "productcatalogservice",
        }
    )
    assert check_is_relevant(SELECTOR_CAUSE, obs, ctx.graph) == (True, "")


def test_refuters_table_is_pinned():
    """Only service_selector_mismatch lost `no_traffic` (2026-12-13); every other label is as
    before, and no refuter is a kind cause_search treats as non-discriminating."""
    from agent.tier1.cause_search import NON_DISCRIMINATING
    from agent.tier1.skeptic import OBJ, REFUTERS

    assert REFUTERS == {
        "networkpolicy_blocks_dependency": frozenset({"no_traffic", OBJ}),
        "service_selector_mismatch": frozenset({"endpoint_count", OBJ}),
        "memory_limit_too_low": frozenset({"restarts_rising", OBJ}),
        "cpu_limit_too_low": frozenset({"latency_p95_above", OBJ}),
        "missing_env_var": frozenset({"restarts_rising", "error_rate_above", OBJ}),
        "wrong_env_value": frozenset({"error_rate_above", "no_traffic", "restarts_rising", OBJ}),
        "probe_misconfigured": frozenset({"endpoint_count", "restarts_rising", OBJ}),
        "bad_image_tag": frozenset({"endpoint_count", OBJ}),
        "unschedulable_resources": frozenset({"endpoint_count", OBJ}),
        "rollout_strategy_blocks": frozenset({OBJ}),
        "injected_latency": frozenset({"latency_p95_above", OBJ}),
        "configmap_value_wrong": frozenset({"error_rate_above", "no_traffic", OBJ}),
        "benign_noise": frozenset({"error_rate_above", "latency_p95_above", "restarts_rising"}),
    }
    for label, kinds in NON_DISCRIMINATING.items():
        assert not (REFUTERS[label] & kinds), label
