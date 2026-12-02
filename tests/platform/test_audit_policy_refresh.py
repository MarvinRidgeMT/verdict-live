"""scripts/audit-policy-refresh.sh: a failed kube-apiserver restart must be retried on the
next run, even though the active policy file already matches."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "platform" / "audit" / "policy.yaml"


def _fake_bin(tmp_path: Path) -> Path:
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = exec ]; then echo exec >>"$FAKE_LOG"; exit "${FAKE_EXEC_RC:-0}"; fi\n'
        "exit 1\n"  # docker port: no node, lib.sh keeps default ports
    )
    (fake / "kubectl").write_text("#!/bin/sh\nexit 0\n")  # /readyz answers
    for f in fake.iterdir():
        f.chmod(0o755)
    return fake


def _refresh(tmp_path: Path, exec_rc: int) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "VERDICT_AUDIT_DIR": str(tmp_path / "audit"),
        "VERDICT_APISERVER_SETTLE_S": "0",
        "FAKE_LOG": str(tmp_path / "docker.log"),
        "FAKE_EXEC_RC": str(exec_rc),
    }
    return subprocess.run(
        [str(ROOT / "scripts" / "audit-policy-refresh.sh")],
        env=env,
        capture_output=True,
        text=True,
    )


def _restarts(tmp_path: Path) -> int:
    log = tmp_path / "docker.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_failed_restart_is_retried_then_settles(tmp_path: Path) -> None:
    _fake_bin(tmp_path)
    audit = tmp_path / "audit"
    audit.mkdir()
    (audit / ".policy-in-use.yaml").write_text("old policy\n")

    first = _refresh(tmp_path, exec_rc=1)
    assert first.returncode != 0
    assert (audit / ".policy-in-use.yaml").read_bytes() == POLICY.read_bytes()

    second = _refresh(tmp_path, exec_rc=0)  # files match now, but the restart never happened
    assert second.returncode == 0, second.stderr
    assert _restarts(tmp_path) == 2

    third = _refresh(tmp_path, exec_rc=0)
    assert third.returncode == 0, third.stderr
    assert _restarts(tmp_path) == 2  # nothing pending: no restart
    assert "unchanged" in third.stderr + third.stdout
