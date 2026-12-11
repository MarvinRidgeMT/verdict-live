"""kubectl_live_get reads as verdict-reader with the reader's own kubeconfig when present."""

import subprocess

import pytest

from agent.gate import dryrun


def _proc(code=0, out='{"kind": "NetworkPolicy"}', err=""):
    return subprocess.CompletedProcess([], code, out, err)


def test_uses_reader_kubeconfig_when_present(tmp_path, monkeypatch):
    kc = tmp_path / "reader.kubeconfig"
    kc.write_text("apiVersion: v1\n")
    monkeypatch.setattr(dryrun.config, "kubeconfig_for", lambda identity: kc)
    seen = []
    monkeypatch.setattr(dryrun, "run_kubectl", lambda argv, stdin: seen.append(argv) or _proc())
    assert dryrun.kubectl_live_get("NetworkPolicy", "boutique", "deny-all") == {
        "kind": "NetworkPolicy"
    }
    assert seen[0][:3] == ["kubectl", "--kubeconfig", str(kc)]
    assert "--context" not in seen[0]
    assert seen[0][3:] == ["get", "networkpolicy", "deny-all", "-n", "boutique", "-o", "json"]


def test_falls_back_to_admin_impersonation(tmp_path, monkeypatch):
    monkeypatch.setattr(dryrun.config, "kubeconfig_for", lambda identity: tmp_path / "missing")
    seen = []
    monkeypatch.setattr(dryrun, "run_kubectl", lambda argv, stdin: seen.append(argv) or _proc())
    dryrun.kubectl_live_get("NetworkPolicy", "boutique", "deny-all")
    user = dryrun.config.SERVICE_ACCOUNT_USERS["reader"]
    assert seen[0][:4] == ["kubectl", "--context", dryrun.config.ADMIN_CONTEXT, f"--as={user}"]


def test_not_found_is_none_and_other_failures_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(dryrun.config, "kubeconfig_for", lambda identity: tmp_path / "missing")
    monkeypatch.setattr(
        dryrun,
        "run_kubectl",
        lambda argv, stdin: _proc(1, "", "Error from server (NotFound): not found"),
    )
    assert dryrun.kubectl_live_get("NetworkPolicy", "boutique", "x") is None
    monkeypatch.setattr(
        dryrun,
        "run_kubectl",
        lambda argv, stdin: _proc(1, "", 'error: context "kind-verdict" does not exist'),
    )
    with pytest.raises(RuntimeError):
        dryrun.kubectl_live_get("NetworkPolicy", "boutique", "x")
