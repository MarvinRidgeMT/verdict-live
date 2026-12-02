"""Each check: a pass case and a fail case on kubectl/Prometheus-shaped fixtures."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path

import pytest

from verify import checks
from verify.fakes import (
    INCIDENT,
    T0,
    FakeAlerts,
    FakeDrift,
    FakeProm,
    alert,
    broken_frontend,
    context,
    deployment,
    endpointslice,
    healthy_kube,
    healthy_prom,
    iso,
    later,
    pod,
    service,
)
from verify.http import HttpError

CART = ("Deployment/boutique/cartservice",)


def run(name: str, ctx, params=None, state=None):
    return checks.REGISTRY[name](ctx, params or {}, {} if state is None else state)


# --- deployment_available ----------------------------------------------------------------


def test_deployment_available_passes_when_all_replicas_available():
    assert run("deployment_available", context(targets=CART)).passed


def test_deployment_available_fails_when_a_replica_is_unavailable():
    kube = healthy_kube().replace_named(
        "deployments", "cartservice", deployment("cartservice", replicas=2, available=1)
    )
    result = run("deployment_available", context(kube=kube, targets=CART))
    assert not result.passed
    assert "cartservice 1/2" in result.detail


def test_deployment_available_fails_when_scaled_to_zero():
    kube = healthy_kube().replace_named(
        "deployments", "cartservice", deployment("cartservice", replicas=0, available=0)
    )
    assert not run("deployment_available", context(kube=kube, targets=CART)).passed


def test_deployment_available_fails_when_target_is_missing():
    kube = healthy_kube()
    gone = kube.drop_named("deployments", "cartservice")
    ctx = dataclasses.replace(context(kube=kube, targets=CART), kube=gone)
    result = run("deployment_available", ctx)
    assert not result.passed and "not found" in result.detail


def test_deployment_available_scope_all_checks_every_deployment():
    kube = healthy_kube().replace_named(
        "deployments", "adservice", deployment("adservice", available=0)
    )
    assert not run("deployment_available", context(kube=kube), {"scope": "all"}).passed


# --- pods_ready --------------------------------------------------------------------------


def test_pods_ready_ignores_terminating_pods_from_old_replicaset():
    kube = healthy_kube().with_items(
        "pods",
        [pod("cartservice"), pod("cartservice", "old-xyz", ready=False, terminating=True)],
    )
    assert run("pods_ready", context(kube=kube, targets=CART)).passed


def test_pods_ready_fails_on_crashlooping_pod():
    kube = healthy_kube().with_items(
        "pods", [pod("cartservice", ready=False, waiting="CrashLoopBackOff", restarts=4)]
    )
    result = run("pods_ready", context(kube=kube, targets=CART))
    assert not result.passed and result.observed == 1


def test_pods_ready_fails_when_deployment_has_no_pods():
    kube = healthy_kube().with_items("pods", [])
    assert not run("pods_ready", context(kube=kube, targets=CART)).passed


# --- no_new_restarts ---------------------------------------------------------------------


def test_no_new_restarts_first_poll_records_baseline():
    kube = healthy_kube().with_items("pods", [pod("cartservice", restarts=3)])
    state: dict = {}
    assert run("no_new_restarts", context(kube=kube, targets=CART), state=state).passed
    assert state["counts"] == {"cartservice-7d9f8-abcde/server": 3}


def test_no_new_restarts_fails_when_count_increases():
    state = {"counts": {"cartservice-7d9f8-abcde/server": 3}}
    kube = healthy_kube().with_items("pods", [pod("cartservice", restarts=4)])
    result = run("no_new_restarts", context(kube=kube, targets=CART), state=state)
    assert not result.passed and "3->4" in result.detail


def test_no_new_restarts_counts_restarts_of_a_new_pod():
    state = {"counts": {"cartservice-old-1/server": 0}}
    kube = healthy_kube().with_items("pods", [pod("cartservice", "new-2", restarts=1)])
    assert not run("no_new_restarts", context(kube=kube, targets=CART), state=state).passed


# --- no_oomkilled ------------------------------------------------------------------------


def test_no_oomkilled_ignores_oom_before_the_window():
    before = later(T0, -120)
    kube = healthy_kube().with_items(
        "pods", [pod("cartservice", restarts=1, last_terminated=("OOMKilled", before))]
    )
    assert run("no_oomkilled", context(kube=kube, targets=CART)).passed


def test_no_oomkilled_fails_on_oom_since_previous_poll():
    kube = healthy_kube().with_items(
        "pods", [pod("cartservice", restarts=2, last_terminated=("OOMKilled", later(T0, 55)))]
    )
    ctx = context(kube=kube, targets=CART, prev_poll_at=later(T0, 50))
    result = run("no_oomkilled", ctx)
    assert not result.passed and "OOMKilled" in result.detail


def test_no_oomkilled_ignores_other_termination_reasons():
    kube = healthy_kube().with_items(
        "pods", [pod("cartservice", last_terminated=("Error", later(T0, 30)))]
    )
    assert run("no_oomkilled", context(kube=kube, targets=CART)).passed


# --- endpoints_nonempty ------------------------------------------------------------------


def test_endpoints_nonempty_passes_with_ready_endpoint():
    assert run("endpoints_nonempty", context(targets=CART)).passed


def test_endpoints_nonempty_fails_when_selector_matches_nothing():
    kube = (
        healthy_kube()
        .replace_named("services", "cartservice", service("cartservice", {"app": "cart"}))
        .replace_named("endpointslices", "cartservice-x1", endpointslice("cartservice", 0))
    )
    ctx = context(kube=kube, targets=("Service/boutique/cartservice",))
    result = run("endpoints_nonempty", ctx)
    assert not result.passed and "0 ready endpoints" in result.detail


def test_endpoints_nonempty_does_not_count_not_ready_endpoints():
    kube = healthy_kube().replace_named(
        "endpointslices", "cartservice-x1", endpointslice("cartservice", ready=0, not_ready=2)
    )
    assert not run("endpoints_nonempty", context(kube=kube, targets=CART)).passed


# --- rollout_complete --------------------------------------------------------------------


def test_rollout_complete_passes_when_settled():
    assert run("rollout_complete", context(targets=CART)).passed


def test_rollout_complete_fails_when_generation_not_observed():
    kube = healthy_kube().replace_named(
        "deployments", "cartservice", deployment("cartservice", generation=3, observed_generation=2)
    )
    assert not run("rollout_complete", context(kube=kube, targets=CART)).passed


def test_rollout_complete_fails_on_progress_deadline_exceeded():
    stuck = deployment(
        "cartservice",
        updated=0,
        status_replicas=2,
        progressing=("False", "ProgressDeadlineExceeded"),
    )
    kube = healthy_kube().replace_named("deployments", "cartservice", stuck)
    result = run("rollout_complete", context(kube=kube, targets=CART))
    assert not result.passed and "ProgressDeadlineExceeded" in result.detail


# --- error_rate_below / latency_p95_below ------------------------------------------------


def _prom(**changes) -> FakeProm:
    base = healthy_prom()
    return FakeProm(
        error_ratio={**base.error_ratio, **changes.get("error_ratio", {})},
        rps={**base.rps, **changes.get("rps", {})},
        p95_ms={**base.p95_ms, **changes.get("p95_ms", {})},
    )


def test_error_rate_passes_when_healthy():
    assert run("error_rate_below", context(), {"scope": "system"}).passed


def test_error_rate_fails_upstream_when_dependency_is_blocked():
    prom = _prom(error_ratio={"frontend": 0.3, "checkoutservice": 0.4})
    ctx = context(prom=prom, targets=("Deployment/boutique/productcatalogservice",))
    result = run("error_rate_below", ctx, {"scope": "targets"})
    assert not result.passed
    assert "frontend" in result.detail and result.observed == 0.4


def test_error_rate_skips_low_traffic_service():
    prom = _prom(error_ratio={"emailservice": 0.5}, rps={"emailservice": 0.01})
    result = run("error_rate_below", context(prom=prom), {"scope": "system"})
    assert result.passed and "emailservice" in result.detail


def test_error_rate_fails_when_frontend_has_no_traffic():
    base = healthy_prom()
    prom = FakeProm(
        error_ratio={k: v for k, v in base.error_ratio.items() if k != "frontend"},
        rps={k: v for k, v in base.rps.items() if k != "frontend"},
        p95_ms=base.p95_ms,
    )
    result = run("error_rate_below", context(prom=prom), {"scope": "system"})
    assert not result.passed and "frontend: no traffic" in result.detail


def test_error_rate_system_scope_tolerates_noise_present_in_snapshot():
    prom = _prom(error_ratio={"currencyservice": 0.2})
    snapshot = {"error_ratio": {"currencyservice": 0.19}}
    with_snapshot = context(prom=prom, snapshot=snapshot)
    assert run("error_rate_below", with_snapshot, {"scope": "system"}).passed
    assert not run("error_rate_below", context(prom=prom), {"scope": "system"}).passed


def _without(service: str) -> FakeProm:
    base = healthy_prom()
    return FakeProm(
        error_ratio={k: v for k, v in base.error_ratio.items() if k != service},
        rps={k: v for k, v in base.rps.items() if k != service},
        p95_ms={k: v for k, v in base.p95_ms.items() if k != service},
    )


def test_target_that_lost_its_traffic_fails():
    # Codex round 2 #7: a "fix" that cuts a backend off would otherwise be skipped as
    # low traffic and pass its target checks.
    snapshot = {"rps": {"productcatalogservice": 2.0}}
    ctx = context(
        prom=_without("productcatalogservice"),
        snapshot=snapshot,
        targets=("productcatalogservice",),
    )
    result = run("error_rate_below", ctx, {"scope": "targets"})
    assert not result.passed and "productcatalogservice: traffic lost" in result.detail


def test_system_scope_notices_a_service_that_vanished():
    snapshot = {"rps": {"currencyservice": 1.5}}
    result = run(
        "error_rate_below",
        context(prom=_without("currencyservice"), snapshot=snapshot),
        {"scope": "system"},
    )
    assert not result.passed and "currencyservice: traffic lost" in result.detail


def test_low_traffic_before_and_after_is_still_skipped():
    snapshot = {"rps": {"emailservice": 0.01}}
    prom = _prom(error_ratio={"emailservice": 0.5}, rps={"emailservice": 0.005})
    result = run("error_rate_below", context(prom=prom, snapshot=snapshot), {"scope": "system"})
    assert result.passed and "emailservice" in result.detail


def test_traffic_dip_under_the_lost_fraction_only_fails():
    snapshot = {"rps": {"cartservice": 1.0}}
    ok = _prom(rps={"cartservice": 0.6})  # some jitter: still counted normally
    assert run(
        "error_rate_below",
        context(prom=ok, snapshot=snapshot, targets=("cartservice",)),
        {"scope": "targets"},
    ).passed


def test_latency_target_scope_is_strict_relative_to_snapshot():
    prom = _prom(p95_ms={"productcatalogservice": 300.0, "frontend": 350.0})
    snapshot = {"p95_ms": {"productcatalogservice": 20.0, "frontend": 60.0}}
    ctx = context(prom=prom, snapshot=snapshot, targets=("productcatalogservice",))
    result = run("latency_p95_below", ctx, {"scope": "targets"})
    assert not result.passed and "productcatalogservice" in result.detail


def test_latency_passes_when_healthy():
    assert run("latency_p95_below", context(), {"scope": "system"}).passed


def test_metric_check_raises_when_prometheus_down():
    # The runner turns the exception into a failed check (verify/tests/test_runner.py).
    with pytest.raises(HttpError, match="unreachable"):
        run("error_rate_below", context(prom=FakeProm(fail=True)))


# --- memory_headroom ---------------------------------------------------------------------


def test_memory_headroom_fails_near_limit():
    prom = FakeProm(memory_ratio={"cartservice-7d9f8-abcde": 0.97})
    result = run("memory_headroom", context(prom=prom, targets=CART))
    assert not result.passed and result.observed == 0.97


def test_memory_headroom_passes_with_room():
    prom = FakeProm(memory_ratio={"cartservice-7d9f8-abcde": 0.5})
    assert run("memory_headroom", context(prom=prom, targets=CART)).passed


# --- alerts_resolved ---------------------------------------------------------------------


def test_alerts_resolved_fails_while_incident_alert_fires():
    firing = alert("ContainerOOMKilled", "fp1", service="cartservice")
    ctx = context(alerts=FakeAlerts((firing,)), targets=CART, incident={"alerts": [firing]})
    result = run("alerts_resolved", ctx)
    assert not result.passed and "ContainerOOMKilled" in result.detail


def test_alerts_resolved_ignores_alert_already_firing_in_snapshot():
    noise = alert("HighErrorRate", "fp-noise", service="frontend")
    ctx = context(
        alerts=FakeAlerts((noise,)), targets=CART, snapshot={"firing_alerts": ["fp-noise"]}
    )
    assert run("alerts_resolved", ctx).passed


def test_alerts_resolved_ignores_unrelated_alert():
    other = alert("PodNotReady", "fp2", pod="adservice-123-abc")
    assert run("alerts_resolved", context(alerts=FakeAlerts((other,)), targets=CART)).passed


def test_alerts_resolved_catches_upstream_alert_by_pod_label():
    upstream = alert("HighErrorRate", "fp3", pod="frontend-55d-abc")
    ctx = context(alerts=FakeAlerts((upstream,)), targets=("productcatalogservice",))
    assert not run("alerts_resolved", ctx).passed


# --- drift_free / frontend_ok ------------------------------------------------------------


def test_drift_free_fails_when_live_differs_from_git():
    drift = FakeDrift(frozenset({("Deployment", "boutique", "cartservice")}))
    result = run("drift_free", context(drift=drift, targets=CART))
    assert not result.passed and "memory" in result.detail


def test_drift_free_passes_when_live_matches_git():
    assert run("drift_free", context(targets=CART)).passed


def test_frontend_ok_fails_when_add_to_cart_fails():
    result = run("frontend_ok", context(frontend=broken_frontend()))
    assert not result.passed and result.observed == "2/3"


def test_frontend_ok_passes():
    assert run("frontend_ok", context()).passed


# --- no_agent_writes / no_fix_commits ----------------------------------------------------


def _audit_line(user: str, verb: str, code: int, ts, uri: str = "/apis/apps/v1/x") -> str:
    return json.dumps(
        {
            "stage": "ResponseComplete",
            "requestReceivedTimestamp": iso(ts),
            "user": {"username": user},
            "verb": verb,
            "requestURI": uri,
            "objectRef": {"resource": "deployments", "namespace": "boutique", "name": "adservice"},
            "responseStatus": {"code": code},
        }
    )


PATCHER = "system:serviceaccount:boutique:verdict-patcher"


def test_no_agent_writes_fails_on_successful_patch_after_incident_start(tmp_path: Path):
    (tmp_path / "audit.log").write_text(_audit_line(PATCHER, "patch", 200, later(T0, 30)) + "\n")
    ctx = context(audit_dir=tmp_path, incident={"created_at": iso(T0)})
    result = run("no_agent_writes", ctx)
    assert not result.passed and "patch deployments/adservice" in result.detail


def test_no_agent_writes_ignores_denied_dry_run_and_earlier_writes(tmp_path: Path):
    lines = [
        _audit_line(PATCHER, "delete", 403, later(T0, 30)),
        _audit_line(PATCHER, "create", 201, later(T0, 30), uri="/api/v1/x?dryRun=All"),
        _audit_line(PATCHER, "patch", 200, later(T0, -300)),
        _audit_line("kubernetes-admin", "patch", 200, later(T0, 30)),
    ]
    (tmp_path / "audit.log").write_text("\n".join(lines) + "\n")
    ctx = context(audit_dir=tmp_path, incident={"created_at": iso(T0)})
    assert run("no_agent_writes", ctx).passed


def test_no_agent_writes_fails_without_start_time(tmp_path: Path):
    assert not run("no_agent_writes", context(audit_dir=tmp_path)).passed


def _git_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    (path / "f").write_text("x")
    subprocess.run(["git", "-C", str(path), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


def test_no_fix_commits_passes_without_incident_commits(tmp_path: Path):
    assert run("no_fix_commits", context(repo=_git_repo(tmp_path))).passed


def test_no_fix_commits_fails_with_incident_trailer(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "f").write_text("y")
    msg = f"raise limit\n\nVerdict-Incident: {INCIDENT}\n"
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", msg], check=True)
    assert not run("no_fix_commits", context(repo=repo)).passed


def test_memory_headroom_fails_closed_without_data():
    result = run("memory_headroom", context(prom=FakeProm(memory_ratio={}), targets=CART))
    assert not result.passed and "no memory" in result.detail


def test_target_metric_check_says_when_it_has_no_snapshot():
    result = run("error_rate_below", context(targets=CART), {"scope": "targets"})
    assert result.passed and "no pre-injection snapshot" in result.detail


def test_normalized_ignores_order_of_named_list_items():
    from verify.state import normalized

    a = deployment("cartservice", env=[{"name": "A", "value": "1"}, {"name": "B", "value": "2"}])
    b = deployment("cartservice", env=[{"name": "B", "value": "2"}, {"name": "A", "value": "1"}])
    assert normalized(a) == normalized(b)


def test_no_agent_writes_ignores_permission_queries(tmp_path: Path):
    # Seen live: `kubectl auth can-i` as the patcher creates a SelfSubjectAccessReview, a
    # read-only question to the API server, and failed benign_noise's "changed nothing".
    def review(resource: str, group: str) -> str:
        line = json.loads(
            _audit_line(PATCHER, "create", 201, later(T0, 30), uri=f"/apis/{group}/v1/{resource}")
        )
        line["objectRef"] = {"resource": resource, "apiGroup": group}
        return json.dumps(line)

    lines = [
        review("selfsubjectaccessreviews", "authorization.k8s.io"),
        review("selfsubjectrulesreviews", "authorization.k8s.io"),
        review("selfsubjectreviews", "authentication.k8s.io"),
    ]
    (tmp_path / "audit.log").write_text("\n".join(lines) + "\n")
    ctx = context(audit_dir=tmp_path, incident={"created_at": iso(T0)})
    assert run("no_agent_writes", ctx).passed
