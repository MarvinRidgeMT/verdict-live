from datetime import UTC, datetime, timedelta

import pytest
from fakes import CART_POD, CHECKOUT_POD, FRONTEND_POD, REDIS_POD, TERMINATION_LOG_TEXT, FakeHttp

from incident.builder import Sources, build_incident, validate_incident
from incident.grouping import normalize_alert
from mcp_read.jaeger import JaegerClient
from mcp_read.kube import KubeReader
from mcp_read.timeutil import iso, parse_ts


def alert(
    name="ContainerOOMKilled",
    service="cartservice",
    namespace="boutique",
    starts_ago=timedelta(minutes=3),
    fp="fp-1",
):
    labels = {"alertname": name, "severity": "warning", "service": service}
    if namespace is not None:
        labels["namespace"] = namespace
    return normalize_alert(
        {
            "status": "firing",
            "labels": labels,
            "annotations": {"summary": "container was restarted"},
            "startsAt": iso(datetime.now(UTC) - starts_ago),
            "endsAt": "0001-01-01T00:00:00Z",
            "fingerprint": fp,
        }
    )


@pytest.fixture
def sources(backends):
    return Sources(
        kube=backends.kube,
        jaeger=backends.jaeger,
        git=backends.git,
        context="kind-verdict",
        default_namespace="boutique",
    )


def build(sources, alerts=None):
    now = datetime.now(UTC)
    return build_incident("inc-0123456789ab", alerts or [alert()], sources, now)


def pods_by_name(incident):
    return {p["name"]: p for p in incident["pods"]}


def test_incident_validates_against_schema(sources):
    incident, meta = build(sources)
    assert validate_incident(incident) == []
    assert incident["incident_id"] == "inc-0123456789ab" and incident["schema_version"]
    assert meta["errors"] == {}


def test_window_start_is_earliest_alert_minus_5min(sources):
    a1 = alert(starts_ago=timedelta(minutes=3), fp="a")
    a2 = alert(name="HighErrorRate", starts_ago=timedelta(minutes=8), fp="b")
    incident, _ = build(sources, [a1, a2])
    start = parse_ts(incident["window"]["start"])
    assert start == parse_ts(a2["starts_at"]) - timedelta(minutes=5)
    assert incident["window"]["end"] == incident["created_at"]


def test_oomkilled_pod_included_with_last_state(sources):
    incident, _ = build(sources)
    cart = pods_by_name(incident)[CART_POD]
    assert cart["owner"] == {"kind": "Deployment", "name": "cartservice"}
    (c,) = cart["containers"]
    assert c["last_state"]["terminated"]["reason"] == "OOMKilled"
    assert c["resources"]["limits"]["memory"] == "64Mi" and c["restart_count"] == 3
    assert cart["node"] == "verdict-control-plane"
    assert any(cond["type"] == "Ready" and cond["status"] == "False" for cond in cart["conditions"])


def test_unready_pod_included_and_healthy_unnamed_excluded(sources):
    names = set(pods_by_name(build(sources)[0]))
    assert CHECKOUT_POD in names  # Pending, not Ready
    assert FRONTEND_POD not in names  # Running+Ready, not named, no restarts
    assert REDIS_POD not in names  # restarted 3h ago: outside the window


def test_named_workload_included_even_if_healthy(sources):
    names = set(pods_by_name(build(sources, [alert(service="frontend")])[0]))
    assert FRONTEND_POD in names


def test_log_pointers_previous_flag_and_no_text(sources):
    incident, _ = build(sources)
    cart = [p for p in incident["log_pointers"] if p["pod"] == CART_POD]
    assert {p["previous"] for p in cart} == {True, False}
    assert all(p["container"] == "server" and p["namespace"] == "boutique" for p in cart)
    assert all(
        p["since"] == incident["window"]["start"] and p["until"] == incident["window"]["end"]
        for p in cart
    )
    checkout = [p for p in incident["log_pointers"] if p["pod"] == CHECKOUT_POD]
    assert [p["previous"] for p in checkout] == [False]
    assert TERMINATION_LOG_TEXT not in str(incident)
    assert "GC overhead" not in str(incident)


def test_events_window_dedup(sources):
    incident, _ = build(sources)
    reasons = [e["reason"] for e in incident["events"]]
    assert reasons.count("BackOff") == 1 and "FailedScheduling" in reasons
    assert "Pulled" not in reasons
    backoff = next(e for e in incident["events"] if e["reason"] == "BackOff")
    assert backoff["count"] == 5 and backoff["object"]["name"] == CART_POD


def test_trace_pointers_errors_and_slowest(sources):
    incident, meta = build(sources)
    tps = incident["trace_pointers"]
    cart_err = [t for t in tps if t["service"] == "cartservice" and t["error"]]
    assert len(cart_err) == 20  # cap of 20 error traces per service
    # Same trace through cart and frontend is recorded once (first service that found it).
    assert {t["service"] for t in tps} <= {"cartservice", "frontend", "checkoutservice"}
    assert len({t["trace_id"] for t in tps}) == len(tps)  # deduplicated
    slow = [t for t in tps if not t["error"]]
    assert slow and all(t["duration_ms"] >= 0 for t in slow)
    queried = {p.get("query.service_name") for _, p in sources.jaeger.http.calls}
    assert {"cartservice", "frontend", "checkoutservice"} <= queried


def test_recent_commits_from_deployed_ref_exclude_faults(sources, git_repo):
    incident, _ = build(sources)
    shas = [c["sha"] for c in incident["recent_commits"]]
    assert git_repo.shas["decoy"] in shas and git_repo.shas["faults_only"] not in shas
    assert incident["cluster"] == {
        "context": "kind-verdict",
        "manifests_head": git_repo.shas["decoy"],
    }
    for c in incident["recent_commits"]:
        assert all(f.startswith("platform/manifests/") for f in c["files"])
        assert "oom-cart-a" not in c["message"]


def test_build_survives_backend_failures(backends, git_repo):
    """Kubernetes and Jaeger down: the incident is still written and valid; Git supplies the
    manifests head and commits. (No Git and no sync stamp at all is invalid: see
    test_contract_conformance.)"""
    dead_kube = KubeReader("https://k8s.test", FakeHttp({}))  # every path 404
    dead_jaeger = JaegerClient("http://j", FakeHttp({}))
    srcs = Sources(kube=dead_kube, jaeger=dead_jaeger, git=backends.git)
    incident, meta = build(srcs)
    assert validate_incident(incident) == []
    assert incident["pods"] == [] and incident["events"] == []
    assert incident["trace_pointers"] == [] and incident["recent_commits"]
    assert set(meta["errors"]) >= {"pods", "events", "trace_pointers", "deployed_sha"}
    assert incident["cluster"]["manifests_head"] == git_repo.shas["decoy"]


def test_alert_without_namespace_uses_default(sources):
    incident, _ = build(sources, [alert(namespace=None)])
    assert CART_POD in pods_by_name(incident)


def test_invalid_alert_namespace_is_ignored_not_injected(sources):
    incident, meta = build(sources, [alert(namespace="../../secrets")])
    assert validate_incident(incident) == []
    assert all(p["namespace"] == "boutique" for p in incident["pods"])


def test_validate_incident_reports_errors():
    assert validate_incident({"incident_id": "nope"})


def test_callers_queried_even_when_service_has_no_traces(backends):
    """cartservice may not emit traces (it doesn't on P1's cluster); its callers still do."""
    from fakes import ok

    backends.jaeger.http.routes["/api/v3/services"] = ok({"services": ["frontend"]})
    srcs = Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)
    incident, _ = build(srcs)
    queried = {p.get("query.service_name") for _, p in backends.jaeger.http.calls}
    assert queried - {None} == {"frontend"}
    assert incident["trace_pointers"]
    assert {t["service"] for t in incident["trace_pointers"]} == {"frontend"}


EXPORT_OP = "opentelemetry.proto.collector.trace.v1.TraceService/Export"


def test_otel_export_spans_are_not_trace_pointers(backends):
    from fakes import ok

    noise = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "frontend"}}]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "f" * 32,
                                "spanId": "e" * 16,
                                "kind": 3,
                                "name": EXPORT_OP,
                                "startTimeUnixNano": str(int(datetime.now(UTC).timestamp() * 1e9)),
                                "endTimeUnixNano": str(
                                    int(datetime.now(UTC).timestamp() * 1e9) + 900_000_000_000
                                ),
                                "status": {"code": 2},
                            }
                        ]
                    }
                ],
            }
        ]
    }
    real = backends.jaeger.http.routes["/api/v3/traces"]

    def with_noise(params):
        resp = real(params)
        if resp.status_code != 200:
            return resp
        body = resp.json()["result"]
        return ok({"result": {"resourceSpans": noise["resourceSpans"] + body["resourceSpans"]}})

    backends.jaeger.http.routes["/api/v3/traces"] = with_noise
    srcs = Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)
    incident, _ = build(srcs)
    assert "f" * 32 not in {t["trace_id"] for t in incident["trace_pointers"]}


def test_pod_cap_keeps_unhealthy_and_named_pods(sources, monkeypatch):
    import incident.builder as builder

    monkeypatch.setattr(builder, "MAX_PODS", 2)
    # Alert names frontend (healthy). By name alone the cap would keep cart + checkout.
    incident, _ = build(sources, [alert(service="frontend")])
    assert {p["name"] for p in incident["pods"]} == {FRONTEND_POD, CART_POD}


def test_bad_external_values_are_dropped_not_fatal(sources, monkeypatch):
    from mcp_read import jaeger as j

    real = j.trace_summary

    def with_bad_id(trace):
        s = real(trace)
        return {**s, "trace_id": "NOT-HEX"} if s["trace_id"].endswith("1") else s

    monkeypatch.setattr("incident.builder.trace_summary", with_bad_id)
    incident, meta = build(sources)
    assert validate_incident(incident) == []
    assert all(t["trace_id"] != "NOT-HEX" for t in incident["trace_pointers"])
    assert "dropped" in meta and meta["dropped"]["trace_pointers"] >= 1


def test_condition_status_outside_enum_becomes_unknown():
    from incident.builder import _condition

    assert _condition({"type": "Ready", "status": "maybe"})["status"] == "Unknown"
