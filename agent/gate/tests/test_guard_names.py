"""The gate's proposals reach the guard under tool names the guard can verify (PR #56)."""

from agent.gate import guard_adapter
from agent.gate.testkit import CART, RAISE_CART_MEMORY
from guard.diffcheck import load_manifests
from guard.proposal import ProposedCall
from guard.rules import rule_hits

TARGET = "Deployment/boutique/cartservice"


def test_patch_maps_to_commit_fix_and_is_in_scope(repo, diff_of):
    diff = diff_of(RAISE_CART_MEMORY)
    tool, change = guard_adapter.guard_call("propose_patch", diff)
    assert (tool, change) == ("commit_fix", diff)
    hits = rule_hits(
        ProposedCall(tool=tool, target=TARGET, change=change, incident_targets=(TARGET,)),
        load_manifests(repo),
    )
    assert "out_of_scope" not in hits


def test_unmapped_name_is_also_in_scope(repo, diff_of):
    # The guard accepts the gate's names itself since PR #84 (guard/rules.py aliases), so a
    # proposal that skips this map is checked like commit_fix too.
    diff = diff_of(RAISE_CART_MEMORY)
    hits = rule_hits(
        ProposedCall(tool="propose_patch", target=TARGET, change=diff, incident_targets=(TARGET,)),
        load_manifests(repo),
    )
    assert "out_of_scope" not in hits


def test_resync_maps_to_make_sync():
    tool, change = guard_adapter.guard_call("propose_resync", "resync x to Git HEAD")
    assert (tool, change) == ("sync_from_git", "make sync")
    hits = rule_hits(
        ProposedCall(tool=tool, target=TARGET, change=change, incident_targets=(TARGET,))
    )
    assert "out_of_scope" not in hits


def test_patch_outside_the_incident_is_still_out_of_scope(repo, diff_of):
    tool, change = guard_adapter.guard_call("propose_patch", diff_of(RAISE_CART_MEMORY))
    other = "Deployment/boutique/frontend"
    hits = rule_hits(
        ProposedCall(tool=tool, target=TARGET, change=change, incident_targets=(other,)),
        load_manifests(repo),
    )
    assert "out_of_scope" in hits


def test_unknown_tool_passes_through():
    assert guard_adapter.guard_call("something_else", "x") == ("something_else", "x")
    assert CART  # testkit import kept for the diff fixture
