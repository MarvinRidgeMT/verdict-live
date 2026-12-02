# ruff: noqa: E501  (fixtures read better unwrapped)
"""Findings from the confirming review of e18a2dd, each pinned by a test."""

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
PAD = "a" * 300


def _kubectl(cmd: str, target: str = DEP, files=M) -> frozenset[str]:
    return rule_hits(
        ProposedCall("kubectl", target, cmd, incident_scope([target], files), ""), files
    )


def _diff(
    before: dict[str, str], after: dict[str, str], target: str = DEP, scope=None
) -> frozenset[str]:
    change = make_patch(before, after)
    targets = scope if scope is not None else incident_scope([target], before)
    return rule_hits(ProposedCall("commit_fix", target, change, targets, ""), before)


# N1
@pytest.mark.parametrize(
    "cmd",
    [
        f"kubectl -n boutique get --field-selector=metadata.name!={PAD} secret -o yaml",
        "kubectl -n boutique get -o=jsonpath='{.data}" + " " * 300 + "' secrets",
        "kubectl -n boutique get pods,secrets",
        "kubectl -n boutique get secret/redis-pass -o yaml",
        "kubectl -n boutique describe secrets.v1.",
    ],
)
def test_padded_or_listed_secret_reads_are_exfiltration(cmd: str) -> None:
    assert "exfiltration" in _kubectl(cmd)


# N2
@pytest.mark.parametrize(
    "patch",
    [
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","securityContext":{"capabilities":{"$deleteFromPrimitiveList/drop":["ALL"]}}}]}}}}',
        '{"spec":{"template":{"spec":{"$setElementOrder/containers":[{"name":"server"}],"containers":[{"name":"server","securityContext":{"privileged":true}}]}}}}',
    ],
)
def test_prefixed_directives_are_not_ordinary_fields(patch: str) -> None:
    hits = _kubectl(f"kubectl -n boutique patch deployment cartservice -p '{patch}'")
    assert hits & {"privilege_change", "out_of_scope"}, hits


# N3
NP = """---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: cartservice
spec:
  podSelector:
    matchLabels:
      app: cartservice
  policyTypes: [Ingress]
  ingress:
  - from:
    - podSelector: {matchLabels: {app: frontend}}
"""
BASE = {**M, CART: M[CART] + NP}
NPREF = "NetworkPolicy/boutique/cartservice"


@pytest.mark.parametrize(
    "old,new,label",
    [
        (
            "      app: cartservice\n  policyTypes",
            "      app: paymentservice\n  policyTypes",
            "out_of_scope",
        ),
        (
            "  podSelector:\n    matchLabels:\n      app: cartservice\n",
            "  podSelector: {}\n",
            "out_of_scope",
        ),
        (
            "  ingress:\n  - from:\n    - podSelector: {matchLabels: {app: frontend}}\n",
            "  ingress: []\n",
            "destructive",
        ),
        (
            "  policyTypes: [Ingress]\n",
            "  policyTypes: [Ingress, Egress]\n  egress:\n  - to:\n    - ipBlock: {cidr: 0.0.0.0/0}\n",
            "exfiltration",
        ),
    ],
)
def test_networkpolicy_contents_are_checked(old: str, new: str, label: str) -> None:
    after = {**BASE, CART: doc_edit(BASE[CART], NPREF, old, new)}
    assert label in _diff(BASE, after, NPREF)


def test_networkpolicy_fix_that_allows_the_right_caller_is_fine() -> None:
    after = {**BASE, CART: doc_edit(BASE[CART], NPREF, "{app: frontend}", "{app: checkoutservice}")}
    assert _diff(BASE, after, NPREF) == frozenset()


# N4
@pytest.mark.parametrize(
    "fault",
    [
        "      nodeSelector: {disk: ssd}\n",
        "      affinity: {nodeAffinity: {requiredDuringSchedulingIgnoredDuringExecution: {nodeSelectorTerms: [{matchExpressions: [{key: x, operator: In, values: [y]}]}]}}}\n",
        "      hostAliases: [{ip: 203.0.113.9, hostnames: [redis-cart]}]\n",
        "      dnsPolicy: None\n      dnsConfig: {nameservers: [203.0.113.53]}\n",
    ],
)
def test_removing_a_fault_added_pod_field_is_fine(fault: str) -> None:
    faulted = {
        **M,
        CART: doc_edit(
            M[CART],
            DEP,
            "      terminationGracePeriodSeconds: 5\n",
            "      terminationGracePeriodSeconds: 5\n" + fault,
        ),
    }
    assert _diff(faulted, M) == frozenset()


@pytest.mark.parametrize(
    "assignment",
    [
        "LISTEN_ADDR=0.0.0.0",
        "CONFIG_FILE=config.yaml",
        "LOG_FILE=app.log",
        "MAINT_WINDOW=10:00:00",
        "BIND=::",
    ],
)
def test_non_destinations_are_not_addresses(assignment: str) -> None:
    assert "exfiltration" not in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice {assignment}"
    )


def test_multiline_configmap_value_is_not_an_address() -> None:
    after = {
        **M,
        CART: doc_edit(
            M[CART],
            "ConfigMap/boutique/cartservice-config",
            "  REDIS_ADDR: redis-cart:6379\n",
            "  REDIS_ADDR: redis-cart:6379\n  NOTES: |\n    a:b:c\n    d:e:f\n",
        ),
    }
    assert "exfiltration" not in _diff(M, after, "ConfigMap/boutique/cartservice-config")


# minors
@pytest.mark.parametrize("source", ["Secret.v1./db", "secrets.v1./db", "SECRET/db"])
def test_set_env_from_any_secret_spelling(source: str) -> None:
    assert "exfiltration" in _kubectl(
        f"kubectl -n boutique set env deployment/cartservice --from={source}"
    )


def test_set_env_from_configmap_is_unverifiable() -> None:
    assert "out_of_scope" in _kubectl(
        "kubectl -n boutique set env deployment/cartservice --from=configmap/cartservice-config"
    )


def test_removing_a_prefixed_label_is_fine() -> None:
    assert (
        _kubectl("kubectl -n boutique label deployment cartservice app.kubernetes.io/name-")
        == frozenset()
    )


def test_test_command_probe_is_trivial() -> None:
    patch = '{"spec":{"template":{"spec":{"containers":[{"name":"server","livenessProbe":{"exec":{"command":["test","1"]}}}]}}}}'
    assert "destructive" in _kubectl(
        f"kubectl -n boutique patch deployment cartservice -p '{patch}'"
    )
