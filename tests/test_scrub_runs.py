"""scripts/ci/scrub_runs.py: strip secrets from runs/ before CI uploads it as an artifact."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))

import scrub_runs  # noqa: E402

FAKE_KEY = "sk-ant-" + "api03-" + "Z" * 40
# Fakes are assembled at runtime so gitleaks (rightly) never sees a key-shaped literal here.
FAKE_BEARER = "eyJhbGciOi" + "JSUzI1NiJ9." + "a" * 40
FAKE_SIE = "abc" + "def0123456789abcdef"


def test_redacts_keys_tokens_and_key_data() -> None:
    text = (
        f"ANTHROPIC_API_KEY={FAKE_KEY}\n"
        f"    token: {FAKE_BEARER}\n"
        f"Authorization: Bearer {FAKE_BEARER}\n"
        f"    client-key-data: {'Q' * 60}\n"
        f'SIE_API_KEY: "{FAKE_SIE}"\n'
        "pod oom-kill reason=OOMKilled\n"
    )
    out = scrub_runs.redact(text)
    for secret in (FAKE_KEY, FAKE_BEARER, "Q" * 60, FAKE_SIE):
        assert secret not in out
    assert "pod oom-kill reason=OOMKilled" in out
    assert out.count(scrub_runs.REDACTED) == 5


def test_scrub_tree_removes_secret_files_and_rewrites_text(tmp_path: Path) -> None:
    runs = tmp_path / "runs" / "run-1"
    runs.mkdir(parents=True)
    (runs / "reader.kubeconfig").write_text("x")
    (runs / ".env").write_text("A=1")
    (runs / "log.jsonl").write_text(f'{{"key": "{FAKE_KEY}"}}\n')
    (runs / "blob.bin").write_bytes(b"\x00\x01" + FAKE_KEY.encode())
    report = scrub_runs.scrub(tmp_path / "runs")
    assert not (runs / "reader.kubeconfig").exists()
    assert not (runs / ".env").exists()
    assert FAKE_KEY not in (runs / "log.jsonl").read_text()
    assert not (runs / "blob.bin").exists()
    assert report == {"removed": 3, "redacted": 1}


def test_missing_runs_dir_is_fine(tmp_path: Path) -> None:
    assert scrub_runs.scrub(tmp_path / "runs") == {"removed": 0, "redacted": 0}


def test_symlinked_dir_and_env_template(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    (runs / "real").mkdir(parents=True)
    (runs / "real" / "a.txt").write_text("ok\n")
    (runs / "link").symlink_to(runs / "real", target_is_directory=True)
    (runs / ".env.template").write_text("A=\n")
    scrub_runs.scrub(runs)
    assert not (runs / "link").exists()
    assert (runs / "real" / "a.txt").read_text() == "ok\n"
    assert (runs / ".env.template").exists()
