"""Git plumbing for the throwaway run worktree.

Injections happen on branch `run/<run_id>`, checked out at `.worktrees/run`, so they never touch
anyone's working branch. `clear` keeps the run's final commit under the hidden ref
`refs/verdict-runs/<run_id>`, which doesn't show up as a branch, and then deletes the branch.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from faults.authors import Author


class GitError(RuntimeError):
    pass


class Git:
    def __init__(self, repo: Path):
        self.repo = Path(repo)

    def run(self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
            timeout=60,
        )
        if proc.returncode != 0:
            raise GitError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()}")
        return proc.stdout.strip()

    def head(self, cwd: Path | None = None) -> str:
        return self.run("rev-parse", "HEAD", cwd=cwd)

    def commit_time(self, sha: str) -> datetime:
        return datetime.fromisoformat(self.run("show", "-s", "--format=%cI", sha))

    def is_clean(self) -> bool:
        return self.run("status", "--porcelain", "--untracked-files=no") == ""

    def prepare_worktree(self, path: Path, branch: str, base: str) -> Path:
        path = Path(path)
        if path.exists():
            self.run("worktree", "remove", "--force", str(path))
        self.run("worktree", "prune")
        self.run("worktree", "add", "-B", branch, str(path), base)
        return path

    def remove_worktree(self, path: Path, branch: str) -> None:
        if Path(path).exists():
            self.run("worktree", "remove", "--force", str(path))
        self.run("worktree", "prune")
        if self.run("branch", "--list", branch):
            self.run("branch", "-D", branch)

    def commit_all(
        self, worktree: Path, message: str, author: Author, author_date: str, commit_date: str
    ) -> str:
        self.run("add", "-A", cwd=worktree)
        env = {
            "GIT_AUTHOR_NAME": author.name,
            "GIT_AUTHOR_EMAIL": author.email,
            "GIT_COMMITTER_NAME": author.name,
            "GIT_COMMITTER_EMAIL": author.email,
            "GIT_AUTHOR_DATE": author_date,
            "GIT_COMMITTER_DATE": commit_date,
        }
        self.run("commit", "-q", "--no-verify", "-m", message, cwd=worktree, env=env)
        return self.head(cwd=worktree)

    def keep_ref(self, name: str, sha: str) -> None:
        self.run("update-ref", name, sha)

    def reset_hard(self, worktree: Path, sha: str) -> None:
        self.run("reset", "-q", "--hard", sha, cwd=worktree)
