"""Claim model, service matching and the rules-only extractor (the VERDICT_SIE=off path)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from evidence.human.claims import TextUnit, metric_for, rules_extract
from evidence.human.services import TRACED, match_service

NY = ZoneInfo("America/New_York")
TS = datetime(2026, 12, 1, 19, 20, tzinfo=UTC)


def _unit(text: str, line: int = 1) -> TextUnit:
    return TextUnit(text=text, file="thread.jsonl", ts=TS, tz=NY, locator={"line": line})


@pytest.mark.parametrize(
    ("text", "service"),
    [
        ("payment is down", "paymentservice"),
        ("the whole site is slow", "frontend"),
        ("cart keeps crashing", "cartservice"),
        ("product catalog latency", "productcatalogservice"),
        ("recs are empty", "recommendationservice"),
        ("checkout pe payment fail ho raha hai", "checkoutservice"),
        ("redis looks fine", "redis-cart"),
    ],
)
def test_match_service_aliases(text: str, service: str) -> None:
    assert match_service(text)[0] == service


def test_unknown_service_kept_as_text() -> None:
    assert match_service("the CDN is serving stale images") == (None, "CDN")
    assert match_service("nothing to see") == (None, None)


def test_traced_set_matches_metrics_doc() -> None:
    assert "cartservice" not in TRACED and "frontend" in TRACED


@pytest.mark.parametrize(
    ("text", "metric"),
    [
        ("orders are failing", "error_rate"),
        ("lots of 500s", "error_rate"),
        ("site is super slow", "latency_p95"),
        ("cart is crashlooping", "restarts"),
        ("payment is down", "availability"),
        ("someone changed the config", None),
    ],
)
def test_metric_for(text: str, metric: str | None) -> None:
    assert metric_for(text) == metric


def test_rules_symptom_payment_down() -> None:
    [claim] = rules_extract([_unit("payment is down")])
    assert claim.kind == "symptom"
    assert claim.said_at == "2026-12-01T19:20:00Z"
    assert claim.service == "paymentservice"
    assert claim.metric == "availability"
    assert claim.extractor == "rules"
    assert claim.confidence == 0.5


def test_rules_action_restart() -> None:
    [claim] = rules_extract([_unit("I restarted the cart pod 10 minutes ago")])
    assert claim.kind == "action_taken"
    assert claim.service == "cartservice"
    assert claim.time_start == "2026-12-01T19:10:00Z"


def test_rules_hinglish_action() -> None:
    [claim] = rules_extract([_unit("cart ko restart kiya, still same")])
    assert claim.kind == "action_taken" and claim.service == "cartservice"


def test_rules_suspected_cause_config() -> None:
    [claim] = rules_extract([_unit("I think someone changed the productcatalog config")])
    assert claim.kind == "suspected_cause"
    assert claim.service == "productcatalogservice"


def test_rules_time_only_claim() -> None:
    [claim] = rules_extract([_unit("since about 2")])
    assert claim.kind == "time"
    assert claim.time_start == "2026-12-01T19:00:00Z"
    assert claim.time_precision_s == 600


def test_rules_scope_claim() -> None:
    [claim] = rules_extract([_unit("everyone is affected")])
    assert claim.kind == "scope"


def test_rules_splits_clauses_and_inherits_service() -> None:
    claims = rules_extract([_unit("Checkout keeps restarting. Maybe someone changed its config")])
    assert [c.kind for c in claims] == ["symptom", "suspected_cause"]
    assert claims[1].service == "checkoutservice"


def test_chatter_gives_no_claims() -> None:
    assert rules_extract([_unit("ok looking"), _unit("thanks!")]) == []


def test_quote_offsets_point_into_source() -> None:
    unit = _unit("hey all. payment is down since 2:10pm, and checkout is slow")
    claims = rules_extract([unit])
    assert len(claims) == 2
    for claim in claims:
        loc = claim.source["offset_or_segment"]
        assert unit.text[loc["char_start"] : loc["char_end"]] == claim.quote
        assert loc["line"] == 1
        assert claim.source["file"] == "thread.jsonl"


def test_claim_ids_are_stable_and_opaque() -> None:
    a = rules_extract([_unit("payment is down")])[0]
    b = rules_extract([_unit("payment is down")])[0]
    assert a.claim_id == b.claim_id
    assert a.claim_id.startswith("cl-") and len(a.claim_id) == 15
    assert "payment" not in a.claim_id


def test_value_extracted() -> None:
    [claim] = rules_extract([_unit("error rate is like 18% on checkout")])
    assert claim.value == "18%"


def test_to_dict_has_contract_fields() -> None:
    d = rules_extract([_unit("payment is down")])[0].to_dict()
    assert set(d) == {
        "claim_id",
        "kind",
        "said_at",
        "service",
        "service_text",
        "time_start",
        "time_end",
        "time_text",
        "time_precision_s",
        "metric",
        "value",
        "quote",
        "confidence",
        "extractor",
        "source",
        "evidence_ids",
    }
