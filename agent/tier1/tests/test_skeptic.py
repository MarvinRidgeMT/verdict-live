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
