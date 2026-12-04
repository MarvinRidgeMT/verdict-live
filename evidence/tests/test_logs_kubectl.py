"""Which cluster and identity `kubectl logs` uses (requests.md row "Cluster slots")."""

from __future__ import annotations

import subprocess

import pytest

from evidence import logs

PTR = {
    "namespace": "boutique",
    "pod": "cartservice-abc",
    "container": "server",
    "since": "2026-12-01T00:00:00Z",
}


@pytest.fixture
def captured(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="line one\n", stderr="")

    monkeypatch.setattr(logs.subprocess, "run", fake_run)
    return calls


def test_reader_kubeconfig_uses_its_own_context(monkeypatch, tmp_path, captured):
    reader = tmp_path / "reader.kubeconfig"
    reader.write_text("apiVersion: v1\n", encoding="utf-8")
    monkeypatch.setenv("VERDICT_READER_KUBECONFIG", str(reader))
    monkeypatch.setenv("VERDICT_CLUSTER", "verdict-2")

    assert logs._kubectl(PTR) == "line one\n"
    cmd = captured[0]
    assert cmd[cmd.index("--kubeconfig") + 1] == str(reader)
    assert "--context" not in cmd  # the reader file has no kind-* context


def test_without_reader_kubeconfig_pins_the_slot_context(monkeypatch, tmp_path, captured):
    monkeypatch.setenv("VERDICT_READER_KUBECONFIG", str(tmp_path / "missing"))
    monkeypatch.setenv("VERDICT_CLUSTER", "verdict-2")

    logs._kubectl(PTR)
    cmd = captured[0]
    assert cmd[cmd.index("--context") + 1] == "kind-verdict-2"
    assert "--kubeconfig" not in cmd


def test_default_slot_is_kind_verdict(monkeypatch, tmp_path, captured):
    monkeypatch.setenv("VERDICT_READER_KUBECONFIG", str(tmp_path / "missing"))
    monkeypatch.delenv("VERDICT_CLUSTER", raising=False)

    logs._kubectl(PTR)
    cmd = captured[0]
    assert cmd[cmd.index("--context") + 1] == "kind-verdict"


def test_bad_slot_name_reads_nothing(monkeypatch, tmp_path, captured):
    monkeypatch.setenv("VERDICT_READER_KUBECONFIG", str(tmp_path / "missing"))
    monkeypatch.setenv("VERDICT_CLUSTER", "prod")

    assert logs._kubectl(PTR) is None
    assert captured == []  # kubectl never ran
