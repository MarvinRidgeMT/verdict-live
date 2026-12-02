from tier0_builders import (
    alert,
    class_fact,
    container,
    event,
    evidence,
    fact,
    incident,
    log_fact,
    pod,
)

from agent.tier0 import facts as F


def test_workload_of_deployment_owner_replicaset_owner_and_bare_pod():
    assert F.workload_of(pod("cartservice")) == "cartservice"
    assert F.workload_of(pod("cartservice", owner_kind="ReplicaSet")) == "cartservice"
    assert F.workload_of(pod("cartservice", owner_kind=None)) is None


def test_workload_of_ignores_other_namespaces():
    p = pod("cartservice")
    p["namespace"] = "monitoring"
    assert F.workload_of(p) is None


def test_missing_env_var_from_go_and_python_messages():
    # microservices-demo v0.10.7: src/checkoutservice/main.go mustMapEnv and
    # src/recommendationservice/recommendation_server.py
    go = 'panic: environment variable "PAYMENT_SERVICE_ADDR" not set'
    py = "Exception: PRODUCT_CATALOG_SERVICE_ADDR environment variable not set"
    assert F.missing_env_var(go) == "PAYMENT_SERVICE_ADDR"
    assert F.missing_env_var(py) == "PRODUCT_CATALOG_SERVICE_ADDR"
    assert F.missing_env_var("dial tcp redis-cart:6379: connection refused") == ""


def test_container_candidate_facts_for_oom_pod():
    crash = pod(
        "cartservice",
        container(
            restarts=4,
            ready=False,
            waiting="CrashLoopBackOff",
            last_reason="OOMKilled",
            limit="24Mi",
        ),
    )
    inc = incident(pods=[crash], alerts=[alert("ContainerOOMKilled", "cartservice")])
    ev = evidence(
        fact(
            "container.oom_killed",
            {"kind": "Pod", "name": crash["name"], "namespace": "boutique", "container": "server"},
            value={"exit_code": 137},
        )
    )

    cands = F.candidates(inc, ev)

    c = next(c for c in cands if c.target["kind"] == "Deployment")
    assert c.target == {
        "kind": "Deployment",
        "name": "cartservice",
        "namespace": "boutique",
        "container": "server",
    }
    assert c.facts["container.lastState.terminated.reason"] == "OOMKilled"
    assert c.facts["container.lastState.terminated.exitCode"] == 137
    assert c.facts["container.state.waiting.reason"] == "CrashLoopBackOff"
    assert c.facts["container.restart_count"] == 4
    assert c.facts["evidence.oom_killed"] is True
    assert c.facts["container.memory_limit"] == "24Mi"
    assert c.evidence_refs  # the oom fact id is cited


def test_worst_pod_wins_when_a_rollout_has_an_old_healthy_pod():
    old = pod("cartservice", container(), suffix="549c7b5dbb-gb2q8")
    new = pod(
        "cartservice",
        container(restarts=5, ready=False, waiting="CrashLoopBackOff", last_reason="OOMKilled"),
        suffix="55f67b59c7-x94cj",
    )
    c = F.candidates(incident(pods=[old, new]), evidence())[0]
    assert c.facts["container.restart_count"] == 5
    assert c.facts["workload.pods_not_ready"] == 1


def test_env_line_from_evidence_log_fact():
    p = pod(
        "checkoutservice",
        container(
            restarts=3, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=2
        ),
    )
    ev = evidence(log_fact(p["name"], 'panic: environment variable "PAYMENT_SERVICE_ADDR" not set'))
    c = F.candidates(incident(pods=[p]), ev)[0]
    assert c.facts["log.missing_env_var"] == "PAYMENT_SERVICE_ADDR"


def test_probe_failed_events_counted_for_workload_pods_only():
    p = pod("frontend", container(ready=False))
    other = pod("adservice", container())
    inc = incident(
        pods=[p, other],
        events=[
            event(
                "Unhealthy", p["name"], message="Readiness probe failed: HTTP probe failed", count=7
            ),
            event("Unhealthy", other["name"], count=2, type_="Normal"),
        ],
    )
    by_name = {c.target["name"]: c for c in F.candidates(inc, evidence())}
    assert by_name["frontend"].facts["events.probe_failed"] == 7
    assert by_name["adservice"].facts["events.probe_failed"] == 0


def test_service_candidate_from_no_endpoints_alert():
    p = pod("cartservice", container())
    inc = incident(pods=[p], alerts=[alert("ServiceNoEndpoints", "cartservice")])
    svc = next(c for c in F.candidates(inc, evidence()) if c.target["kind"] == "Service")
    assert svc.target == {"kind": "Service", "name": "cartservice", "namespace": "boutique"}
    assert svc.facts["service.no_endpoints"] is True
    assert svc.facts["workload.pods_seen"] == 1
    assert svc.facts["workload.pods_not_ready"] == 0


def test_alerts_outside_boutique_or_without_service_are_not_targets():
    inc = incident(
        alerts=[
            alert("ServiceNoEndpoints", "prometheus", namespace="monitoring"),
            alert("ServiceNoEndpoints", None),
        ]
    )
    assert [c for c in F.candidates(inc, evidence()) if c.target["kind"] == "Service"] == []


def test_class_score_for_target():
    ev = evidence(
        class_fact("cartservice", "memory_limit_too_low", 0.91),
        class_fact("frontend", "benign_noise", 0.6),
    )
    label, score, fid = F.class_score(ev, {"kind": "Deployment", "name": "cartservice"})
    assert (label, score) == ("memory_limit_too_low", 0.91)
    assert fid.startswith("ev-")
    assert F.class_score(ev, {"kind": "Deployment", "name": "redis-cart"}) is None


def test_alerting_services_split_workload_and_trace_alerts():
    inc = incident(
        alerts=[
            alert("PodCrashLooping", "cartservice"),
            alert("HighErrorRate", "frontend"),
            alert("HighLatencyP95", "productcatalogservice"),
        ]
    )
    workload, trace = F.alerting_services(inc)
    assert workload == {"cartservice"}
    assert trace == {"frontend", "productcatalogservice"}


def test_callers_of_is_transitive_in_the_boutique_graph():
    assert "frontend" in F.callers_of("cartservice")
    assert "checkoutservice" in F.callers_of("cartservice")
    assert "frontend" in F.callers_of("redis-cart")  # via cartservice
    assert "productcatalogservice" not in F.callers_of("cartservice")


def test_fact_names_match_what_candidates_produce():
    crash = pod("cartservice", container(restarts=1))
    inc = incident(pods=[crash], alerts=[alert("ServiceNoEndpoints", "cartservice")])
    for c in F.candidates(inc, evidence()):
        assert set(c.facts) == F.FACT_NAMES[c.target["kind"]]


def test_events_must_be_boutique_pods_inside_the_window():
    p = pod("frontend", container(ready=False))
    old = event("Unhealthy", p["name"], count=50)
    old["ts"] = "2026-12-01T09:00:00Z"  # before the window
    other_ns = event("Unhealthy", p["name"], count=50)
    other_ns["object"]["namespace"] = "default"
    node = event("Unhealthy", p["name"], count=50)
    node["object"]["kind"] = "Node"
    inc = incident(pods=[p], events=[old, other_ns, node])
    c = F.candidates(inc, evidence())[0]
    assert c.facts["events.probe_failed"] == 0


def test_failing_probes_from_event_messages():
    p = pod("frontend", container(ready=False))
    inc = incident(
        pods=[p],
        events=[
            event("Unhealthy", p["name"], message="Readiness probe failed: HTTP 500"),
            event("Unhealthy", p["name"], message="Liveness probe failed: timeout"),
        ],
    )
    assert F.failing_probes(inc, {p["name"]}) == {"readinessProbe", "livenessProbe"}
