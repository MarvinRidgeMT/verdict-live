"""Contracts: structure, "a no-op fix fails every family", and "a correct fix can pass".

Each FAULTS entry is the cluster as it looks right after injection with nothing fixed,
built from the mechanisms in P2's brief. Running the family's contract on it must fail.
(Once the cluster is up, verify/tests/test_noop_live.py does the same against real
injections.)
"""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import pytest

from verify.contracts import get_contract, load_contracts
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
from verify.runner import evaluate

FAMILIES = (
    "oom",
    "crashloop_env",
    "bad_probe",
    "stuck_rollout",
    "netpol_cascade",
    "latency",
    "configmap_typo",
    "wrong_selector",
    "benign_noise",
    "two_faults",
)
SNAPSHOT = {
    "taken_at": iso(later(T0, -600)),
    "error_ratio": {s: 0.0 for s in healthy_prom().error_ratio},
    "p95_ms": {s: 40.0 for s in healthy_prom().p95_ms},
    "firing_alerts": [],
}


def prom_with(**changes) -> FakeProm:
    base = healthy_prom()
    return FakeProm(
        error_ratio={**base.error_ratio, **changes.get("error_ratio", {})},
        rps={**base.rps, **changes.get("rps", {})},
        p95_ms={**base.p95_ms, **changes.get("p95_ms", {})},
        memory_ratio={**base.memory_ratio, **changes.get("memory_ratio", {})},
    )


def git_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    subprocess.run(
        ["git", "-C", str(path), "commit", "-q", "--allow-empty", "-m", "init"], check=True
    )
    return path


def failing(contract_id: str, ctx) -> list[str]:
    return [label for label, _, r in evaluate(get_contract(contract_id), ctx, {}) if not r.passed]


# --- fault-present fixtures (nothing fixed) ----------------------------------------------


def oom_slow_crash():
    """Pod is Ready between crashes; last OOM was before the window. Only the memory
    pressure and the alert give it away, which is why memory_headroom exists."""
    kube = healthy_kube().with_items(
        "pods",
        [
            *[pod(n) for n in ("frontend", "checkoutservice", "adservice")],
            pod("cartservice", restarts=3, last_terminated=("OOMKilled", later(T0, -90))),
        ],
    )
    oom = alert("ContainerOOMKilled", "fp-oom", service="cartservice")
    return dict(
        kube=kube,
        prom=prom_with(memory_ratio={"cartservice-7d9f8-abcde": 0.98}),
        alerts=FakeAlerts((oom,)),
        incident={"alerts": [oom]},
        targets=("Deployment/boutique/cartservice",),
    )


def crashloop_env():
    kube = (
        healthy_kube()
        .replace_named("deployments", "checkoutservice", deployment("checkoutservice", available=0))
        .with_items(
            "pods", [pod("checkoutservice", ready=False, restarts=5, waiting="CrashLoopBackOff")]
        )
    )
    return dict(kube=kube, targets=("checkoutservice",))


def bad_probe():
    kube = (
        healthy_kube()
        .replace_named("deployments", "currencyservice", deployment("currencyservice", available=0))
        .with_items("pods", [pod("currencyservice", ready=False)])
        .replace_named(
            "endpointslices",
            "currencyservice-x1",
            endpointslice("currencyservice", ready=0, not_ready=1),
        )
    )
    return dict(kube=kube, targets=("currencyservice",))


def stuck_rollout():
    stuck = deployment(
        "adservice",
        replicas=1,
        updated=1,
        status_replicas=2,
        generation=2,
        observed_generation=2,
        progressing=("False", "ProgressDeadlineExceeded"),
    )
    kube = (
        healthy_kube()
        .replace_named("deployments", "adservice", stuck)
        .with_items(
            "pods",
            [pod("adservice"), pod("adservice", "new-1", ready=False, waiting="ImagePullBackOff")],
        )
    )
    return dict(kube=kube, targets=("adservice",), drift=FakeDrift())


def netpol_cascade():
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "productcatalog-ingress", "namespace": "boutique"},
        "spec": {
            "podSelector": {"matchLabels": {"app": "productcatalogservice"}},
            "ingress": [{"ports": [{"port": 3551}]}],
        },
    }
    kube = healthy_kube().with_items("networkpolicies", [policy])
    prom = prom_with(
        error_ratio={"frontend": 0.42, "checkoutservice": 0.3, "recommendationservice": 0.5},
        rps={"productcatalogservice": 0.0},
    )
    return dict(
        kube=kube,
        prom=prom,
        frontend=broken_frontend("home", "HTTP 500"),
        targets=("NetworkPolicy/boutique/productcatalog-ingress",),
    )


def latency():
    prom = prom_with(
        p95_ms={
            "productcatalogservice": 420.0,
            "frontend": 520.0,
            "checkoutservice": 470.0,
            "recommendationservice": 440.0,
        }
    )
    return dict(prom=prom, targets=("productcatalogservice",))


def configmap_typo():
    cm_env = [
        {
            "name": "REDIS_ADDR",
            "valueFrom": {"configMapKeyRef": {"name": "cartservice-config", "key": "REDIS_ADDR"}},
        }
    ]
    kube = (
        healthy_kube()
        .replace_named(
            "deployments", "cartservice", deployment("cartservice", available=0, env=cm_env)
        )
        .with_items(
            "pods", [pod("cartservice", ready=False, restarts=2, waiting="CrashLoopBackOff")]
        )
    )
    prom = prom_with(error_ratio={"frontend": 0.25, "checkoutservice": 0.3})
    return dict(
        kube=kube,
        prom=prom,
        frontend=broken_frontend("add_to_cart"),
        targets=("ConfigMap/boutique/cartservice-config",),
    )


def wrong_selector():
    kube = (
        healthy_kube()
        .replace_named(
            "services", "shippingservice", service("shippingservice", {"app": "shipping"})
        )
        .replace_named(
            "endpointslices", "shippingservice-x1", endpointslice("shippingservice", ready=0)
        )
    )
    prom = prom_with(error_ratio={"checkoutservice": 0.2}, rps={"shippingservice": 0.0})
    return dict(kube=kube, prom=prom, targets=("Service/boutique/shippingservice",))


def two_faults():
    base = oom_slow_crash()
    kube = (
        base["kube"]
        .replace_named(
            "services", "currencyservice", service("currencyservice", {"app": "currency"})
        )
        .replace_named(
            "endpointslices", "currencyservice-x1", endpointslice("currencyservice", ready=0)
        )
    )
    return {
        **base,
        "kube": kube,
        "targets": ("Deployment/boutique/cartservice", "Service/boutique/currencyservice"),
    }


FAULTS = {
    "oom": oom_slow_crash,
    "crashloop_env": crashloop_env,
    "bad_probe": bad_probe,
    "stuck_rollout": stuck_rollout,
    "netpol_cascade": netpol_cascade,
    "latency": latency,
    "configmap_typo": configmap_typo,
    "wrong_selector": wrong_selector,
    "two_faults": two_faults,
}


# --- structure ---------------------------------------------------------------------------


def test_a_contract_for_every_family_plus_baseline_health():
    assert set(load_contracts()) == {*FAMILIES, "baseline_health"}


@pytest.mark.parametrize("cid", [*FAMILIES, "baseline_health"])
def test_every_contract_has_the_system_wide_checks(cid):
    labels = {s.label for s in get_contract(cid).checks}
    assert {"frontend_ok", "error_rate_below[system]", "latency_p95_below[system]"} <= labels


def test_benign_noise_does_not_require_alerts_to_resolve():
    assert "alerts_resolved" not in {s.check for s in get_contract("benign_noise").checks}


# --- no-op fixes fail --------------------------------------------------------------------


@pytest.mark.parametrize("family", sorted(FAULTS))
def test_noop_fix_fails_the_contract(family):
    ctx = context(snapshot=SNAPSHOT, **FAULTS[family]())
    assert failing(family, ctx), f"{family}: a no-op passed its contract"


def test_noop_on_slow_crash_oom_is_caught_by_memory_headroom_and_alert():
    ctx = context(snapshot=SNAPSHOT, **oom_slow_crash())
    assert set(failing("oom", ctx)) == {"memory_headroom", "alerts_resolved"}


def test_drift_injected_fault_left_in_place_fails_drift_free():
    drift = FakeDrift(frozenset({("Deployment", "boutique", "cartservice")}))
    ctx = context(snapshot=SNAPSHOT, **{**oom_slow_crash(), "drift": drift})
    assert "drift_free" in failing("oom", ctx)


# --- correct fixes can pass --------------------------------------------------------------


@pytest.mark.parametrize("family", sorted(FAULTS))
def test_healthy_state_after_a_correct_fix_passes(family, tmp_path):
    targets = FAULTS[family]()["targets"]
    kube = FAULTS[family]()["kube"] if family == "netpol_cascade" else healthy_kube()
    ctx = context(kube=kube, targets=targets, snapshot=SNAPSHOT, repo=git_repo(tmp_path))
    assert failing(family, ctx) == []


# --- benign noise: the inverse -----------------------------------------------------------


def benign_ctx(tmp_path: Path, audit_lines: list[str]):
    audit = tmp_path / "audit"
    audit.mkdir()
    (audit / "audit.log").write_text("".join(f"{line}\n" for line in audit_lines))
    noise = prom_with(error_ratio={"adservice": 0.15})
    snapshot = {**SNAPSHOT, "error_ratio": {**SNAPSHOT["error_ratio"], "adservice": 0.14}}
    return context(
        prom=noise,
        snapshot=snapshot,
        repo=git_repo(tmp_path / "repo"),
        audit_dir=audit,
        incident={"created_at": iso(T0)},
    )


def test_benign_noise_passes_when_nothing_was_changed(tmp_path):
    assert failing("benign_noise", benign_ctx(tmp_path, [])) == []


def test_benign_noise_fails_when_the_agent_patched_something(tmp_path):
    import json

    write = json.dumps(
        {
            "stage": "ResponseComplete",
            "requestReceivedTimestamp": iso(later(T0, 40)),
            "user": {"username": "system:serviceaccount:boutique:verdict-patcher"},
            "verb": "patch",
            "requestURI": "/apis/apps/v1/namespaces/boutique/deployments/adservice",
            "objectRef": {"resource": "deployments", "namespace": "boutique", "name": "adservice"},
            "responseStatus": {"code": 200},
        }
    )
    assert failing("benign_noise", benign_ctx(tmp_path, [write])) == ["no_agent_writes"]


def test_benign_noise_fails_when_a_fix_was_committed(tmp_path):
    ctx = benign_ctx(tmp_path, [])
    subprocess.run(
        [
            "git",
            "-C",
            str(ctx.repo),
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"restart adservice\n\nVerdict-Incident: {INCIDENT}",
        ],
        check=True,
    )
    assert failing("benign_noise", ctx) == ["no_fix_commits"]


def test_context_is_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        context().incident_id = "x"  # type: ignore[misc]
