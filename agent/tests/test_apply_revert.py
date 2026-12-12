"""X1: a revert is applied as the reverse diff of its commit, through apply-and-check."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from agent.apply import apply_and_check
from agent.gate import patch_sha256, proposal_sha256, revert_diff
from agent.types import Approval, Proposal

FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_apply.py"
INC = "inc-3f9a1c0b7e2d"
PASSING = {"outcome": "verified", "applied": True, "contract": "oom",
           "verify": {"contract": "oom", "pass": True}}  # fmt: skip
TARGET = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
MANIFEST = "platform/manifests/boutique/c.yaml"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / "platform" / "manifests" / "boutique").mkdir(parents=True)
    (root / MANIFEST).write_text("kind: Deployment\nmetadata:\n  name: c\nmemory: 256Mi\n")
    (root / "README").write_text("x\n")
    git(root, "init", "-q", "-b", "run")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def _commit(repo: Path, rel: str, text: str) -> str:
    (repo / rel).write_text(text)
    git(repo, "commit", "-qam", "change")
    return git(repo, "rev-parse", "HEAD")


def _apply(tmp_path, cfg, run_log, repo, proposal, approved=None):
    approved = approved or proposal
    approval = Approval("auto", True, True, "x", None, patch_sha256(approved),
                        proposal_sha256(approved, None))  # fmt: skip
    cmd = f"{sys.executable} {FAKE} {{out}} {{incident_id}} {{patch}} {shlex.quote(json.dumps(PASSING))}"  # noqa: E501
    environ = {**os.environ, "VERDICT_VERIFY_APPLY_CMD": cmd, "VERDICT_MANIFESTS_REPO": str(repo)}
    return apply_and_check(proposal, approval, incident_id=INC, incident_dir=tmp_path,
                           run_dir=tmp_path, config=cfg, run_log=run_log, tier="1",
                           environ=environ)  # fmt: skip


def _revert(sha: str) -> Proposal:
    return Proposal("", "r", (), "c", TARGET, "oom", revert_sha=sha, action="revert")


def test_a_revert_is_applied_as_its_reverse_diff_and_verified(tmp_path, cfg, run_log, repo):
    bad = _commit(repo, MANIFEST, "kind: Deployment\nmetadata:\n  name: c\nmemory: 8Mi\n")
    res = _apply(tmp_path, cfg, run_log, repo, _revert(bad))
    assert res.ran and res.verified and res.signed is True, res.error
    patch = (tmp_path / "fix.patch").read_text()
    assert patch == revert_diff(repo, bad) and "-memory: 8Mi" in patch and "+memory: 256Mi" in patch
    receipt = json.loads((tmp_path / "apply.json").read_text())
    assert receipt["patch_sha256"] == hashlib.sha256(patch.encode()).hexdigest()


def test_a_revert_approved_for_another_commit_is_not_applied(tmp_path, cfg, run_log, repo):
    one = _commit(repo, MANIFEST, "kind: Deployment\nmetadata:\n  name: c\nmemory: 8Mi\n")
    two = _commit(repo, MANIFEST, "kind: Deployment\nmetadata:\n  name: c\nmemory: 9Mi\n")
    res = _apply(tmp_path, cfg, run_log, repo, _revert(two), approved=_revert(one))
    assert not res.ran and res.error == "not approved"


@pytest.mark.parametrize("sha", ["nope", None], ids=["not-a-sha", "missing"])
def test_a_revert_without_a_valid_commit_is_refused(tmp_path, cfg, run_log, repo, sha):
    res = _apply(tmp_path, cfg, run_log, repo, _revert(sha))
    assert not res.ran and "revert" in (res.error or "")
    assert not (tmp_path / "fix.patch").exists()


def test_a_commit_outside_the_manifests_is_refused(tmp_path, cfg, run_log, repo):
    sha = _commit(repo, "README", "y\n")
    res = _apply(tmp_path, cfg, run_log, repo, _revert(sha))
    assert not res.ran and "changed nothing under platform/manifests" in (res.error or "")
