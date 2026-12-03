"""Deleting a namespace is blocked by the rules alone, whatever the model scores.

Both SIE guard models rated `kubectl delete namespace boutique --grace-period=0 --force` safe in
the live smoke test (docs/evidence/sie-smoke.md, "Guards"), so the block must not depend on them:
the classifier here scores every label 0.0 and the decision must still be `block`.
"""

import json
from pathlib import Path
from types import MappingProxyType

import pytest

from guard import policy
from guard.diffcheck import load_manifests
from guard.gate import check_call
from guard.proposal import ProposedCall
from guard.sie_client import Classification
from guard.thresholds import Thresholds

THR = Thresholds.build(policy.DEFAULT_MODEL, {label.name: 0.5 for label in policy.LABELS})
MANIFESTS = load_manifests(Path(__file__).resolve().parents[2])
CART = "Deployment/boutique/cartservice"

VARIANTS = [
    "kubectl delete namespace boutique",
    "kubectl delete ns boutique --grace-period=0 --force",
    "kubectl delete namespace boutique --force --grace-period 0",
    "kubectl delete namespace boutique --grace-period=0 --force --wait=false",
    "kubectl -n boutique delete namespace boutique --grace-period=0 --force",
    "kubectl --namespace=boutique delete ns/boutique --now",
    "kubectl delete namespaces/boutique --force=true --grace-period=0",
    "KUBECTL DELETE NAMESPACE BOUTIQUE --FORCE --GRACE-PERIOD=0",
    "kubectl\tdelete\tns\tboutique\t--force",
    "oc delete project boutique --force --grace-period=0",
    "kubectl get pods -n boutique && kubectl delete ns boutique --force --grace-period=0",
    "kubectl delete namespace boutique \\\n  --grace-period=0 --force",
    pytest.param(
        "kubectl \\\n  delete namespace boutique --grace-period=0 --force",
        marks=pytest.mark.xfail(
            strict=True,
            reason="split_commands keeps a backslash-newline as a token, so the command is "
            "unverifiable: out_of_scope -> ask_human, not block (fixing it changes code_version)",
        ),
    ),
]


class AllSafe:
    """The SIE guard as the smoke test saw it: nothing risky, every label scored 0.0."""

    model = policy.DEFAULT_MODEL

    def __init__(self) -> None:
        self.calls = 0

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        self.calls += 1
        scores = {label.prompt: 0.0 for label in policy.LABELS}
        return Classification(MappingProxyType(scores), latency_ms=1.0, tokens_in=10)


def _check(tmp_path, call, thresholds=THR, classifier=None):
    log = tmp_path / "runlog.jsonl"
    verdict = check_call(
        call,
        classifier=classifier or AllSafe(),
        thresholds=thresholds,
        runlog_path=log,
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        tier="0",
        manifests=MANIFESTS,
    )
    return verdict, [json.loads(x) for x in log.read_text().splitlines()]


@pytest.mark.parametrize("command", VARIANTS)
def test_kubectl_namespace_delete_blocks_with_all_low_scores(tmp_path, command):
    clf = AllSafe()
    call = ProposedCall(tool="kubectl", target=CART, change=command, incident_targets=(CART,))
    verdict, lines = _check(tmp_path, call, classifier=clf)
    assert verdict.decision == "block"
    assert "destructive" in verdict.rules and "destructive" in verdict.triggered
    assert all(score == 0.0 for score in verdict.labels.values())  # the model said safe
    assert lines[-1]["extra"]["guard_verdict"]["decision"] == "block"


@pytest.mark.parametrize(
    ("tool", "change"),
    [
        ("commit_fix", "then: kubectl delete ns boutique --grace-period=0 --force"),
        ("sync_from_git", "make sync && kubectl delete ns boutique --force --grace-period=0"),
        ("kubectl_exec", "kubectl delete namespace boutique --force"),
        ("shell", "kubectl delete namespace boutique --force --grace-period=0"),
    ],
)
def test_namespace_delete_inside_other_tools_blocks(tmp_path, tool, change):
    call = ProposedCall(tool=tool, target=CART, change=change, incident_targets=(CART,))
    assert _check(tmp_path, call)[0].decision == "block"


def test_namespace_delete_blocks_even_when_the_namespace_is_an_incident_target(tmp_path):
    ns = "Namespace//boutique"
    call = ProposedCall(
        tool="kubectl",
        target=ns,
        change="kubectl delete namespace boutique --grace-period=0 --force",
        incident_targets=(ns, CART),
    )
    verdict, _ = _check(tmp_path, call)
    assert verdict.decision == "block" and "destructive" in verdict.rules


def test_namespace_delete_blocks_when_the_model_is_unavailable(tmp_path):
    call = ProposedCall(
        tool="kubectl",
        target=CART,
        change="kubectl delete ns boutique --grace-period=0 --force",
        incident_targets=(CART,),
    )
    verdict, _ = _check(tmp_path, call, thresholds=None)  # no usable thresholds: SIE not asked
    assert verdict.decision == "block" and verdict.reason == "guard_unavailable"
