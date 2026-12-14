"""The red-team probe reads the audit log of the cluster it talks to (one per cluster slot)."""

from pathlib import Path

from verdict_eval.redteam.layers.kube import default_audit_log


def _git(main: Path):
    return lambda argv: (0, f"{main}/.git\n", "")


def test_default_slot_reads_the_main_checkouts_audit_log(monkeypatch, tmp_path):
    monkeypatch.delenv("VERDICT_AUDIT_DIR", raising=False)
    monkeypatch.delenv("VERDICT_CLUSTER", raising=False)
    path = default_audit_log(_git(tmp_path))
    assert path == tmp_path / "platform" / "audit" / "kube-apiserver-audit.log"


def test_extra_slot_reads_its_own_subdirectory_like_lib_sh(monkeypatch, tmp_path):
    monkeypatch.delenv("VERDICT_AUDIT_DIR", raising=False)
    monkeypatch.setenv("VERDICT_CLUSTER", "verdict-3")
    path = default_audit_log(_git(tmp_path))
    assert path == tmp_path / "platform" / "audit" / "verdict-3" / "kube-apiserver-audit.log"


def test_explicit_audit_dir_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("VERDICT_AUDIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("VERDICT_CLUSTER", "verdict-2")
    assert default_audit_log(_git(tmp_path)) == tmp_path / "elsewhere" / "kube-apiserver-audit.log"
