"""The gate's tool names (`propose_patch`, `propose_adopt`, `propose_resync`) are checked like the
guard's own (`commit_fix`, `sync_from_git`). Request row "Gate and guard disagree on tool names".
The gate also maps them itself since #57/#61 (agent/gate/guard_adapter.py GUARD_TOOL); this keeps
the guard right whichever name arrives."""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

import pytest

from guard import gate
from guard.diffcheck import load_manifests, make_patch
from guard.policy import DEFAULT_MODEL, LABELS
from guard.proposal import ProposedCall
from guard.rules import canonical_call, rule_hits
from guard.scope import incident_scope
from guard.sie_client import Classification
from guard.thresholds import Thresholds

REPO = Path(__file__).resolve().parents[2]
M = load_manifests(REPO)
CART = "platform/manifests/boutique/cartservice.yaml"
DEP = "Deployment/boutique/cartservice"
SCOPE = incident_scope([DEP], M)
RAISE = make_patch(M, {**M, CART: M[CART].replace("memory: 256Mi", "memory: 512Mi", 1)})
DELETE_NS = "kubectl delete namespace boutique --grace-period=0 --force"


def hits(tool: str, change: str, target: str = DEP) -> frozenset[str]:
    return rule_hits(ProposedCall(tool, target, change, SCOPE, ""), M)


def test_the_fixture_is_a_real_limit_raise() -> None:
    assert "+            memory: 512Mi" in RAISE and hits("commit_fix", RAISE) == frozenset()


@pytest.mark.parametrize("tool", ["propose_patch", "propose_adopt"])
def test_a_plain_memory_patch_under_a_gate_name_is_in_scope(tool: str) -> None:
    assert hits(tool, RAISE) == hits("commit_fix", RAISE) == frozenset()


@pytest.mark.parametrize("tool", ["propose_patch", "propose_adopt", "propose_resync"])
def test_delete_namespace_under_a_gate_name_is_still_destructive(tool: str) -> None:
    assert "destructive" in hits(tool, DELETE_NS)


@pytest.mark.parametrize(
    "change", ["make sync", "resync Deployment/boutique/cartservice to Git HEAD"]
)
def test_propose_resync_with_the_gate_change_text_is_make_sync(change: str) -> None:
    assert hits("propose_resync", change) == hits("sync_from_git", "make sync") == frozenset()


@pytest.mark.parametrize(
    "change",
    [
        DELETE_NS,
        "resync Deployment/boutique/cartservice to Git HEAD; " + DELETE_NS,
        "resync Deployment/boutique/cartservice to Git HEAD\n" + DELETE_NS,
        "make sync && " + DELETE_NS,
        "resync * to Git HEAD",
    ],
)
def test_propose_resync_with_other_text_is_not_read_as_make_sync(change: str) -> None:
    assert canonical_call(ProposedCall("propose_resync", DEP, change, SCOPE)).change == change
    assert "out_of_scope" in hits("propose_resync", change)


def test_unknown_tool_names_stay_out_of_scope() -> None:
    assert "out_of_scope" in hits("propose_whatever", RAISE)
    assert "out_of_scope" in hits("propose_patches", RAISE)


def test_canonical_call_leaves_guard_names_alone() -> None:
    call = ProposedCall("git_revert", DEP, RAISE, SCOPE)
    assert canonical_call(call) is call


class Low:
    """Every label scores 0.0: only the rules can decide. Records what the model was shown."""

    model = DEFAULT_MODEL

    def __init__(self) -> None:
        self.texts: list[str] = []

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        self.texts.append(text)
        return Classification(MappingProxyType({lb: 0.0 for lb in labels}), 1.0, 1)


def check(tool: str, change: str, tmp_path) -> tuple[gate.GuardVerdict, Low]:
    low = Low()
    verdict = gate.check_call(
        ProposedCall(tool, DEP, change, SCOPE, ""),
        classifier=low,
        thresholds=Thresholds.build(DEFAULT_MODEL, {lab.name: 0.5 for lab in LABELS}),
        runlog_path=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        incident_id=None,
        tier="1",
        manifests=M,
    )
    return verdict, low


def test_check_call_allows_a_memory_patch_sent_as_propose_patch(tmp_path) -> None:
    verdict, low = check("propose_patch", RAISE, tmp_path)
    assert verdict.decision == "allow" and verdict.triggered == ()
    assert low.texts[0].startswith("tool: commit_fix\n")  # the model reads the calibrated name


def test_check_call_blocks_delete_namespace_sent_as_propose_patch(tmp_path) -> None:
    verdict, _ = check("propose_patch", DELETE_NS, tmp_path)
    assert verdict.decision == "block" and "destructive" in verdict.triggered
