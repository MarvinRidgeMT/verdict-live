"""scripts/guards/check.py against a throwaway git repo: files, tree and history modes."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "scripts" / "guards" / "check.py"
HELDOUT_BODY = b"kind: ConfigMap\nmetadata: {name: variant-b}\n"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    out = subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)
    return out.stdout.decode()


def _commit(repo: Path, files: dict[str, bytes], message: str) -> None:
    for rel, data in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        _git(repo, "add", "-f", rel)
    _git(repo, "commit", "-qm", message)


def _run(repo: Path, *args: str, env: dict[str, str] | None = None):
    return subprocess.run(
        [sys.executable, str(CHECK), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    sha = hashlib.sha256(HELDOUT_BODY).hexdigest()
    _commit(
        tmp_path,
        {
            "README.md": b"hi\n",
            "faults/heldout.sha256": f"{sha}  faults/heldout/oom/b.yaml\n".encode(),
            "faults/ground_truth/.gitkeep": b"",
        },
        "init",
    )
    return tmp_path


@pytest.mark.parametrize("mode", [["tree"], ["history"], ["files", "README.md"]])
def test_clean_repo_passes(repo: Path, mode: list[str]) -> None:
    result = _run(repo, *mode)
    assert result.returncode == 0, result.stdout + result.stderr


def test_tree_mode_flags_tracked_heldout_file(repo: Path) -> None:
    _commit(repo, {"faults/heldout/oom/b.yaml": HELDOUT_BODY}, "oops")
    result = _run(repo, "tree")
    assert result.returncode == 1
    assert "GUARD heldout faults/heldout/oom/b.yaml" in result.stdout


def test_history_mode_flags_heldout_deleted_later(repo: Path) -> None:
    _commit(repo, {"agent/sample.yaml": HELDOUT_BODY}, "copy under another name")
    _git(repo, "rm", "-q", "agent/sample.yaml")
    _git(repo, "commit", "-qm", "remove it again")
    assert _run(repo, "tree").returncode == 0
    result = _run(repo, "history")
    assert result.returncode == 1
    assert "GUARD heldout-hash agent/sample.yaml@" in result.stdout


def test_files_mode_reveal_needs_env_var(repo: Path) -> None:
    for rel, data in {
        "faults/heldout/oom/b.yaml": HELDOUT_BODY,
        "faults/heldout/REVEALED": b"revealed\n",
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
    args = ["files", "faults/heldout/oom/b.yaml", "faults/heldout/REVEALED"]
    without_env = _run(repo, *args, env={"VERDICT_REVEAL_HELDOUT": ""})
    assert without_env.returncode == 1
    with_env = _run(
        repo, *args, env={"VERDICT_REVEAL_HELDOUT": "1", "VERDICT_GUARD_TODAY": "2026-12-06"}
    )
    assert with_env.returncode == 0, with_env.stdout


def test_history_mode_accepts_reveal_commit(repo: Path) -> None:
    _commit(
        repo,
        {"faults/heldout/oom/b.yaml": HELDOUT_BODY, "faults/heldout/REVEALED": b"revealed\n"},
        "chore: reveal held-out fault suite",
    )
    result = _run(repo, "history", env={"VERDICT_GUARD_TODAY": "2026-12-06"})
    assert result.returncode == 0, result.stdout
