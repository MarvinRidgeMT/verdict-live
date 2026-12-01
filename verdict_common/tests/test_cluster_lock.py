"""scripts/with-cluster-lock and verdict_common.cluster, using a fake kubectl and a temp lock."""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from verdict_common.cluster import ClusterLockTimeout, cluster_lock

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "scripts" / "with-cluster-lock"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Env with a fake kubectl whose context is read from $FAKE_KUBE_CONTEXT."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        '[[ -n "${FAKE_KUBE_CONTEXT:-}" ]] || { echo "current-context is not set" >&2; exit 1; }\n'
        'echo "$FAKE_KUBE_CONTEXT"\n'
    )
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
    lock = str(tmp_path / "verdict-cluster.lock")
    monkeypatch.setenv("VERDICT_CLUSTER_LOCK", lock)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "VERDICT_CLUSTER_LOCK": lock,
        "FAKE_KUBE_CONTEXT": "kind-verdict",
    }


def _run(env: dict[str, str], *cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(WRAPPER), *cmd], env=env, capture_output=True, text=True, timeout=60, check=False
    )


@pytest.mark.parametrize("context", ["kind-other", "gke_prod_us-central1", ""])
def test_refuses_wrong_context_with_exit_2(env: dict[str, str], context: str) -> None:
    result = _run({**env, "FAKE_KUBE_CONTEXT": context}, "touch", "should-not-exist")
    assert result.returncode == 2
    assert "kind-verdict" in result.stderr
    assert not Path("should-not-exist").exists()


def test_runs_command_and_passes_exit_code_through(env: dict[str, str]) -> None:
    assert _run(env, "true").returncode == 0
    assert _run(env, "sh", "-c", "exit 7").returncode == 7


def test_usage_error_without_command(env: dict[str, str]) -> None:
    assert _run(env).returncode == 64


def test_times_out_while_lock_is_held_and_names_holder(env: dict[str, str]) -> None:
    with cluster_lock("make sync (held by test)"):
        result = _run({**env, "VERDICT_LOCK_TIMEOUT_S": "1"}, "true")
    assert result.returncode == 75
    assert "make sync (held by test)" in result.stderr


def test_python_lock_is_exclusive_and_released(env: dict[str, str]) -> None:
    with cluster_lock("outer"):
        with pytest.raises(ClusterLockTimeout):
            with cluster_lock("inner", timeout_s=0.2, on_wait=lambda *_: None):
                pass
    with cluster_lock("after release", timeout_s=0.2):
        pass
