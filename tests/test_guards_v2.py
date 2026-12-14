"""Held-out set v2 in the repo guards: its files stay blocked until its own reveal, whatever v1
did, and v2's reveal (`make reveal-heldout HELDOUT_SET=v2`) leaves v1 alone. Pure checks first,
then check.py and reveal_heldout.py against throwaway git repos."""

import hashlib
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

GUARDS = Path(__file__).resolve().parents[1] / "scripts" / "guards"
sys.path.insert(0, str(GUARDS))

import guardlib  # noqa: E402
from guardlib import FileEntry, Manifest  # noqa: E402

V2 = guardlib.SETS_BY_NAME["v2"]
V1_DAY = date(2026, 12, 13)  # v1 revealed, v2 not yet allowed
V2_DAY = V2.not_before
BODY = b"id: hx-0a0a0a\nfamily: oom\n"
BODY_SHA = hashlib.sha256(BODY).hexdigest()
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _manifests(v2_text: str = f"{BODY_SHA}  hx-0a0a0a.yaml\n") -> guardlib.Manifests:
    return {
        "v1": Manifest.empty(),
        "v2": Manifest.parse(v2_text, V2.prefix),
    }


def _check(*files: FileEntry, revealed=frozenset({"v1"}), today=V1_DAY, manifests=None):
    m = manifests if manifests is not None else _manifests()
    return guardlib.check(
        list(files),
        m["v1"],
        reveal="v1" in revealed,
        today=today,
        manifests=m,
        revealed=frozenset(revealed),
    )


# ---------------------------------------------------------------- pure guard logic


def test_set_of_assigns_v2_paths_and_keeps_everything_else_v1() -> None:
    assert guardlib.set_of("faults/heldout-v2/hx-0a0a0a.yaml").name == "v2"
    assert guardlib.set_of("faults/heldout-v2/ground_truth/hx-0a0a0a.yaml").name == "v2"
    assert guardlib.set_of("faults/ground_truth/heldout_v2.json").name == "v2"
    assert guardlib.set_of("faults/heldout/hx-08891d.yaml").name == "v1"
    assert guardlib.set_of("faults/.runs/run-1.json").name == "v1"


def test_manifest_parse_prefixes_relative_paths_with_the_set_dir() -> None:
    m = Manifest.parse(f"{BODY_SHA}  ground_truth/hx-0a0a0a.yaml\n", V2.prefix)
    assert m.by_path == {"faults/heldout-v2/ground_truth/hx-0a0a0a.yaml": BODY_SHA}


def test_v2_hash_file_is_not_itself_a_heldout_file() -> None:
    assert not guardlib.is_heldout_name("faults/heldout-v2.sha256")
    assert _check(FileEntry("faults/heldout-v2.sha256", b"# ALL x\n")) == []


def test_v2_private_file_blocked_although_v1_is_revealed() -> None:
    found = _check(FileEntry("faults/heldout-v2/hx-0a0a0a.yaml", BODY))
    assert [f.guard for f in found] == ["heldout"]
    assert "HELDOUT_SET=v2" in found[0].message


def test_v2_ground_truth_blocked_although_v1_is_revealed() -> None:
    found = _check(FileEntry("faults/heldout-v2/ground_truth/hx-0a0a0a.yaml", b"id: x\n"))
    assert [f.guard for f in found] == ["heldout"]


def test_copy_of_a_v2_file_under_another_name_is_caught_although_v1_is_revealed() -> None:
    found = _check(FileEntry("docs/notes.yaml", BODY))
    assert [f.guard for f in found] == ["heldout-hash"]
    assert "faults/heldout-v2/hx-0a0a0a.yaml" in found[0].message


def test_v1_files_stay_allowed_after_v1_reveal_with_v2_registered() -> None:
    v1_body = b"id: hx-111111\n"
    m = _manifests()
    m["v1"] = Manifest.parse(f"{hashlib.sha256(v1_body).hexdigest()}  hx-111111.yaml\n")
    found = _check(FileEntry("faults/heldout/hx-111111.yaml", v1_body), manifests=m)
    assert found == []


def test_v2_reveal_allows_registered_files_on_or_after_its_date() -> None:
    files = [FileEntry("faults/heldout-v2/hx-0a0a0a.yaml", BODY), FileEntry(V2.marker, b"r\n")]
    assert _check(*files, revealed={"v1", "v2"}, today=V2_DAY) == []


def test_v2_reveal_refused_before_its_date() -> None:
    found = _check(
        FileEntry("faults/heldout-v2/hx-0a0a0a.yaml", BODY), revealed={"v1", "v2"}, today=V1_DAY
    )
    assert [f.guard for f in found] == ["heldout"]
    assert str(V2.not_before) in found[0].message


def test_guard_refuses_an_unregistered_v2_file_after_v2_reveal() -> None:
    found = _check(
        FileEntry("faults/heldout-v2/hx-bbbbbb.yaml", b"other\n"),
        revealed={"v1", "v2"},
        today=V2_DAY,
    )
    assert [f.guard for f in found] == ["heldout"]
    assert V2.manifest_path in found[0].message


def test_default_call_without_set_arguments_still_blocks_v2() -> None:
    """Callers that only know v1 (old signature) never let a v2 file through."""
    found = guardlib.check(
        [FileEntry("faults/heldout-v2/hx-0a0a0a.yaml", BODY)],
        Manifest.empty(),
        reveal=True,
        today=V2_DAY,
    )
    assert [f.guard for f in found] == ["heldout"]


def test_load_manifests_reads_every_set(tmp_path: Path) -> None:
    (tmp_path / "faults").mkdir()
    (tmp_path / "faults" / "heldout-v2.sha256").write_text(f"{BODY_SHA}  hx-0a0a0a.yaml\n")
    m = guardlib.load_manifests(tmp_path)
    assert m["v1"].by_path == {}
    assert m["v2"].by_path == {"faults/heldout-v2/hx-0a0a0a.yaml": BODY_SHA}


def test_selected_set_reads_the_environment() -> None:
    assert guardlib.selected_set({}).name == "v1"
    assert guardlib.selected_set({"HELDOUT_SET": "v2"}).name == "v2"
    with pytest.raises(ValueError):
        guardlib.selected_set({"HELDOUT_SET": "v9"})


# ---------------------------------------------------------------- check.py and reveal_heldout.py


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = {**os.environ, **GIT_ENV}
    if date:
        env |= {"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date}
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    ).stdout


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GITHUB_ACTIONS", "VERDICT_REVEAL_HELDOUT", "HELDOUT_SET")
    }
    return {**base, **GIT_ENV, **(extra or {})}


def _guard(repo: Path, *args: str, today: str | None = None):
    extra = {"VERDICT_GUARD_TODAY": today} if today else {}
    return subprocess.run(
        [sys.executable, str(GUARDS / "check.py"), *args],
        cwd=repo,
        env=_env(extra),
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """v1 already revealed; v2 pre-registered (hash file committed), files on disk only."""
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".gitignore").write_text("faults/heldout/\nfaults/heldout-v2/\n")
    v1_body = b"id: hx-111111\n"
    v1_sha = hashlib.sha256(v1_body).hexdigest()
    files = {
        "faults/heldout.sha256": f"{v1_sha}  hx-111111.yaml\n",
        "faults/heldout/hx-111111.yaml": v1_body.decode(),
        "faults/heldout/REVEALED": "revealed\n",
        "faults/heldout-v2.sha256": (
            f"{BODY_SHA}  hx-0a0a0a.yaml\n# ALL {'0' * 64}\n# CODE {'1' * 64}\n"
        ),
    }
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        _git(tmp_path, "add", "-f", rel)
    _git(tmp_path, "commit", "-qm", "v1 revealed, v2 registered", date="2026-12-13T12:00:00Z")
    (tmp_path / "faults" / "heldout-v2").mkdir(parents=True)
    (tmp_path / "faults" / "heldout-v2" / "hx-0a0a0a.yaml").write_bytes(BODY)
    return tmp_path


def test_tree_and_history_clean_with_v2_private_on_disk_only(repo: Path) -> None:
    assert _guard(repo, "tree", today="2026-12-13").returncode == 0
    history = _guard(repo, "history")
    assert history.returncode == 0, history.stdout + history.stderr


def test_forced_v2_commit_fails_tree_and_history_and_precommit(repo: Path) -> None:
    pre = _guard(repo, "files", "faults/heldout-v2/hx-0a0a0a.yaml", today="2026-12-13")
    assert pre.returncode == 1 and "GUARD heldout" in pre.stdout
    _git(repo, "add", "-f", "faults/heldout-v2/hx-0a0a0a.yaml")
    _git(repo, "commit", "-qm", "oops", date="2026-12-14T12:00:00Z")
    tree = _guard(repo, "tree", today="2026-12-14")
    assert tree.returncode == 1 and "faults/heldout-v2/hx-0a0a0a.yaml" in tree.stdout
    history = _guard(repo, "history")
    assert history.returncode == 1 and "GUARD heldout faults/heldout-v2/" in history.stdout


def test_copy_of_v2_content_in_history_fails(repo: Path) -> None:
    (repo / "docs").mkdir()
    (repo / "docs" / "x.yaml").write_bytes(BODY)
    _git(repo, "add", "docs/x.yaml")
    _git(repo, "commit", "-qm", "notes", date="2026-12-14T12:00:00Z")
    history = _guard(repo, "history")
    assert history.returncode == 1 and "GUARD heldout-hash docs/x.yaml" in history.stdout


def _reveal(repo: Path, today: str, set_name: str | None = "v2"):
    stamp = f"{today}T12:00:00Z"
    extra = {"VERDICT_GUARD_TODAY": today, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
    if set_name:
        extra["HELDOUT_SET"] = set_name
    return subprocess.run(
        [sys.executable, str(GUARDS / "reveal_heldout.py")],
        cwd=repo,
        env=_env(extra),
        capture_output=True,
        text=True,
    )


def test_v2_reveal_refused_before_v2_date(repo: Path) -> None:
    result = _reveal(repo, "2026-12-16")
    assert result.returncode == 1
    assert f"not allowed before {V2.not_before}" in result.stderr


def test_v2_reveal_commits_only_v2_and_passes_history(repo: Path) -> None:
    result = _reveal(repo, V2.not_before.isoformat())
    assert result.returncode == 0, result.stdout + result.stderr
    shown = _git(repo, "show", "--name-only", "--format=%B", "HEAD")
    assert "Verdict-Reveal: heldout-v2" in shown
    assert "faults/heldout-v2/hx-0a0a0a.yaml" in shown
    assert V2.marker in shown
    assert "faults/heldout/" not in shown.replace("faults/heldout-v2/", "")
    history = _guard(repo, "history")
    assert history.returncode == 0, history.stdout + history.stderr


def test_v2_reveal_refuses_an_unregistered_v2_file(repo: Path) -> None:
    (repo / "faults" / "heldout-v2" / "hx-cccccc.yaml").write_text("x\n")
    result = _reveal(repo, V2.not_before.isoformat())
    assert result.returncode == 1
    assert "faults/heldout-v2/hx-cccccc.yaml is not in faults/heldout-v2.sha256" in result.stderr


def test_v2_reveal_refuses_a_changed_v2_file(repo: Path) -> None:
    (repo / "faults" / "heldout-v2" / "hx-0a0a0a.yaml").write_text("changed\n")
    result = _reveal(repo, V2.not_before.isoformat())
    assert result.returncode == 1 and "hash mismatch" in result.stderr


def test_unknown_set_is_refused(repo: Path) -> None:
    result = _reveal(repo, V2.not_before.isoformat(), set_name="v7")
    assert result.returncode == 1 and "v7" in result.stderr
