"""Offline tests for the Part E patch builders (the live run is `python -m verify demo`)."""

from __future__ import annotations

import pytest

from verify.demo import (
    EXPECTED,
    as_expected,
    double_quantity,
    set_configmap_value,
    set_container_resource,
)

DEPLOYMENT = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cartservice
spec:
  template:
    spec:
      containers:
      - name: sidecar
        resources:
          limits:
            cpu: 100m
            memory: 32Mi
      - name: server
        image: x
        resources:
          requests:
            cpu: 200m
            memory: 64Mi
          limits:
            cpu: 500m
            memory: 24Mi
        readinessProbe:
          grpc:
            port: 7070
"""

CONFIGMAP = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: frontend-config
data:
  CURRENCY_SERVICE_ADDR: currencyservice:7000
  CART_SERVICE_ADDR: cartservice:7070
"""


def test_set_container_resource_changes_only_that_containers_limit() -> None:
    out = set_container_resource(DEPLOYMENT, "server", "limits", "memory", "256Mi")
    assert "memory: 256Mi" in out
    assert "memory: 64Mi" in out  # request untouched
    assert "memory: 32Mi" in out  # other container untouched
    assert len(out.splitlines()) == len(DEPLOYMENT.splitlines())
    changed = [a for a, b in zip(DEPLOYMENT.splitlines(), out.splitlines(), strict=True) if a != b]
    assert changed == ["            memory: 24Mi"]


def test_set_container_resource_cpu() -> None:
    out = set_container_resource(DEPLOYMENT, "server", "limits", "cpu", "1000m")
    assert "cpu: 1000m" in out and "cpu: 100m" in out and "cpu: 200m" in out


def test_set_container_resource_missing_container_raises() -> None:
    with pytest.raises(ValueError, match="nope"):
        set_container_resource(DEPLOYMENT, "nope", "limits", "memory", "1Gi")


def test_set_configmap_value_changes_one_key() -> None:
    out = set_configmap_value(CONFIGMAP, "CURRENCY_SERVICE_ADDR", "currencyservice:7001")
    assert "CURRENCY_SERVICE_ADDR: currencyservice:7001" in out
    assert "CART_SERVICE_ADDR: cartservice:7070" in out


def test_set_configmap_value_missing_key_raises() -> None:
    with pytest.raises(ValueError):
        set_configmap_value(CONFIGMAP, "NOPE", "x")


@pytest.mark.parametrize(
    ("given", "want"), [("128Mi", "256Mi"), ("500m", "1000m"), ("1Gi", "2Gi"), ("2", "4")]
)
def test_double_quantity(given: str, want: str) -> None:
    assert double_quantity(given) == want


def _apply(outcome: str, back: bool | None, failed: list[str]) -> dict:
    return {
        "outcome": outcome,
        "applied": True,
        "verified": outcome == "verified",
        "reverted": outcome == "reverted",
        "back_to_prefix_state": back,
        "verify": {"checks": [{"name": n, "pass": False} for n in failed]},
    }


def test_expectations() -> None:
    assert as_expected("good", _apply("verified", None, []), fault_present=False)
    assert as_expected("bad", _apply("reverted", True, ["no_oomkilled"]), fault_present=True)
    # A bad fix that was reverted but left the fault gone is not what we claim.
    assert not as_expected("bad", _apply("reverted", True, ["no_oomkilled"]), fault_present=False)
    assert not as_expected("bad", _apply("reverted", False, ["no_oomkilled"]), fault_present=True)
    assert as_expected("harmful", _apply("reverted", True, ["frontend_ok"]), fault_present=True)
    # Harmful must fail a system-wide check, not only target checks.
    assert not as_expected("harmful", _apply("reverted", True, ["no_oomkilled"]), True)
    assert set(EXPECTED) == {"good", "bad", "harmful"}


def test_get_container_resource_reads_the_right_container() -> None:
    from verify.demo import get_container_resource

    assert get_container_resource(DEPLOYMENT, "server", "limits", "cpu") == "500m"
    assert get_container_resource(DEPLOYMENT, "server", "requests", "memory") == "64Mi"
    assert get_container_resource(DEPLOYMENT, "sidecar", "limits", "memory") == "32Mi"
