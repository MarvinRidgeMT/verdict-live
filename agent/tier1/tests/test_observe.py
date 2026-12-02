import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent.tier1.model import parse_observation
from agent.tier1.observe import Lookup, RecordedTelemetry, check, promql_for

FIXTURES = Path(__file__).parent / "fixtures" / "telemetry"
NOW = datetime(2026, 12, 2, 14, 10, 0, tzinfo=UTC)
AFTER = "2026-12-02T14:05:00Z"  # 300 s before NOW


@pytest.fixture
def cascade() -> RecordedTelemetry:
    return RecordedTelemetry(FIXTURES / "t1-a.json")


def obs(**raw):
    return parse_observation(raw)


class DownTelemetry:
    def prom_instant(self, promql):
        return None

    def get_object(self, kind, name, namespace):
        return Lookup("error", None)

    def now(self):
        return NOW


def test_error_rate_above_true_and_false(cascade):
    assert (
        check(
            obs(kind="error_rate_above", service="frontend", value=0.05, after=AFTER), cascade
        ).verdict
        == "true"
    )
    assert (
        check(
            obs(kind="error_rate_above", service="productcatalogservice", value=0.05, after=AFTER),
            cascade,
        ).verdict
        == "false"
    )


def test_error_rate_for_untraced_service_uses_callers(cascade):
    result = check(
        obs(kind="error_rate_above", service="cartservice", value=0.05, after=AFTER), cascade
    )
    assert 'span_kind="SPAN_KIND_CLIENT"' in result.query
    assert "CartService" in result.query
    assert result.verdict == "false"


def test_latency_p95(cascade):
    assert (
        check(
            obs(kind="latency_p95_above", service="frontend", ms=100, after=AFTER), cascade
        ).verdict
        == "false"
    )


def test_latency_for_frontend_has_no_grpc_name_but_server_spans_exist(cascade):
    q = promql_for(obs(kind="latency_p95_above", service="frontend", ms=100, after=AFTER), NOW)
    assert 'service_name="frontend"' in q and "[120s]" in q


def test_no_traffic_true_and_false(cascade):
    assert (
        check(
            obs(kind="no_traffic", **{"from": "frontend"}, to="productcatalogservice", after=AFTER),
            cascade,
        ).verdict
        == "true"
    )
    assert (
        check(
            obs(kind="no_traffic", **{"from": "frontend"}, to="currencyservice", after=AFTER),
            cascade,
        ).verdict
        == "false"
    )


def test_no_traffic_from_untraced_service_is_unknown(cascade):
    r = check(
        obs(kind="no_traffic", **{"from": "cartservice"}, to="redis-cart", after=AFTER), cascade
    )
    assert r.verdict == "unknown"


def test_restarts_rising(cascade):
    assert check(obs(kind="restarts_rising", deployment="cartservice"), cascade).verdict == "false"
    assert check(obs(kind="restarts_rising", deployment="adservice"), cascade).verdict == "true"


def test_endpoint_count(cascade):
    assert (
        check(
            obs(kind="endpoint_count", service="productcatalogservice", equals=1), cascade
        ).verdict
        == "true"
    )
    assert (
        check(
            obs(kind="endpoint_count", service="productcatalogservice", equals=0), cascade
        ).verdict
        == "false"
    )


def test_object_field_list_selector(cascade):
    path = "spec.template.spec.containers[name=server].resources.limits.memory"
    good = obs(
        kind="object_field_equals",
        object_kind="Deployment",
        name="cartservice",
        path=path,
        value="128Mi",
    )
    bad = obs(
        kind="object_field_equals",
        object_kind="Deployment",
        name="cartservice",
        path=path,
        value="64Mi",
    )
    assert check(good, cascade).verdict == "true"
    assert check(bad, cascade).verdict == "false"


def test_object_field_index(cascade):
    r = check(
        obs(
            kind="object_field_equals",
            object_kind="NetworkPolicy",
            name="productcatalogservice",
            path="spec.ingress[0].ports[0].port",
            value="3550",
        ),
        cascade,
    )
    assert r.verdict == "true"


@pytest.mark.parametrize(
    ("path", "verdict"),
    [("spec.paused", "false"), ("spec.nope.deeper", "unknown"), ("spec.replicas[0]", "unknown")],
)
def test_missing_path_is_false_only_under_an_existing_parent(cascade, path, verdict):
    o = obs(
        kind="object_field_equals",
        object_kind="Deployment",
        name="cartservice",
        path=path,
        value="1",
    )
    assert check(o, cascade).verdict == verdict


def test_object_missing_and_secret_are_unknown(cascade):
    assert (
        check(
            obs(
                kind="object_field_equals",
                object_kind="Deployment",
                name="ghost",
                path="spec.replicas",
                value="1",
            ),
            cascade,
        ).verdict
        == "unknown"
    )
    assert (
        check(
            obs(
                kind="object_field_equals", object_kind="Secret", name="x", path="data.k", value="1"
            ),
            cascade,
        ).verdict
        == "unknown"
    )


def test_error_numerator_defaults_to_zero():
    q = promql_for(obs(kind="error_rate_above", service="frontend", value=0.05, after=AFTER), NOW)
    assert q.startswith("(sum(rate(") and "or vector(0))" in q


def test_restart_regex_escapes_dots():
    q = promql_for(obs(kind="restarts_rising", deployment="a.b"), NOW)
    assert 'pod=~"a[.]b-' in q


def test_log_pattern_unknown_without_template_index(cascade):
    r = check(obs(kind="log_pattern", service="frontend", template_id="t-1"), cascade)
    assert r.verdict == "unknown" and "template" in r.detail


@pytest.mark.parametrize(
    "raw",
    [
        {"kind": "error_rate_above", "service": "frontend", "value": 0.05, "after": AFTER},
        {"kind": "no_traffic", "from": "frontend", "to": "productcatalogservice", "after": AFTER},
        {"kind": "restarts_rising", "deployment": "cartservice"},
        {"kind": "endpoint_count", "service": "cartservice", "equals": 0},
        {
            "kind": "object_field_equals",
            "object_kind": "Deployment",
            "name": "cartservice",
            "path": "spec.replicas",
            "value": "1",
        },
    ],
    ids=lambda r: r["kind"],
)
def test_backend_down_is_unknown(raw):
    assert check(parse_observation(raw), DownTelemetry()).verdict == "unknown"


def test_future_after_is_unknown(cascade):
    r = check(
        obs(kind="error_rate_above", service="frontend", value=0.05, after="2026-12-02T15:00:00Z"),
        cascade,
    )
    assert r.verdict == "unknown"


def test_empty_ratio_is_unknown(cascade):
    r = check(
        obs(kind="error_rate_above", service="emailservice", value=0.05, after=AFTER), cascade
    )
    assert r.verdict == "unknown"


def test_window_is_clamped():
    early = promql_for(
        obs(kind="error_rate_above", service="frontend", value=0.05, after="2026-12-01T00:00:00Z"),
        NOW,
    )
    late = promql_for(
        obs(kind="error_rate_above", service="frontend", value=0.05, after="2026-12-02T14:09:50Z"),
        NOW,
    )
    # Current state over the recent window (like the alert rules' [2m]); an early `after`
    # must not pull pre-fault traffic into the rate (live gate on Sonnet, 2026-12-02).
    assert "[120s]" in early and "[60s]" in late


def test_span_names_match_with_and_without_a_leading_slash():
    """Python services (recommendationservice) name client spans "/hipstershop.X/Method";
    Go and Node ones don't (seen on the live cluster, 2026-12-02)."""
    q = promql_for(
        obs(
            kind="no_traffic",
            **{"from": "recommendationservice"},
            to="productcatalogservice",
            after=AFTER,
        ),
        NOW,
    )
    assert 'span_name=~"/?hipstershop[.]ProductCatalogService/.*"' in q
    q = promql_for(
        obs(kind="error_rate_above", service="cartservice", value=0.05, after=AFTER), NOW
    )
    assert 'span_name=~"/?hipstershop[.]CartService/.*"' in q


LIVE_HEALTHY = json.loads((FIXTURES / "t1-live-healthy.json").read_text())


def _case_id(case: dict) -> str:
    o = case["observation"]
    return f"{o['kind']}-{o.get('service') or o.get('deployment') or o.get('from')}"


@pytest.mark.parametrize("case", LIVE_HEALTHY["expected"], ids=_case_id)
def test_recorded_live_healthy_cluster(case):
    """Answers recorded from the live cluster (no fault): every check is decided, none unknown."""
    result = check(
        parse_observation(case["observation"]), RecordedTelemetry(FIXTURES / "t1-live-healthy.json")
    )
    assert result.verdict == case["verdict"] != "unknown"


def test_endpoint_count_uses_the_alerts_endpointslice_metric():
    """Codex #7: the same EndpointSlice data ServiceNoEndpoints alerts on, not the Endpoints
    object; an unknown Service gives no series (unknown), a known one with none gives 0."""
    q = promql_for(obs(kind="endpoint_count", service="cartservice", equals=0), NOW)
    assert "kube_endpointslice_endpoints" in q and 'ready="true"' in q
    assert 'label_kubernetes_io_service_name="cartservice"' in q
    assert 'kube_service_info{namespace="boutique",service="cartservice"}' in q


def test_no_traffic_ignores_pre_fault_traffic_before_after():
    """`after` an hour ago: the query still looks only at the last 2 minutes."""
    q = promql_for(
        obs(
            kind="no_traffic",
            **{"from": "frontend"},
            to="productcatalogservice",
            after="2026-12-02T13:10:00Z",
        ),
        NOW,
    )
    assert "[120s]" in q
