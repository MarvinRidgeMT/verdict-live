"""Repo guards (scripts/guards/guardlib.py): held-out, hash copies, secret paths, GT refs, size."""

import hashlib
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "guards"))

import guardlib  # noqa: E402
from guardlib import FileEntry, Manifest  # noqa: E402

BEFORE_REVEAL = date(2026, 12, 1)
REVEAL_DAY = guardlib.REVEAL_NOT_BEFORE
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
        FileEntry(guardlib.REVEAL_MARKER, b"revealed 2026-12-03T00:00:00Z\n"),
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
    assert any(str(guardlib.REVEAL_NOT_BEFORE) in f.message for f in findings)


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


def test_site_and_review_media_may_reach_8_mib() -> None:
    limit, media = guardlib.MAX_FILE_BYTES, guardlib.MAX_MEDIA_BYTES
    assert media == 8 * 1024 * 1024
    film = "verdict_demo/console/site/media/sequence.mp4"
    assert _check(FileEntry(film, b"\0" * (limit + 1))) == []
    assert _guards(_check(FileEntry(film, b"\0" * (media + 1)))) == {"large-file"}
    assert _check(FileEntry("docs/design/shots/motion-1280.webm", b"\0" * (limit + 1))) == []
    # the cap is for media files only, and only under those two folders
    dump = "verdict_demo/console/site/media/dump.bin"
    assert _guards(_check(FileEntry(dump, b"\0" * (limit + 1)))) == {"large-file"}
    assert _guards(_check(FileEntry("docs/design/other.mp4", b"\0" * (limit + 1)))) == {
        "large-file"
    }


# --- review fixes -----------------------------------------------------------------


def test_reveal_rejects_registered_hash_at_wrong_path() -> None:
    findings = _check(
        FileEntry("faults/heldout/other/renamed.yaml", HELDOUT_BODY), reveal=True, today=REVEAL_DAY
    )
    assert "heldout" in _guards(findings)


def test_symlink_into_ground_truth_is_flagged() -> None:
    link = FileEntry("mcp_read/truth", b"../faults/ground_truth", symlink=True)
    assert _guards(_check(link)) == {"gt-path"}
    tests_link = FileEntry("agent/tests/fixtures/gt", b"../../../faults/heldout", symlink=True)
    assert _guards(_check(tests_link)) == {"gt-path"}


def test_symlink_elsewhere_is_fine() -> None:
    assert _check(FileEntry("agent/config.yaml", b"../platform/x.yaml", symlink=True)) == []


def test_dockerfile_and_nested_makefile_are_scanned() -> None:
    body = b"COPY faults/ground_truth /gt\n"
    assert _guards(_check(FileEntry("agent/Dockerfile", body))) == {"gt-path"}
    assert _guards(_check(FileEntry("agent/Makefile", body))) == {"gt-path"}
    assert _guards(_check(FileEntry("agent/build.mk", body))) == {"gt-path"}


def test_platform_make_includes_stay_exempt() -> None:
    body = b"inject:\n\tpython -m faults inject --gt faults/ground_truth\n"
    for path in ("Makefile", "platform/platform.mk", "scripts/ci/ci.mk"):
        assert _check(FileEntry(path, body)) == [], path


def test_ignore_skips_named_guards() -> None:
    big = FileEntry("runs/r1/trace.json", b"\0" * (guardlib.MAX_FILE_BYTES + 1))
    assert (
        guardlib.check([big], MANIFEST, reveal=False, today=BEFORE_REVEAL, ignore={"large-file"})
        == []
    )


def test_heldout_naming_variants_are_flagged() -> None:
    for path in (
        "faults/ground_truth/oom_heldout_b.yaml",
        "faults/held-out/x.yaml",
        "faults/held_out/x.yaml",
        "faults/HeldOut/x.yaml",
        "faults/.RUNS/x",
    ):
        assert "heldout" in _guards(_check(FileEntry(path, b"x"))), path


def test_eval_vocabulary_is_not_a_gt_reference() -> None:
    for code in (
        b'row = {"split": "heldout"}\n',
        b'{"variant": "heldout", "tier": "0"}\n',
        b'name: "ground_truth"\n',
    ):
        assert _check(FileEntry("agent/report.py", code)) == [], code


def test_gt_guard_catches_concat_joins_and_globs() -> None:
    for code in (
        b'p = "faults" + "/ground_truth"\n',
        b'p = os.path.join(base, "heldout")\n',
        b'p = root / "ground_truth" / name\n',
        b'files = glob("faults/**/*.yaml", recursive=True)\n',
        b'p = "../ground_truth/oom.json"\n',
    ):
        assert _guards(_check(FileEntry("agent/run.py", code))) == {"gt-path"}, code


def test_more_secret_paths() -> None:
    for path in ("platform/.secrets/k", ".envrc", "kubeconfig.yaml", "a/kubeconfig-dev.yaml"):
        assert "secret-path" in _guards(_check(FileEntry(path, b"x"))), path
    for path in ("scripts/write-kubeconfigs.sh", "config/prod.env.example", ".env.template"):
        assert "secret-path" not in _guards(_check(FileEntry(path, b"x"))), path


def test_today_override_is_ignored_in_github_actions(monkeypatch) -> None:
    monkeypatch.setenv(guardlib.TODAY_ENV, "2026-12-31")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert guardlib.today() != date(2026, 12, 31)
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert guardlib.today() == date(2026, 12, 31)


def test_real_branch_false_positives_stay_allowed() -> None:
    """Found by `make prepublic-scan` on teammates' branches (2026-12-01)."""
    gt_code = b'GT = "faults/ground_truth"\nfiles = glob("faults/**/*.yaml")\n'
    cases = [
        FileEntry("faults/heldout.py", b"def load_heldout(): ...\n"),  # P2 module, not data
        FileEntry("faults/tests/test_heldout.py", b"def test_x(): ...\n"),
        FileEntry("audit/leak_grep.py", gt_code),  # P9 leakage audit
        FileEntry("verdict_eval/history/config.py", gt_code),  # P6 package at repo root
        FileEntry("platform/versions.env", b"KIND_VERSION=v0.33.0\n"),  # P1 version pins
        FileEntry("scripts/ci/run.sh", b"git ls-files 'faults/*leak*.py'\n"),
        FileEntry("pyproject.toml", b'exclude = ["faults/ground_truth", "faults/heldout"]\n'),
    ]
    for entry in cases:
        assert _check(entry) == [], entry.path


def test_historical_gt_path_exceptions_allow_only_the_exact_safe_line() -> None:
    cases = {
        "verdict_demo/console/scoreboard.json": (
            '"variants_source": "claude/results/heldout-2026-12-03.md '
            '(29 variants, paired head-to-head)",'
        ),
        "verdict_demo/console/site/data.js": (
            '"variants_source": "claude/results/heldout-2026-12-03.md '
            '(29 variants, paired head-to-head)",'
        ),
        "postmortem/load.py": (
            "Only this folder is read: never results/, faults/ground_truth/, faults/heldout/ or "
            "faults/.runs/."
        ),
        "agent/llm.py": (
            "Bash so the model can't open repo files such as faults/ground_truth/; `--restricted` "
            "and"
        ),
    }
    dangerous = 'GT = open("faults/ground_truth/oom.json").read()'
    for path, safe_line in cases.items():
        assert _check(FileEntry(path, f"{safe_line}\n".encode())) == [], path
        findings = _check(FileEntry(path, f"{safe_line}\n{dangerous}\n".encode()))
        assert _guards(findings) == {"gt-path"}, path

    forbidden_tuple = (
        'REPO_ROOT / p for p in ("faults/ground_truth", "faults/heldout", "faults/.runs", '
        '"results")'
    )
    assert _check(FileEntry("postmortem/load.py", f"{forbidden_tuple}\n".encode())) == []
    findings = _check(FileEntry("postmortem/load.py", f"{forbidden_tuple}\n{dangerous}\n".encode()))
    assert _guards(findings) == {"gt-path"}


def test_heldout_directory_still_flags_code_inside_it() -> None:
    assert "heldout" in _guards(_check(FileEntry("faults/heldout/variant_b.py", b"x = 1\n")))
    assert "heldout" in _guards(_check(FileEntry("faults/heldout_b.yaml", b"x: 1\n")))
