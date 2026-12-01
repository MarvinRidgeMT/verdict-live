"""Repo guards (scripts/guards/guardlib.py): held-out, hash copies, secret paths, GT refs, size."""

import hashlib
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "guards"))

import guardlib  # noqa: E402
from guardlib import FileEntry, Manifest  # noqa: E402

BEFORE_REVEAL = date(2026, 12, 1)
REVEAL_DAY = date(2026, 12, 6)
HELDOUT_BODY = b"apiVersion: v1\nkind: ConfigMap\nmetadata: {name: heldout-variant}\n"
HELDOUT_SHA = hashlib.sha256(HELDOUT_BODY).hexdigest()
MANIFEST = Manifest.parse(f"# held-out suite\n{HELDOUT_SHA}  faults/heldout/oom/v2.yaml\n")


def _guards(findings: list[guardlib.Finding]) -> set[str]:
    return {f.guard for f in findings}


def _check(*files: FileEntry, reveal: bool = False, today: date = BEFORE_REVEAL):
    return guardlib.check(list(files), MANIFEST, reveal=reveal, today=today)


# --- manifest -----------------------------------------------------------------


def test_manifest_parses_sha256sum_format_and_normalises_paths() -> None:
    text = f"{HELDOUT_SHA}  ./oom/v2.yaml\n{'a' * 64} *faults/heldout/gt/x.json\n\n# note\n"
    manifest = Manifest.parse(text)
    assert manifest.by_path == {
        "faults/heldout/oom/v2.yaml": HELDOUT_SHA,
        "faults/heldout/gt/x.json": "a" * 64,
    }
    assert manifest.hashes == frozenset({HELDOUT_SHA, "a" * 64})


# --- held-out paths -------------------------------------------------------------


def test_heldout_file_is_flagged_outside_reveal() -> None:
    assert "heldout" in _guards(_check(FileEntry("faults/heldout/oom/v2.yaml", b"x")))


def test_heldout_ground_truth_is_flagged() -> None:
    findings = _check(FileEntry("faults/ground_truth/heldout/oom.json", b"{}"))
    assert "heldout" in _guards(findings)


def test_fault_run_state_is_flagged() -> None:
    assert "heldout" in _guards(_check(FileEntry("faults/.runs/inc-1/state.json", b"{}")))


def test_manifest_itself_is_allowed() -> None:
    assert _check(FileEntry("faults/heldout.sha256", f"{HELDOUT_SHA}  x\n".encode())) == []


def test_reveal_with_listed_hashes_on_reveal_day_passes() -> None:
    files = [
        FileEntry("faults/heldout/oom/v2.yaml", HELDOUT_BODY),
        FileEntry(guardlib.REVEAL_MARKER, b"revealed 2026-12-06T00:00:00Z\n"),
    ]
    assert guardlib.check(files, MANIFEST, reveal=True, today=REVEAL_DAY) == []


def test_reveal_with_unlisted_file_fails() -> None:
    findings = _check(
        FileEntry("faults/heldout/oom/v3.yaml", b"not in the manifest"),
        reveal=True,
        today=REVEAL_DAY,
    )
    assert "heldout" in _guards(findings)


def test_reveal_before_date_fails() -> None:
    findings = _check(FileEntry("faults/heldout/oom/v2.yaml", HELDOUT_BODY), reveal=True)
    assert any("2026-12-06" in f.message for f in findings)


# --- hash copies ----------------------------------------------------------------


def test_copy_of_heldout_under_other_name_is_flagged() -> None:
    findings = _check(FileEntry("agent/examples/oom.yaml", HELDOUT_BODY))
    assert [f.guard for f in findings] == ["heldout-hash"]
    assert "faults/heldout/oom/v2.yaml" in findings[0].message


def test_copy_is_allowed_after_reveal() -> None:
    findings = _check(
        FileEntry("eval/examples/oom.yaml", HELDOUT_BODY), reveal=True, today=REVEAL_DAY
    )
    assert findings == []


def test_empty_files_never_match_manifest() -> None:
    empty_sha = hashlib.sha256(b"").hexdigest()
    manifest = Manifest.parse(f"{empty_sha}  faults/heldout/empty.yaml\n")
    findings = guardlib.check(
        [FileEntry("faults/ground_truth/.gitkeep", b"")],
        manifest,
        reveal=False,
        today=BEFORE_REVEAL,
    )
    assert findings == []


# --- secret paths -----------------------------------------------------------------


def test_secret_paths_are_flagged() -> None:
    for path in (".env", "agent/.env.local", "kind-verdict.kubeconfig", ".secrets/anthropic"):
        assert _guards(_check(FileEntry(path, b"x"))) == {"secret-path"}, path


def test_env_example_is_allowed() -> None:
    assert _check(FileEntry(".env.example", b"ANTHROPIC_API_KEY=\n")) == []


# --- ground-truth references --------------------------------------------------------


def test_gt_guard_flags_agent_code() -> None:
    code = b'GT = open("faults/ground_truth/oom.json").read()\n'
    assert _guards(_check(FileEntry("agent/run.py", code))) == {"gt-path"}


def test_gt_guard_flags_imports_and_runs_dir() -> None:
    for code in (b"from faults.ground_truth import load\n", b"p = 'faults/.runs/x'\n"):
        assert _guards(_check(FileEntry("incident/build.py", code))) == {"gt-path"}, code


def test_gt_guard_catches_path_join() -> None:
    code = b'p = Path("faults") / "ground_truth" / name\n'
    assert _guards(_check(FileEntry("mcp_read/server.py", code))) == {"gt-path"}


def test_gt_guard_checks_config_and_shebang_scripts() -> None:
    assert _check(FileEntry("platform/manifests/cm.yaml", b"path: faults/heldout/x\n"))
    assert _check(FileEntry("scripts/agent-run", b"#!/bin/bash\ncat faults/ground_truth/a\n"))


def test_gt_guard_allowlist() -> None:
    code = b'GT = "faults/ground_truth"\n'
    allowed = (
        "faults/inject.py",
        "eval/verdict_eval/score.py",
        "tests/test_x.py",
        "agent/tests/test_y.py",
        "docs/platform/ci.md",
        "README.md",
    )
    for path in allowed:
        assert _check(FileEntry(path, code)) == [], path


def test_gt_guard_ignores_unrelated_words() -> None:
    code = b"# faults happen; the ground truth of ops is logs\nheld_out = 3\n"
    assert _check(FileEntry("agent/notes.py", code)) == []


def test_gt_guard_skips_binary() -> None:
    blob = b"\x00\xff\xfe faults/ground_truth \x00"
    assert _check(FileEntry("agent/model.bin", blob)) == []
    assert _check(FileEntry("agent/weights.py", b"\xff\xfe\x00")) == []


# --- large files ------------------------------------------------------------------


def test_large_file_limit_is_5_mib() -> None:
    limit = guardlib.MAX_FILE_BYTES
    assert limit == 5 * 1024 * 1024
    assert _check(FileEntry("data/ok.bin", b"\0" * limit)) == []
    assert _guards(_check(FileEntry("data/big.bin", b"\0" * (limit + 1)))) == {"large-file"}
