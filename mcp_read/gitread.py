"""Read-only Git access to the manifests history, with a path denylist.

Ground truth, injector records, eval data and run folders must never be reachable, so every path
and every file in a commit goes through ``is_allowed``. ``show`` takes only a full 40-hex SHA
that is reachable from the deployed ref, so ``<rev>:<path>`` syntax, refs, ranges and short
prefixes can't reach files or commits outside the run branch's history (red team TA-06, I6).
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from mcp_read.timeutil import iso, parse_ts

# Allowlist first: the agent only needs the GitOps manifests (and the rest of platform/).
ALLOWED_PREFIXES = ("platform",)
# Denylist on top, as defence in depth (spec: faults/, .secrets/, verdict_eval/, data/, runs/,
# results/ and anything gitignored).
DENIED_PREFIXES = (
    "faults",
    ".secrets",
    "verdict_eval",
    "eval",
    "data",
    "runs",
    "results",
    ".worktrees",
    ".git",
)
MANIFESTS_DIR = "platform/manifests"
GIT_TIMEOUT_S = 15
GIT_MAX_BYTES = 4 * 1024 * 1024
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
# git_show input: exactly what git_log prints (%H). No prefixes, refs, ranges or options.
# Use .fullmatch: "$" would also accept a trailing newline.
FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
WITHHELD = "[message withheld: this commit also touches restricted paths]"
_REC = "\x1e"


class PathDenied(ValueError):
    """The path is outside what the read tools may show."""


class GitError(RuntimeError):
    pass


def normalize_path(path: str) -> str:
    """Normalize a repo-relative path, rejecting traversal, pathspec magic and globs."""
    if not isinstance(path, str):
        raise PathDenied("path must be a string")
    raw = path.strip().replace("\\", "/")
    if raw in ("", ".", "./"):
        return "."
    if raw.startswith(("/", ":", "~")) or any(ch in raw for ch in "*?[]%\x00\n"):
        raise PathDenied(f"path not allowed: {path!r}")
    norm = posixpath.normpath(raw)
    if norm == ".." or norm.startswith("../"):
        raise PathDenied(f"path escapes the repository: {path!r}")
    return norm


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _denied_prefix(norm: str) -> bool:
    """True unless the path is inside the allowlist (exact case, as Git stores it) and outside
    the denylist (any case, so FAULTS/ on a case-insensitive filesystem is still refused)."""
    return not _under(norm, ALLOWED_PREFIXES) or _under(norm.lower(), DENIED_PREFIXES)


def _run_bounded(cmd: list[str], env: dict[str, str]) -> tuple[int, str, str]:
    """Run git with a time limit and a stdout byte budget (a huge diff is refused, not read)."""
    timed_out = threading.Event()
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, env=env
        )
        stdout = proc.stdout
        assert stdout is not None

        def on_timeout() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(GIT_TIMEOUT_S, on_timeout)
        timer.start()
        out = bytearray()
        try:
            while chunk := stdout.read(65536):
                out.extend(chunk)
                if len(out) > GIT_MAX_BYTES:
                    raise GitError(
                        f"git output exceeds {GIT_MAX_BYTES} bytes; narrow the query (pass a path)"
                    )
            rc = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            stdout.close()
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(cmd, GIT_TIMEOUT_S)
        err.seek(0)
        return rc, out.decode("utf-8", errors="replace"), err.read(4096).decode(errors="replace")


@dataclass
class GitReader:
    repo_root: Path
    ref_override: str | None = None

    def _git(self, *args: str, check: bool = True) -> str:
        rc, out, err = self._git_rc(*args)
        if check and rc != 0:
            raise GitError(err.strip()[:300] or f"git {args[0]} failed")
        return out

    def _git_rc(self, *args: str) -> tuple[int, str, str]:
        env = {
            **os.environ,
            "GIT_PAGER": "cat",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            # File names from commits are passed back as pathspecs: never as globs or magic.
            "GIT_LITERAL_PATHSPECS": "1",
        }
        cmd = ["git", "-C", str(self.repo_root), "-c", "core.quotepath=off", "--no-pager", *args]
        return _run_bounded(cmd, env)

    # -- policy ------------------------------------------------------------------------------
    def ignored(self, paths: list[str]) -> set[str]:
        if not paths:
            return set()
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo_root),
                "-c",
                "core.quotepath=off",
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",  # NUL-delimited both ways: no C-quoting of odd names
            ],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            input="\0".join(paths) + "\0",
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
        if proc.returncode not in (0, 1):  # 0: some ignored, 1: none; anything else: fail closed
            raise GitError(f"git check-ignore failed: {proc.stderr.strip()[:200]}")
        return {name for name in proc.stdout.split("\0") if name}

    def check_path(self, path: str) -> str:
        """Return the normalized path or raise PathDenied."""
        norm = normalize_path(path)
        if norm == ".":
            raise PathDenied("the repository root is too broad; use platform/manifests")
        if _denied_prefix(norm) or self.ignored([norm]):
            raise PathDenied(f"path not available: {path!r}")
        return norm

    def allowed_files(self, files: list[str]) -> list[str]:
        """The subset of ``files`` the tools may show; anything odd is dropped, never raised."""
        candidates = []
        for f in files:
            try:
                if not _denied_prefix(normalize_path(f)):
                    candidates.append(f)
            except PathDenied:
                continue
        ignored = self.ignored(candidates)
        return [f for f in candidates if f not in ignored]

    # -- refs --------------------------------------------------------------------------------
    def commit_exists(self, sha: str) -> bool:
        if not _SHA_RE.match(sha or ""):
            return False
        out = self._git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False)
        return bool(out.strip())

    def is_ancestor(self, sha: str, ref: str) -> bool:
        """True only if ``sha`` is ``ref`` or one of its ancestors (fail closed on any error)."""
        if not FULL_SHA_RE.fullmatch(sha or "") or not FULL_SHA_RE.fullmatch(ref or ""):
            return False
        rc, _, _ = self._git_rc("merge-base", "--is-ancestor", sha, ref)
        return rc == 0

    def git_ref(self) -> str:
        """The run branch tip, from Git alone: explicit override, the run worktree's HEAD
        (P2's ``.worktrees/run``), then HEAD. Never from cluster annotations (TA-07)."""
        override = self.ref_override or os.environ.get("VERDICT_MANIFESTS_REF")
        if override:
            return self._git("rev-parse", "--verify", f"{override}^{{commit}}").strip()
        run_wt = self.repo_root / ".worktrees" / "run"
        if (run_wt / ".git").exists():
            proc = subprocess.run(
                ["git", "-C", str(run_wt), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_S,
            )
            if proc.returncode == 0 and FULL_SHA_RE.fullmatch(proc.stdout.strip()):
                return proc.stdout.strip()
        return self._git("rev-parse", "HEAD").strip()

    def resolve_ref(self, deployed_sha: str | None = None) -> str:
        """The commit the cluster runs: the deployed sha stamped by sync, but only if it lies in
        the Git-resolved run branch history (``git_ref``); otherwise that branch tip. A forged or
        stale stamp (another branch, an earlier run's ``refs/verdict-runs/*``) can't move the
        reader outside the run branch. An explicit override wins over any stamp."""
        base = self.git_ref()
        if self.ref_override or os.environ.get("VERDICT_MANIFESTS_REF"):
            return base
        if deployed_sha and self.commit_exists(deployed_sha):
            full = self._git("rev-parse", f"{deployed_sha}^{{commit}}").strip()
            if self.is_ancestor(full, base):
                return full
        return base

    # -- queries -----------------------------------------------------------------------------
    def log(
        self,
        path: str = MANIFESTS_DIR,
        since: datetime | None = None,
        limit: int = 20,
        ref: str | None = None,
    ) -> list[dict[str, Any]]:
        norm = self.check_path(path)
        args = [
            "log",
            ref or self.resolve_ref(),
            f"--max-count={max(1, int(limit))}",
            "--full-diff",
            "--name-only",
            "-z",  # file names NUL-separated and unquoted
            "--diff-merges=first-parent",
            f"--format={_REC}%H",  # only the sha here; messages may contain any byte but NUL
        ]
        if since is not None:
            args.append(f"--since={iso(since)}")
        out = self._git(*args, "--", norm)
        order: list[str] = []
        files_of: dict[str, list[str]] = {}
        for token in out.split("\0"):
            token = token.lstrip("\n")
            if token.startswith(_REC) and FULL_SHA_RE.fullmatch(token[1:]):
                order.append(token[1:])
                files_of[order[-1]] = []
            elif token and order:
                files_of[order[-1]].append(token)
        meta = self._commit_meta(order)
        commits = []
        for sha in order:
            ts, author, message = meta[sha]
            files = files_of[sha]
            allowed = self.allowed_files(files)
            commits.append(
                {
                    "sha": sha,
                    "ts": iso(parse_ts(ts)),
                    "author": author,
                    "message": message.strip() if len(allowed) == len(files) else WITHHELD,
                    "files": allowed,
                }
            )
        return commits

    def _commit_meta(self, shas: list[str]) -> dict[str, tuple[str, str, str]]:
        """sha -> (committer time, author, message), NUL-delimited so no byte in a message
        can break the parse."""
        if not shas:
            return {}
        out = self._git("log", "--no-walk=unsorted", "--format=%H%x00%cI%x00%an%x00%B%x00", *shas)
        parts = [p.lstrip("\n") for p in out.split("\0")]
        return {
            parts[i]: (parts[i + 1], parts[i + 2], parts[i + 3])
            for i in range(0, len(parts) - 3, 4)
        }

    def show(self, sha: str, path: str | None = None, ref: str | None = None) -> str | None:
        """Header + diff restricted to allowed files, or None if nothing is available.

        ``sha`` must be a full 40-hex SHA reachable from ``ref`` (default: ``resolve_ref()``),
        so commits on other branches, fault runs or earlier runs' refs are refused (TA-06).
        A commit that doesn't exist and one that isn't reachable get the same refusal."""
        if not isinstance(sha, str) or not FULL_SHA_RE.fullmatch(sha):
            raise ValueError(
                f"unknown commit: {str(sha)[:80]!r} (pass the full 40-hex SHA exactly as git_log "
                "prints it; prefixes, refs, ranges and options are refused)"
            )
        fence = ref or self.resolve_ref()
        if not self.commit_exists(sha) or not self.is_ancestor(sha, fence):
            raise ValueError(
                f"unknown commit: {sha} (not in the deployed manifests history; pass a SHA "
                "that git_log lists)"
            )
        files = [
            f
            for f in self._git(
                "show", "--diff-merges=first-parent", "--name-only", "-z", "--format=", sha
            ).split("\0")
            if f.strip("\n")
        ]
        allowed = self.allowed_files(files)
        if path is not None:
            norm = self.check_path(path)
            allowed = [f for f in allowed if f == norm or f.startswith(norm + "/")]
        if not allowed:
            return None
        header = self._git("show", "-s", "--format=commit %H%nAuthor: %an%nDate:   %cI%n%n%B", sha)
        if len(self.allowed_files(files)) != len(files):
            head_lines = header.split("\n\n", 1)[0]
            header = f"{head_lines}\n\n    {WITHHELD}\n"
        diff = self._git(
            "show",
            "--diff-merges=first-parent",
            "--no-ext-diff",
            "--no-textconv",
            "--format=",
            sha,
            "--",
            *allowed,
        )
        return header.rstrip() + "\n\n" + diff

    def manifest_objects(self, ref: str | None = None) -> list[dict[str, Any]]:
        """Kubernetes objects declared under platform/manifests at ``ref``."""
        ref = ref or self.resolve_ref()
        names = [
            n
            for n in self._git(
                "ls-tree", "-r", "-z", "--name-only", ref, "--", MANIFESTS_DIR
            ).split("\0")
            if n.endswith((".yaml", ".yml")) and not n.endswith("kustomization.yaml")
        ]
        objects = []
        for name in self.allowed_files(names):
            try:
                docs = yaml.safe_load_all(self._git("show", f"{ref}:{name}"))
                for doc in docs:
                    if (
                        isinstance(doc, dict)
                        and doc.get("kind")
                        and isinstance(doc.get("metadata"), dict)
                    ):
                        objects.append({**doc, "_file": name})
                    elif isinstance(doc, dict) and doc.get("kind") == "List":
                        objects.extend(
                            {**i, "_file": name}
                            for i in doc.get("items") or []
                            if isinstance(i, dict) and isinstance(i.get("metadata"), dict)
                        )
            except yaml.YAMLError:
                continue
        return objects
