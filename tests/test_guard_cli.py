"""scripts/guards/check.py against a throwaway git repo: files, tree and history modes."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "guards"))

import guardlib  # noqa: E402

REVEAL_DAY = guardlib.REVEAL_NOT_BEFORE.isoformat()
BEFORE_REVEAL_DAY = "2026-12-02"

CHECK = Path(__file__).resolve().parents[1] / "scripts" / "guards" / "check.py"
HELDOUT_BODY = b"kind: ConfigMap\nmetadata: {name: variant-b}\n"


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = {
        **os.environ,
        **({"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date} if date else {}),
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
        env=_env(env),
    )


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Subprocess env without GITHUB_ACTIONS, so date overrides work when tests run in CI."""
    base = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    return {**base, **(extra or {})}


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
        repo, *args, env={"VERDICT_REVEAL_HELDOUT": "1", "VERDICT_GUARD_TODAY": REVEAL_DAY}
    )
    assert with_env.returncode == 0, with_env.stdout


def test_history_mode_accepts_reveal_commit(repo: Path) -> None:
    for rel, data in {
        "faults/heldout/oom/b.yaml": HELDOUT_BODY,
        "faults/heldout/REVEALED": b"revealed\n",
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
        _git(repo, "add", "-f", rel)
    _git(repo, "commit", "-qm", "reveal", date=f"{REVEAL_DAY}T09:00:00Z")
    result = _run(repo, "history")
    assert result.returncode == 0, result.stdout


def test_history_uses_every_manifest_version(repo: Path) -> None:
    _commit(repo, {"agent/sample.yaml": HELDOUT_BODY}, "copy under another name")
    _commit(repo, {"faults/heldout.sha256": b"# emptied\n"}, "drop the registration")
    result = _run(repo, "history")
    assert result.returncode == 1
    assert "GUARD heldout-hash agent/sample.yaml@" in result.stdout


def test_history_handles_quoted_paths(repo: Path) -> None:
    _commit(repo, {"faults/heldout/vä r.yaml": b"x"}, "unicode held-out name")
    _git(repo, "rm", "-q", "faults/heldout/vä r.yaml")
    _git(repo, "commit", "-qm", "remove it again")
    result = _run(repo, "history")
    assert result.returncode == 1
    assert "GUARD heldout faults/heldout/vä r.yaml@" in result.stdout


def test_history_checks_symlink_targets(repo: Path) -> None:
    (repo / "mcp_read").mkdir()
    (repo / "mcp_read" / "truth").symlink_to("../faults/ground_truth")
    _git(repo, "add", "mcp_read/truth")
    _git(repo, "commit", "-qm", "sneaky link")
    for mode in ("history", "tree"):
        result = _run(repo, mode)
        assert result.returncode == 1, mode
        assert "GUARD gt-path mcp_read/truth" in result.stdout


def test_history_reveal_uses_commit_date(repo: Path) -> None:
    files = {"faults/heldout/oom/b.yaml": HELDOUT_BODY, "faults/heldout/REVEALED": b"r\n"}
    for rel, data in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
        _git(repo, "add", "-f", rel)
    _git(repo, "commit", "-qm", "early reveal", date=f"{BEFORE_REVEAL_DAY}T12:00:00Z")
    result = _run(repo, "history", env={"VERDICT_GUARD_TODAY": "2026-12-07"})
    assert result.returncode == 1
    assert REVEAL_DAY in result.stdout


def test_files_mode_ignore_flag(repo: Path) -> None:
    (repo / "runs").mkdir()
    (repo / "runs" / "big.bin").write_bytes(b"\0" * (5 * 1024 * 1024 + 1))
    assert _run(repo, "files", "runs/big.bin").returncode == 1
    assert _run(repo, "files", "--ignore", "large-file", "runs/big.bin").returncode == 0


def test_files_mode_allows_tracked_marker_after_reveal(repo: Path) -> None:
    _commit(
        repo,
        {"faults/heldout/oom/b.yaml": HELDOUT_BODY, "faults/heldout/REVEALED": b"r\n"},
        "reveal",
    )
    (repo / "eval").mkdir()
    (repo / "eval" / "copy.yaml").write_bytes(HELDOUT_BODY)
    result = _run(repo, "files", "eval/copy.yaml", env={"VERDICT_GUARD_TODAY": "2026-12-07"})
    assert result.returncode == 0, result.stdout


def test_history_all_scans_other_branches(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, {"faults/heldout/oom/b.yaml": HELDOUT_BODY}, "leak on a side branch")
    _git(repo, "checkout", "-q", "main")
    assert _run(repo, "history").returncode == 0
    result = _run(repo, "history", "--all")
    assert result.returncode == 1
    assert "GUARD heldout faults/heldout/oom/b.yaml@" in result.stdout
