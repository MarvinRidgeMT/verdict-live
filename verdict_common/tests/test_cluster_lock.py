"""scripts/with-cluster-lock and verdict_common.cluster, using a fake kubectl and a temp lock."""

import os
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from verdict_common.cluster import (
    LOCK_HELD_ENV,
    ClusterContextError,
    ClusterLockTimeout,
    cluster_lock,
)

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "scripts" / "with-cluster-lock"
FAKE_KUBECONFIG = "apiVersion: v1\nkind: Config\ncurrent-context: kind-verdict\n# fake-pinned\n"

FAKE_KUBECTL = """#!/usr/bin/env bash
if [[ "$1 $2" == "config current-context" ]]; then
  [[ -n "${FAKE_KUBE_CONTEXT:-}" ]] || { echo "current-context is not set" >&2; exit 1; }
  echo "$FAKE_KUBE_CONTEXT"
elif [[ "$1 $2" == "config view" ]]; then
  [[ "${FAKE_KUBE_CONTEXT:-}" == "kind-verdict" ]] || { echo "no such context" >&2; exit 1; }
  printf '%s' "$FAKE_KUBECONFIG_TEXT"
else
  echo "fake kubectl: unexpected args $*" >&2; exit 1
fi
"""


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Fake kubectl on PATH (context from $FAKE_KUBE_CONTEXT), a private lock file and a
    private temp dir.

    Applied to this process too, since cluster_lock() itself runs kubectl. The private temp
    dir keeps pinned kubeconfigs away from other sessions: taking the real lock sweeps the
    system temp dir for kubeconfigs of dead holders, which raced the killed-wrapper test.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    private_tmp = tmp_path / "tmp"
    private_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(private_tmp))  # wrapper subprocesses
    monkeypatch.setattr(tempfile, "tempdir", str(private_tmp))  # cluster_lock() in this process
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("VERDICT_CLUSTER_LOCK", str(tmp_path / "verdict-cluster.lock"))
    monkeypatch.setenv("FAKE_KUBE_CONTEXT", "kind-verdict")
    monkeypatch.setenv("FAKE_KUBECONFIG_TEXT", FAKE_KUBECONFIG)
    monkeypatch.delenv(LOCK_HELD_ENV, raising=False)
    monkeypatch.delenv("VERDICT_LOCK_LABEL", raising=False)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    return dict(os.environ)


def _run(env: dict[str, str], *cmd: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(WRAPPER), *cmd], env=env, capture_output=True, text=True, timeout=timeout, check=False
    )


def _start(env: dict[str, str], *cmd: str) -> subprocess.Popen:
    return subprocess.Popen(
        [str(WRAPPER), *cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def _wait_for(path: Path, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.05)


def _lock_is_free() -> bool:
    try:
        with cluster_lock("probe", timeout_s=0.3, on_wait=lambda *_: None):
            return True
    except ClusterLockTimeout:
        return False


# --- context guard -------------------------------------------------------------------


@pytest.mark.parametrize("context", ["kind-other", "gke_prod_us-central1", ""])
def test_refuses_wrong_context_with_exit_2(
    env: dict[str, str], tmp_path: Path, context: str
) -> None:
    marker = tmp_path / "should-not-exist"
    result = _run({**env, "FAKE_KUBE_CONTEXT": context}, "touch", str(marker))
    assert result.returncode == 2
    assert "kind-verdict" in result.stderr
    assert not marker.exists()


def test_python_lock_refuses_wrong_context(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KUBE_CONTEXT", "kind-other")
    with pytest.raises(ClusterContextError):
        with cluster_lock("test"):
            pytest.fail("block must not run on the wrong context")


def test_wrapped_command_gets_pinned_kubeconfig_that_is_removed_after(
    env: dict[str, str],
) -> None:
    result = _run(env, "sh", "-c", 'echo "$KUBECONFIG"; cat "$KUBECONFIG"')
    assert result.returncode == 0, result.stderr
    path, _, content = result.stdout.partition("\n")
    assert "fake-pinned" in content
    assert not Path(path).exists()


def test_python_lock_pins_and_restores_kubeconfig(env: dict[str, str]) -> None:
    with cluster_lock("test"):
        pinned = Path(os.environ["KUBECONFIG"])
        assert "fake-pinned" in pinned.read_text()
        assert stat.S_IMODE(pinned.stat().st_mode) == 0o600
    assert "KUBECONFIG" not in os.environ
    assert not pinned.exists()


def test_pinned_kubeconfigs_stay_in_the_test_tempdir(env: dict[str, str], tmp_path: Path) -> None:
    # Other sessions taking the real lock sweep the system temp dir for kubeconfigs of dead
    # holders. Tests that kill a wrapper on purpose must keep their files out of its reach.
    result = _run(env, "sh", "-c", 'echo "$KUBECONFIG"')
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).parent == tmp_path / "tmp"
    with cluster_lock("test"):
        assert Path(os.environ["KUBECONFIG"]).parent == tmp_path / "tmp"


# --- exit codes ----------------------------------------------------------------------


def test_runs_command_and_passes_exit_code_through(env: dict[str, str]) -> None:
    assert _run(env, "true").returncode == 0
    assert _run(env, "sh", "-c", "exit 7").returncode == 7
    assert _run(env, "definitely-not-a-command-xyz").returncode == 127


def test_usage_error_without_command(env: dict[str, str]) -> None:
    assert _run(env).returncode == 64


def test_bad_timeout_value_is_a_usage_error(env: dict[str, str]) -> None:
    result = _run({**env, "VERDICT_LOCK_TIMEOUT_S": "soon"}, "true")
    assert result.returncode == 64
    assert "Traceback" not in result.stderr


# --- exclusivity, nesting, release ---------------------------------------------------


def test_times_out_while_lock_is_held_and_names_holder(env: dict[str, str]) -> None:
    with cluster_lock("make sync (held by test)"):
        result = _run({**env, "VERDICT_LOCK_TIMEOUT_S": "1"}, "true")
    assert result.returncode == 75
    assert "make sync (held by test)" in result.stderr


def test_nested_wrapper_does_not_deadlock(env: dict[str, str]) -> None:
    result = _run(
        {**env, "VERDICT_LOCK_TIMEOUT_S": "3"},
        str(WRAPPER), "sh", "-c", "echo inner-ran",
        timeout=20,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert "inner-ran" in result.stdout


def test_python_lock_is_reentrant_and_released(env: dict[str, str]) -> None:
    with cluster_lock("outer"):
        assert os.environ[LOCK_HELD_ENV]
        with cluster_lock("inner", timeout_s=0.2, on_wait=lambda *_: None):
            pass
        assert os.environ[LOCK_HELD_ENV]
    assert LOCK_HELD_ENV not in os.environ
    assert _lock_is_free()


def test_holder_file_is_cleared_on_release(env: dict[str, str]) -> None:
    lock_file = Path(os.environ["VERDICT_CLUSTER_LOCK"])
    with cluster_lock("label-123"):
        assert "label-123" in lock_file.read_text()
    assert lock_file.read_text() == ""


# --- holder description does not leak arguments ---------------------------------------


def test_holder_shows_program_name_not_arguments(env: dict[str, str], tmp_path: Path) -> None:
    started = tmp_path / "started"
    holder = _start(env, "sh", "-c", f"touch {started}; sleep 3", "heldout-variant-7")
    try:
        _wait_for(started)
        lock_text = Path(os.environ["VERDICT_CLUSTER_LOCK"]).read_text()
        waiter = _run({**env, "VERDICT_LOCK_TIMEOUT_S": "1"}, "true")
    finally:
        holder.terminate()
        holder.wait(timeout=10)
    assert waiter.returncode == 75
    assert "heldout-variant-7" not in waiter.stderr
    assert "heldout-variant-7" not in lock_text
    assert "sh" in lock_text


def test_lock_label_env_names_the_holder(env: dict[str, str], tmp_path: Path) -> None:
    started = tmp_path / "started"
    holder = _start({**env, "VERDICT_LOCK_LABEL": "eval episode"}, "sh", "-c",
                    f"touch {started}; sleep 3")  # fmt: skip
    try:
        _wait_for(started)
        waiter = _run({**env, "VERDICT_LOCK_TIMEOUT_S": "1"}, "true")
    finally:
        holder.terminate()
        holder.wait(timeout=10)
    assert "eval episode" in waiter.stderr


def test_lock_file_symlink_is_refused(env: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "victim"
    target.write_text("keep me")
    Path(os.environ["VERDICT_CLUSTER_LOCK"]).symlink_to(target)
    result = _run(env, "true")
    assert result.returncode != 0
    assert target.read_text() == "keep me"


# --- signals -------------------------------------------------------------------------


def test_sigterm_to_wrapper_is_forwarded_and_lock_held_until_child_exits(
    env: dict[str, str], tmp_path: Path
) -> None:
    started, finished = tmp_path / "started", tmp_path / "finished"
    wrapper = _start(env, "sh", "-c", f"touch {started}; sleep 2; touch {finished}")
    _wait_for(started)
    wrapper.send_signal(signal.SIGTERM)
    assert wrapper.wait(timeout=10) == 128 + signal.SIGTERM
    time.sleep(2.5)
    assert not finished.exists(), "child kept running after the wrapper was terminated"
    assert _lock_is_free()


def test_child_keeps_lock_if_wrapper_is_killed(env: dict[str, str], tmp_path: Path) -> None:
    started, finished = tmp_path / "started", tmp_path / "finished"
    wrapper = _start(env, "sh", "-c", f"touch {started}; sleep 2; touch {finished}")
    _wait_for(started)
    wrapper.kill()
    wrapper.wait(timeout=10)
    assert not _lock_is_free(), "lock released while the child is still running"
    _wait_for(finished)
    time.sleep(0.2)
    leftover = list(Path(tempfile.gettempdir()).glob(f"verdict-kubeconfig-{wrapper.pid}-*"))
    assert leftover, "expected the killed wrapper's pinned kubeconfig to be left behind"
    assert _lock_is_free()  # taking the lock sweeps kubeconfigs of dead holders
    assert not any(p.exists() for p in leftover)
