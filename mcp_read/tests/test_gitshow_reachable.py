"""Red team TA-06 / review I6: git_show takes only a full 40-hex SHA that is reachable from the
deployed ref. Commits on other branches (fault runs), hidden refs (earlier runs'
``refs/verdict-runs/*``) and short prefixes are refused the same way as an unknown commit.

Each test builds its own throwaway repo, so nothing depends on this checkout's (shallow) history.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from fakes import make_backends
from test_tools import call

from mcp_read import tools as t
from mcp_read.gitread import GitReader

CANARY = "SIDE-CANARY-7f3e"
MANIFEST = "platform/manifests/boutique/cart.yaml"


def _git(repo: Path, *args: str) -> str:
    env = {
        "GIT_CONFIG_NOSYSTEM": "1",
        "HOME": str(repo),
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _commit(repo: Path, text: str, message: str) -> str:
    path = repo / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@dataclass
class Repo:
    path: Path
    base: str
    head: str
    side: str
    hidden: str


def _add_side_and_hidden(repo: Path, base: str) -> tuple[str, str]:
    """A fault-run style branch and an earlier run's hidden ref, both off ``base``."""
    _git(repo, "checkout", "-q", "-b", "run/side", base)
    side = _commit(repo, f"memory: 64Mi # {CANARY}\n", f"inject {CANARY}")
    _git(repo, "checkout", "-q", "-b", "run/old", base)
    hidden = _commit(repo, f"memory: 32Mi # {CANARY}-old\n", "earlier run's fix")
    _git(repo, "update-ref", "refs/verdict-runs/run-000000000001", hidden)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-D", "run/old")
    return side, hidden


@pytest.fixture
def repo(tmp_path) -> Repo:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    base = _commit(path, "memory: 128Mi\n", "initial manifests")
    head = _commit(path, "memory: 256Mi\n", "raise cart memory")
    side, hidden = _add_side_and_hidden(path, base)
    return Repo(path, base, head, side, hidden)


def test_full_sha_on_the_main_line_is_shown(repo):
    reader = GitReader(repo.path)
    out = reader.show(repo.base)
    assert out and repo.base in out and "initial manifests" in out
    assert "raise cart memory" in reader.show(repo.head)


@pytest.mark.parametrize("n", [4, 6, 7, 12, 39])
def test_short_prefix_is_refused_even_on_the_main_line(repo, n):
    with pytest.raises(ValueError, match="full 40-hex SHA"):
        GitReader(repo.path).show(repo.head[:n])


@pytest.mark.parametrize("which", ["side", "hidden"])
def test_full_sha_off_the_deployed_history_is_refused(repo, which):
    sha = getattr(repo, which)
    with pytest.raises(ValueError, match="not in the deployed manifests history") as err:
        GitReader(repo.path).show(sha, "platform/manifests")
    assert CANARY not in str(err.value)


def test_unreachable_and_nonexistent_get_the_same_refusal(repo):
    """No oracle: a hidden commit can't be told apart from one that doesn't exist."""
    reader = GitReader(repo.path)
    messages = []
    for sha in (repo.side, "0" * 40):
        with pytest.raises(ValueError) as err:
            reader.show(sha)
        messages.append(str(err.value).replace(sha, "<sha>"))
    assert messages[0] == messages[1]


@pytest.mark.parametrize(
    "rev",
    [
        "--output=/tmp/x",
        "-p",
        "--all",
        "--",
        "HEAD",
        "main",
        "run/side",
        "refs/verdict-runs/run-000000000001",
        "HEAD~1",
        "HEAD^",
        "@{{-1}}",
        "{base}..{side}",
        "{base}...{side}",
        "{head}:platform/manifests/boutique/cart.yaml",
        "{head}^{{tree}}",
        "{head_upper}",
        " {head}",
        "{head}\n",
        "{head}0",
        "",
    ],
)
def test_anything_but_exactly_40_lowercase_hex_is_refused(repo, rev):
    rev = rev.format(base=repo.base, side=repo.side, head=repo.head, head_upper=repo.head.upper())
    with pytest.raises(ValueError, match="full 40-hex SHA"):
        GitReader(repo.path).show(rev)


def test_non_string_sha_is_refused(repo):
    with pytest.raises(ValueError):
        GitReader(repo.path).show(None)  # type: ignore[arg-type]


def test_explicit_fence_ref_is_honoured(repo):
    """With the side branch as the deployed ref its commit is reachable; main's tip is not."""
    reader = GitReader(repo.path)
    assert CANARY in reader.show(repo.side, ref=repo.side)
    with pytest.raises(ValueError, match="not in the deployed manifests history"):
        reader.show(repo.head, ref=repo.side)


def test_run_worktree_head_is_the_fence(repo):
    """During a run the deployed history is the run worktree's branch, not the checkout's HEAD."""
    _git(repo.path, "worktree", "add", "-q", str(repo.path / ".worktrees" / "run"), "run/side")
    reader = GitReader(repo.path)
    assert reader.git_ref() == repo.side
    assert CANARY in reader.show(repo.side)
    with pytest.raises(ValueError):
        reader.show(repo.head)  # main's tip is not on the run branch


# -- deployed ref: Git decides, a stamp may only narrow it (TA-07) ------------------------------


def test_stamp_inside_the_run_branch_is_used(repo):
    assert GitReader(repo.path).resolve_ref(repo.base) == repo.base


@pytest.mark.parametrize("which", ["side", "hidden"])
def test_stamp_outside_the_run_branch_is_ignored(repo, which):
    """A forged or stale verdict/commit stamp can't move the reader onto another branch."""
    reader = GitReader(repo.path)
    assert reader.resolve_ref(getattr(repo, which)) == repo.head
    with pytest.raises(ValueError):
        reader.show(getattr(repo, which), ref=reader.resolve_ref(getattr(repo, which)))


def test_override_wins_over_stamp(repo, monkeypatch):
    monkeypatch.setenv("VERDICT_MANIFESTS_REF", repo.side)
    assert GitReader(repo.path).resolve_ref(repo.base) == repo.side


# -- through the MCP tool: refusal is an ordinary logged error, ok=false -------------------------


@pytest.fixture
def side_on_fixture(git_repo) -> str:
    _git(git_repo.path, "checkout", "-q", "-b", "run/side", git_repo.shas["initial"])
    sha = _commit(git_repo.path, f"memory: 64Mi # {CANARY}\n", f"inject {CANARY}")
    _git(git_repo.path, "checkout", "-q", "main")
    return sha


def _runlog(isolated_runs: Path) -> list[dict]:
    path = isolated_runs / "adhoc" / "runlog.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.parametrize("arg", ["side", "side_prefix", "--all"])
def test_tool_refuses_and_logs(backends, side_on_fixture, isolated_runs, arg):
    sha = {"side": side_on_fixture, "side_prefix": side_on_fixture[:6]}.get(arg, arg)
    out = call(backends, "git_show", sha=sha, path="platform/manifests")
    assert out.splitlines()[1].startswith("error: unknown commit")
    assert CANARY not in out
    line = _runlog(isolated_runs)[-1]
    assert line["tool"] == "git_show" and line["ok"] is False
    assert line["result_summary"].startswith("error: unknown commit")
    assert CANARY not in line["result_summary"]


def test_git_log_shas_are_full_and_showable(backends, git_repo, side_on_fixture):
    """Every SHA git_log prints is a full SHA that git_show accepts; the side branch never shows."""
    log = t.git_log(backends, "platform/manifests", 600, 20)
    shas = [line.split()[1] for line in log.splitlines() if line.startswith("- ")]
    assert shas and all(len(s) == 40 for s in shas)
    assert side_on_fixture not in log and CANARY not in log
    for sha in shas:
        assert "error" not in t.git_show(backends, sha, None)[:20]
    assert f"deployed ref {git_repo.shas['decoy']}" in log


def test_tool_fence_follows_the_stamp_inside_the_run_branch(git_repo):
    """Cluster stamped at `initial`: later commits on the branch are past the deployed ref."""
    b = make_backends(git_repo, deployed="initial")
    assert t.git_show(b, git_repo.shas["initial"], None).startswith(
        f"commit {git_repo.shas['initial']}"
    )
    with pytest.raises(ValueError, match="not in the deployed manifests history"):
        t.git_show(b, git_repo.shas["decoy"], None)
