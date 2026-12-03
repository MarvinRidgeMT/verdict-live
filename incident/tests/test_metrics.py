"""Spanmetrics peaks in the incident snapshot (requests.md 2026-12-02, Abhinav).

Prometheus answers come from fixtures/prom/*.json, written in the exact shape of
/api/v1/query_range responses (numeric timestamps, string values, "NaN" where a ratio or
quantile has no data). No live cluster.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeHttp, FakeResponse, ok
from test_builder import alert

from incident.builder import (
    ERROR_RATE_QUERY,
    LATENCY_P95_QUERY,
    METRICS_STEP_S,
    Sources,
    build_incident,
    validate_incident,
)
from mcp_read.prom import PromClient
from mcp_read.timeutil import parse_ts

PROM_FIXTURES = Path(__file__).parent / "fixtures" / "prom"
T0 = datetime(2026, 12, 3, 13, 51, 0, tzinfo=UTC)  # first sample in the fixtures


def _at(i: int) -> str:
    return (T0 + timedelta(seconds=15 * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _recorded(name: str) -> dict:
    return json.loads((PROM_FIXTURES / name).read_text())


def prom_http(error_body=None, latency_body=None) -> FakeHttp:
    """Answer each of the two queries with its recorded response."""
    bodies = {
        ERROR_RATE_QUERY: error_body or _recorded("spanmetrics_error_ratio.json"),
        LATENCY_P95_QUERY: latency_body or _recorded("spanmetrics_latency_p95.json"),
    }

    def query_range(params):
        body = bodies.get(params["query"])
        if body is None:
            return FakeResponse(400, {"status": "error", "errorType": "bad_data", "error": "?"})
        return ok(body)

    return FakeHttp({"/api/v1/query_range": query_range})


def make_sources(backends, http: FakeHttp | None) -> Sources:
    return Sources(
        kube=backends.kube,
        jaeger=backends.jaeger,
        git=backends.git,
        prom=PromClient("http://prom.test", http) if http is not None else None,
    )


def build(sources, alerts=None, now=None):
    return build_incident(
        "inc-0123456789ab", alerts or [alert()], sources, now or datetime.now(UTC)
    )


def by_service(incident):
    return {m["service"]: m for m in incident["metrics"]}


def test_one_item_per_service_with_traffic_and_peaks_from_recorded_responses(backends):
    incident, meta = build(make_sources(backends, prom_http()))
    assert meta["errors"] == {}
    assert sorted(by_service(incident)) == ["checkoutservice", "frontend", "productcatalogservice"]
    assert by_service(incident)["frontend"] == {
        "service": "frontend",
        "error_rate_peak": 0.211765,
        "error_rate_peak_at": _at(4),
        "latency_p95_peak_ms": 4870.25,
        "latency_p95_peak_at": _at(3),  # a tie keeps the earliest sample
        "step_s": METRICS_STEP_S,
        "source": "spanmetrics",
    }
    assert meta["counts"]["metrics"] == 3


def test_peak_ties_keep_the_earliest_time(backends):
    incident, _ = build(make_sources(backends, prom_http()))
    checkout = by_service(incident)["checkoutservice"]
    assert (checkout["error_rate_peak"], checkout["error_rate_peak_at"]) == (0.3125, _at(2))
    assert (checkout["latency_p95_peak_ms"], checkout["latency_p95_peak_at"]) == (2512.5, _at(2))


def test_traffic_without_error_series_has_a_null_error_rate(backends):
    """No STATUS_CODE_ERROR series: the ratio query returns nothing for the service (no data),
    so the peak is null, not a made-up 0.0 with an invented time."""
    incident, _ = build(make_sources(backends, prom_http()))
    catalog = by_service(incident)["productcatalogservice"]
    assert catalog["error_rate_peak"] is None and catalog["error_rate_peak_at"] is None


def test_an_infinite_p95_makes_the_latency_peak_unknown(backends):
    """+Inf means p95 sat above the top bucket: any finite number would understate it."""
    incident, _ = build(make_sources(backends, prom_http()))
    catalog = by_service(incident)["productcatalogservice"]
    assert catalog["latency_p95_peak_ms"] is None and catalog["latency_p95_peak_at"] is None


def test_no_data_is_null_and_all_nan_services_are_left_out(backends):
    empty = {"status": "success", "data": {"resultType": "matrix", "result": []}}
    incident, meta = build(make_sources(backends, prom_http(latency_body=empty)))
    assert meta["errors"] == {}
    assert "currencyservice" not in by_service(incident)  # NaN only: no traffic in the window
    frontend = by_service(incident)["frontend"]
    assert frontend["latency_p95_peak_ms"] is None and frontend["latency_p95_peak_at"] is None
    assert frontend["error_rate_peak"] == 0.211765


def test_incident_with_metrics_validates_against_schema(backends):
    incident, _ = build(make_sources(backends, prom_http()))
    assert validate_incident(incident) == []
    assert incident["schema_version"] == "1.1"


def test_queries_are_the_documented_ones_over_the_incident_window(backends):
    http = prom_http()
    now = datetime.now(UTC)
    incident, _ = build(make_sources(backends, http), now=now)
    calls = [params for path, params in http.calls if path == "/api/v1/query_range"]
    assert [c["query"] for c in calls] == [ERROR_RATE_QUERY, LATENCY_P95_QUERY]
    window = incident["window"]
    for c in calls:
        assert float(c["start"]) == pytest.approx(parse_ts(window["start"]).timestamp(), abs=1)
        assert float(c["end"]) == pytest.approx(parse_ts(window["end"]).timestamp(), abs=1)
        assert c["step"] == str(METRICS_STEP_S)


def test_documented_queries_match_metrics_md():
    doc = (Path(__file__).resolve().parents[2] / "docs/platform/metrics.md").read_text()
    flat = " ".join(doc.split())
    assert ERROR_RATE_QUERY in flat and LATENCY_P95_QUERY in flat


def test_long_window_queries_the_last_six_hours(backends):
    http = prom_http()
    now = datetime.now(UTC)
    old = alert(starts_ago=timedelta(hours=9))
    build(make_sources(backends, http), alerts=[old], now=now)
    start, end, step = (float(http.calls[0][1][k]) for k in ("start", "end", "step"))
    assert end - start == pytest.approx(6 * 3600, abs=1)
    assert step >= 6 * 3600 / 720  # the reader's point cap


def test_prometheus_failure_omits_metrics_and_records_the_error(backends):
    broken = FakeHttp({})  # every path answers 404
    incident, meta = build(make_sources(backends, broken))
    assert "metrics" not in incident and "metrics" in meta["errors"]
    assert validate_incident(incident) == []


def test_without_prometheus_metrics_are_not_collected(backends):
    incident, meta = build(make_sources(backends, None))
    assert "metrics" not in incident and meta["errors"] == {}
