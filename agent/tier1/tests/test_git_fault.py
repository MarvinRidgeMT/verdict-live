"""A fault committed to the deployed Git: Tier 1 reverts that commit, never a no-op resync.

The repo mirrors an eval run: the agent's checkout (`main`, the working tree) holds the healthy
manifest; the fault is a commit on the run branch the cluster deploys (`cluster.manifests_head`).
"""

import copy
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agent.gate import revert_diff
from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.fix import propose
from agent.tier1.investigate import AskHuman
from agent.tier1.llm_port import ScriptedLlm
from agent.tier1.observe import Lookup
from agent.tier1.settings import Tier1Settings
from agent.tier1.tests.factories import FIXTURES
from agent.types import Proposal

CART = "platform/manifests/boutique/cartservice.yaml"
OTHER = "platform/manifests/boutique/other.yaml"
TARGET = "Deployment/boutique/cartservice"
ALERT_AT = "2026-12-02T14:05:00Z"
BEFORE = "2026-12-02T14:00:00Z"
LATER = "2026-12-02T14:07:00Z"

ENV_CAUSE = Candidate(
    cause_label="missing_env_var",
    target=TARGET,
    service="cartservice",
    supporting=frozenset({"ev-000000000001"}),
    contradicting=frozenset(),
)
MEM_CAUSE = replace(ENV_CAUSE, cause_label="memory_limit_too_low")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _docs(repo: Path) -> list:
    return list(yaml.safe_load_all((repo / CART).read_text()))


def _deployment(docs: list) -> dict:
    return next(d for d in docs if d and d.get("kind") == "Deployment")


def _write(repo: Path, docs: list) -> None:
    (repo / CART).write_text(yaml.safe_dump_all(docs, sort_keys=False))


def drop_env(dep: dict) -> None:
    dep["spec"]["template"]["spec"]["containers"][0]["env"] = []


def shrink_memory(dep: dict) -> None:
    dep["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "8Mi"


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / "platform" / "manifests" / "boutique").mkdir(parents=True)
    shutil.copy(FIXTURES / "manifests" / "cartservice.yaml", root / CART)
    _write(root, _docs(root))  # normalise the YAML once, so commits differ only by the fault
    (root / OTHER).write_text("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: other\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", "run")
    return root


def commit(repo: Path, *mutations, other: bool = False, msg: str = "change") -> str:
    docs = _docs(repo)
    for m in mutations:
        m(_deployment(docs))
    _write(repo, docs)
    if other:
        (repo / OTHER).write_text((repo / OTHER).read_text() + "data:\n  k: v\n")
    git(repo, "commit", "-qam", msg)
    return git(repo, "rev-parse", "HEAD")


def deploy(repo: Path) -> tuple[str, dict]:
    """The run branch's HEAD is what the cluster runs; the agent's checkout goes back to main."""
    head = git(repo, "rev-parse", "HEAD")
    live = copy.deepcopy(_deployment(_docs(repo)))
    git(repo, "checkout", "-q", "main")
    return head, live


class Tel:
    def __init__(self, live: dict):
        self.live = live

    def get_object(self, kind, name, namespace):
        return Lookup("ok", self.live)


def incident(head: str, commits: list[tuple[str, str]]) -> dict:
    return {
        "window": {"start": "2026-12-02T13:00:00Z", "end": "2026-12-02T14:10:00Z"},
        "alerts": [{"status": "firing", "starts_at": ALERT_AT}],
        "cluster": {"manifests_head": head},
        "recent_commits": [
            {"sha": sha, "ts": ts, "author": "x", "message": "m", "files": [CART]}
            for sha, ts in commits
        ],
    }


def run(ctx, repo, cause, inc, live):
    llm = ScriptedLlm([])
    out = propose(
        replace(ctx, incident=inc),
        llm,
        Tier1Clock(Tier1Settings(), now=lambda: 0.0),
        cause,
        repo,
        (),
        telemetry=Tel(live),
    )
    assert llm.calls == []  # decided in code, no model call
    return out


def test_fault_in_the_deployed_commit_is_reverted_not_resynced(ctx, repo):
    sha = commit(repo, drop_env, msg="tidy env")
    head, live = deploy(repo)
    out = run(ctx, repo, ENV_CAUSE, incident(head, [(sha, BEFORE)]), live)
    assert isinstance(out, Proposal) and out.action == "revert" and out.revert_sha == sha
    assert out.diff == "" and out.verify_contract == "crashloop_env"
    assert out.target == {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
    assert sha[:12] in out.rationale and "env" in out.rationale


def test_the_revert_diff_restores_the_healthy_object_on_the_run_branch(ctx, repo):
    sha = commit(repo, drop_env)
    head, live = deploy(repo)
    out = run(ctx, repo, ENV_CAUSE, incident(head, [(sha, BEFORE)]), live)
    healthy = _deployment(_docs(repo))  # main: before the fault
    git(repo, "checkout", "-q", "run")
    patch = revert_diff(repo, out.revert_sha)
    subprocess.run(["git", "-C", str(repo), "apply", "-"], input=patch, text=True, check=True)
    assert _deployment(_docs(repo)) == healthy


def test_live_drifted_from_the_deployed_commit_is_still_a_resync(ctx, repo):
    sha = commit(repo, shrink_memory)  # deployed fault elsewhere; live also lost its env
    head, live = deploy(repo)
    drop_env(live)
    out = run(ctx, repo, ENV_CAUSE, incident(head, [(sha, BEFORE)]), live)
    assert isinstance(out, Proposal) and out.action == "resync"


@pytest.mark.parametrize(
    "build,why",
    [
        (lambda r: [(commit(r, drop_env, other=True), BEFORE)], "other files"),
        (lambda r: [(commit(r, drop_env, shrink_memory), BEFORE)], "also changed"),
        (lambda r: [(commit(r, drop_env), LATER)], "changed_after_alert"),
        (lambda r: (commit(r, drop_env), [])[1], "no window commit"),  # fault, unlisted
    ],
    ids=["two-files", "two-fields", "after-alert", "not-in-window"],
)
def test_no_safe_revert_asks_a_human_instead_of_a_no_op_resync(ctx, repo, build, why):
    commits = build(repo)
    head, live = deploy(repo)
    out = run(ctx, repo, ENV_CAUSE, incident(head, commits), live)
    assert isinstance(out, AskHuman) and out.reason == "fault_in_git" and why in out.detail


def test_two_commits_on_the_field_ask_a_human(ctx, repo):
    def one_env(dep):
        dep["spec"]["template"]["spec"]["containers"][0]["env"] = [{"name": "A", "value": "1"}]

    first = commit(repo, one_env)
    second = commit(repo, drop_env)
    head, live = deploy(repo)
    out = run(ctx, repo, ENV_CAUSE, incident(head, [(second, BEFORE), (first, BEFORE)]), live)
    assert isinstance(out, AskHuman) and "multiple_commits" in out.detail


def test_a_commit_the_cluster_does_not_run_is_never_reverted(ctx, repo):
    git(repo, "checkout", "-q", "main")
    stray = commit(repo, drop_env, msg="not deployed")  # on main, not on the run branch
    git(repo, "checkout", "-q", "run")
    sha = commit(repo, drop_env)
    head, live = deploy(repo)
    git(repo, "reset", "-q", "--hard", "HEAD~1")  # the agent's checkout: healthy again
    out = run(ctx, repo, ENV_CAUSE, incident(head, [(stray, BEFORE), (sha, BEFORE)]), live)
    assert isinstance(out, Proposal) and out.revert_sha == sha


def test_memory_fault_in_git_is_reverted_too(ctx, repo):
    sha = commit(repo, shrink_memory)
    head, live = deploy(repo)
    out = run(ctx, repo, MEM_CAUSE, incident(head, [(sha, BEFORE)]), live)
    assert isinstance(out, Proposal) and out.action == "revert" and out.verify_contract == "oom"


def test_unknown_deployed_commit_keeps_the_old_resync(ctx, repo):
    commit(repo, drop_env)
    _, live = deploy(repo)
    inc = incident("0" * 40, [])  # not in this repo
    out = run(ctx, repo, ENV_CAUSE, inc, live)
    assert isinstance(out, Proposal) and out.action == "resync"
