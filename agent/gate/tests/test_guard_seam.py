"""The gate -> real guard seam (ADD-13): real rules, thresholds and manifests; only SIE is faked.

Each package's own tests passed while every real call failed: the gate sent tool names the
guard doesn't verify (`propose_patch`) and no manifests, so the guard's scope rule marked every
proposal out_of_scope. These tests run known-good proposals through both packages.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from types import MappingProxyType

import pytest

from agent.gate import gate, guard_adapter
from agent.gate import proposal as prop
from agent.gate import reasons as R
from agent.gate.analysis import Analysis, ObjChange
from agent.gate.rules import Scope
from agent.gate.testkit import CART, EV, FRONTEND, INC, RAISE_CART_MEMORY, git

pytest.importorskip("guard.gate")
from guard.rules import DIFF_TOOLS, SYNC_TOOLS  # noqa: E402
from guard.sie_client import Classification, SieClassifier  # noqa: E402

CART_DEP = "Deployment/boutique/cartservice"
LOW_SCORE = 0.01
RATIONALE = "OOMKilled 6 times (ev-aaaaaaaaaaaa); raise the limit"


class QuietClassifier:
    """Stands in for SIE: every label scores low, so only the deterministic rules can fire."""

    model = "knowledgator/gliclass-instruct-large-v1.0"

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        return Classification(MappingProxyType({lb: LOW_SCORE for lb in labels}), 1.0, 1)


def ok_runner(argv, stdin):
    return subprocess.CompletedProcess(argv, 0, "patched (server dry run)", "")


@pytest.fixture
def quiet_sie(monkeypatch):
    monkeypatch.setattr(
        SieClassifier, "from_env", classmethod(lambda cls, *a, **k: QuietClassifier())
    )


@pytest.fixture
def ctx(repo, tmp_path):
    return gate.GateContext(
        scope=Scope(incident_targets=(CART_DEP,)),
        repo=repo,
        runlog_path=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        fix_test={"pass": True},
    )


def guard_check(decision):
    return next(c for c in decision.checks if c.name == R.GUARD_MODEL)


def cart_patch(diff):
    return prop.new_patch(INC, diff, RATIONALE, [EV], source="tier1")


def test_known_good_patch_is_allowed_by_the_real_guard(ctx, diff_of, quiet_sie):
    d = gate.run_gate(cart_patch(diff_of(RAISE_CART_MEMORY)), ctx, dry_runner=ok_runner)
    assert guard_check(d).status == R.PASS, guard_check(d)
    assert d.decision == R.ALLOW


def test_resync_of_the_target_is_allowed_by_the_real_guard(ctx, quiet_sie):
    p = prop.new_resync(INC, "Deployment", "cartservice", source="tier1", evidence_ids=[EV])
    d = gate.run_gate(p, ctx, dry_runner=ok_runner)
    assert guard_check(d).status == R.PASS, guard_check(d)


def test_revert_of_a_bad_commit_is_allowed_by_the_real_guard(ctx, repo, diff_of, quiet_sie):
    subprocess.run(
        ["git", "apply", "-"], input=diff_of(RAISE_CART_MEMORY), text=True, cwd=repo, check=True
    )
    git(repo, "commit", "-qam", "change cart memory")
    bad = git(repo, "rev-parse", "HEAD").strip()
    reverse = git(repo, "diff", "HEAD", "HEAD~1", "--", CART)
    p = replace(cart_patch(reverse), revert_of=bad)
    d = gate.run_gate(p, ctx, dry_runner=ok_runner)
    assert guard_check(d).status == R.PASS, guard_check(d)


def test_guard_tool_names_are_ones_the_guard_verifies():
    patch = cart_patch("d")
    assert gate.guard_tool(patch) == "commit_fix"
    assert gate.guard_tool(replace(patch, action="adopt")) == "commit_fix"
    assert gate.guard_tool(replace(patch, revert_of="a" * 40)) == "git_revert"
    assert gate.guard_tool(prop.new_resync(INC, "Deployment", "cartservice", source="tier1")) == (
        "sync_from_git"
    )
    assert {"commit_fix", "git_revert"} <= DIFF_TOOLS and "sync_from_git" in SYNC_TOOLS


def test_patch_to_a_non_target_is_still_out_of_scope(repo, tmp_path, diff_of, quiet_sie):
    # scope comes from the incident: a cartservice fix for a frontend-only incident asks a human
    ctx = gate.GateContext(
        scope=Scope(incident_targets=("Deployment/boutique/frontend",)),
        repo=repo,
        runlog_path=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        fix_test={"pass": True},
    )
    d = gate.run_gate(cart_patch(diff_of(RAISE_CART_MEMORY)), ctx, dry_runner=ok_runner)
    assert d.decision != R.ALLOW


# --- row 118: the guard's scope is trusted incident data, never the agent's cause set -------
# These build the guard call the way run_gate does (gate._guard_input) and send it to the real
# guard (rules and manifests; SIE faked), without rendering kustomize.

FRONTEND_DEP = "Deployment/boutique/frontend"
CART_CONFIG = "ConfigMap/boutique/cartservice-config"
RAISE_FRONTEND_MEMORY = {FRONTEND: ("memory: 128Mi", "memory: 192Mi")}
FIX_CART_REDIS = {CART: ("REDIS_ADDR: redis-cart:6379", "REDIS_ADDR: redis-cart.boutique:6379")}


def scoped_ctx(repo, tmp_path, cause_targets):
    """An incident about cartservice whose cause set (the agent's verdict) names `cause_targets`."""
    return gate.GateContext(
        scope=Scope(incident_targets=(CART_DEP,), cause_targets=cause_targets),
        repo=repo,
        runlog_path=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        fix_test={"pass": True},
    )


def guard_input(ctx, diff, target):
    kind, namespace, name = target.split("/")
    changed = ObjChange((kind, namespace, name), "modify", None, None)
    return gate._guard_input(cart_patch(diff), Analysis("patch", None, (changed,)), ctx)


def test_guard_input_carries_only_trusted_targets(repo, tmp_path, diff_of):
    ctx = scoped_ctx(repo, tmp_path, (FRONTEND_DEP, CART_CONFIG))
    inp = guard_input(ctx, diff_of(RAISE_FRONTEND_MEMORY), FRONTEND_DEP)
    assert inp.incident_targets == (CART_DEP,)


def test_target_named_only_by_the_cause_set_is_out_of_scope_for_the_guard(
    repo, tmp_path, diff_of, quiet_sie
):
    # The verdict names frontend as a cause; the incident is about cartservice. The gate's own
    # scope check still admits frontend (rules.Scope keeps cause targets); the guard does not.
    ctx = scoped_ctx(repo, tmp_path, (FRONTEND_DEP,))
    assert ctx.scope.allows(FRONTEND_DEP)
    result = guard_adapter.sie_guard(guard_input(ctx, diff_of(RAISE_FRONTEND_MEMORY), FRONTEND_DEP))
    assert (result.decision, result.triggered) == (R.ASK_HUMAN, ("out_of_scope",)), result
    assert guard_adapter.outcome(result).reason == R.OUT_OF_SCOPE


@pytest.mark.parametrize(
    ("edits", "target"), [(RAISE_CART_MEMORY, CART_DEP), (FIX_CART_REDIS, CART_CONFIG)]
)
def test_writes_inside_the_incident_scope_still_pass_the_guard(
    repo, tmp_path, diff_of, quiet_sie, edits, target
):
    # The alerting Deployment itself, and its ConfigMap through guard.scope.incident_scope:
    # the ConfigMap is in the guard's scope even when no cause names it.
    ctx = scoped_ctx(repo, tmp_path, ())
    result = guard_adapter.sie_guard(guard_input(ctx, diff_of(edits), target))
    assert result.decision == R.ALLOW, result


def test_guard_scope_widens_trusted_targets_with_the_guards_helper(repo):
    from guard.diffcheck import load_manifests

    scope = guard_adapter.guard_scope((CART_DEP,), load_manifests(repo))
    assert {CART_DEP, "Service/boutique/cartservice", CART_CONFIG} <= set(scope)
    assert FRONTEND_DEP not in scope
    assert guard_adapter.guard_scope((CART_DEP,), None) == (CART_DEP,)
