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

from agent.gate import gate
from agent.gate import proposal as prop
from agent.gate import reasons as R
from agent.gate.rules import Scope
from agent.gate.testkit import CART, EV, INC, RAISE_CART_MEMORY, git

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
