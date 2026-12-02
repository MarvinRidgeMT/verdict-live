"""scripts/lib.sh must load under `set -euo pipefail` even when no kind node exists."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _source_lib(tmp_path: Path, docker_script: str) -> subprocess.CompletedProcess:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text("#!/bin/sh\n" + docker_script)
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}
    script = (
        f'set -euo pipefail; source "{ROOT}/scripts/lib.sh"; '
        'echo "$HOST_PORT_FRONTEND $HOST_PORT_PROMETHEUS $HOST_PORT_ALERTMANAGER $HOST_PORT_JAEGER"'
        ' "$HOST_PORT_OTLP_GRPC $HOST_PORT_OTLP_HTTP"'
    )
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)


def test_defaults_when_node_missing(tmp_path: Path) -> None:
    result = _source_lib(tmp_path, 'echo "Error: No such container" >&2; exit 1\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["8080", "9090", "9093", "16686", "4317", "4318"]


def test_reads_fallback_ports_from_node(tmp_path: Path) -> None:
    mapping = (
        'case "$3" in 30080/tcp) echo 127.0.0.1:8081;; 30090/tcp) echo 127.0.0.1:9091;;'
        " 30093/tcp) echo 127.0.0.1:9094;; 30686/tcp) echo 127.0.0.1:16687;;"
        " 30317/tcp) echo 127.0.0.1:4319;; 30318/tcp) echo 127.0.0.1:4320;; esac\n"
    )
    result = _source_lib(tmp_path, mapping)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["8081", "9091", "9094", "16687", "4319", "4320"]
