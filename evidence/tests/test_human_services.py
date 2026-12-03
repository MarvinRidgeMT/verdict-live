"""Service aliases (ported from abhinav/messy-input faf441e)."""

import pytest

from evidence.human.services import TRACED, match_service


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
