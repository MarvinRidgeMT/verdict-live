"""Runner window semantics on a fake clock, output schema, run-log line."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from verdict_common.signing import verified_pass
from verify import runner
from verify.checks import REGISTRY, CheckResult
from verify.contracts import CheckSpec, Contract
from verify.fakes import (
    INCIDENT,
    T0,
    FakeAlerts,
    FakeDrift,
    FakeFrontend,
    healthy_kube,
    healthy_prom,
)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self):
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def elapsed(self) -> float:
        return (self.now - T0).total_seconds()


def env(tmp_path: Path) -> runner.ClusterEnv:
    return runner.ClusterEnv(
        kube=healthy_kube(),
        prom=healthy_prom(),
        alerts=FakeAlerts(),
        frontend=FakeFrontend(),
        drift=FakeDrift(),
        repo=tmp_path,
        audit_dir=tmp_path,
    )


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    """Install a contract of scripted checks: `script[label](elapsed_s) -> bool`."""
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "runs"))

    def install(script: dict[str, tuple[str, callable]]):
        specs = []
        for label, (mode, fn) in script.items():

            def check(ctx, params, state, fn=fn, label=label):
                ok = fn((ctx.now - T0).total_seconds())
                return CheckResult(label, ok, int(ok), 1, "ok" if ok else "bad")

            monkeypatch.setitem(REGISTRY, label, check)
            specs.append(CheckSpec(label, {}, mode))
        contract = Contract("scripted", "test", tuple(specs))
        monkeypatch.setattr(runner, "get_contract", lambda _cid: contract)

    return install


def go(tmp_path, clock, **kw):
    return runner.run(
        "scripted",
        INCIDENT,
        (),
        kw.pop("window_s", 30),
        kw.pop("timeout_s", 120),
        poll_s=10,
        env=env(tmp_path),
        clock=clock,
        sleep=clock.sleep,
        **kw,
    )


def test_passes_once_checks_hold_for_the_window(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: True)})
    clock = Clock()
    result = go(tmp_path, clock)
    assert result.passed and clock.elapsed() == 30
    assert result.reason is None


def test_a_flap_resets_the_window(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: t != 20)})
    clock = Clock()
    result = go(tmp_path, clock)
    assert result.passed and clock.elapsed() == 60  # streak restarts at t=30


def test_fails_at_timeout_with_reason(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: False)})
    clock = Clock()
    result = go(tmp_path, clock, timeout_s=60)
    assert not result.passed and clock.elapsed() == 60
    assert "failing at the end: a" in result.reason
    assert len(result.history) == 7


def test_end_mode_check_does_not_reset_the_window(scripted, tmp_path):
    scripted(
        {
            "a": ("continuous", lambda t: True),
            "alerts": ("end", lambda t: t >= 50),
        }
    )
    clock = Clock()
    result = go(tmp_path, clock)
    assert result.passed and clock.elapsed() == 50


def test_window_zero_passes_on_first_healthy_poll(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: True)})
    clock = Clock()
    assert go(tmp_path, clock, window_s=0).passed and clock.elapsed() == 0


def test_a_check_that_raises_fails_without_crashing(scripted, tmp_path, monkeypatch):
    scripted({"a": ("continuous", lambda t: True)})

    def boom(ctx, params, state):
        raise RuntimeError("prometheus unreachable")

    monkeypatch.setitem(REGISTRY, "a", boom)
    result = go(tmp_path, Clock(), timeout_s=30)
    assert not result.passed
    assert result.checks[0]["detail"] == "error: prometheus unreachable"


def test_writes_schema_valid_verify_json_and_runlog(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: True)})
    result = go(tmp_path, Clock())
    path = tmp_path / "runs" / INCIDENT / "verify.json"
    assert result.path == str(path)
    doc = json.loads(path.read_text())
    runner.validate_against(doc, runner.VERIFY_SCHEMA)
    assert doc["pass"] is True and doc["history"]
    assert verified_pass(doc, incident_id=INCIDENT)  # ADD-06: signed by the platform
    line = json.loads((tmp_path / "runs" / INCIDENT / "runlog.jsonl").read_text())
    assert line["component"] == "verify" and line["tool"] == "verify.run" and line["ok"]
    assert line["run_id"] == doc["run_id"]  # the receipt and its run-log line name one run


RUN = "run-0123456789ab"
FIX = "9d0e7c1a5b3f2e4d6c8a0b1f3e5d7c9a1b2c3d4e"


def test_verify_json_is_bound_to_its_run_and_fix_commit(scripted, tmp_path):
    """EF-05: the signed pass names the run and the fix commit it verified, so it can't be
    replayed into a later run or attempt of the same incident."""
    scripted({"a": ("continuous", lambda t: True)})
    go(tmp_path, Clock(), run_id=RUN, fix_commit=FIX)
    doc = json.loads((tmp_path / "runs" / INCIDENT / "verify.json").read_text())
    runner.validate_against(doc, runner.VERIFY_SCHEMA)
    assert doc["schema_version"] == "2.0" and (doc["run_id"], doc["fix_commit"]) == (RUN, FIX)
    assert verified_pass(doc, incident_id=INCIDENT, run_id=RUN, fix_commit=FIX)
    assert not verified_pass(doc, incident_id=INCIDENT, run_id="run-ba9876543210")
    assert not verified_pass(doc, incident_id=INCIDENT, fix_commit="0" * 40)


def test_run_id_defaults_to_the_env_and_fix_commit_to_the_repo_head(
    scripted, tmp_path, monkeypatch
):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    monkeypatch.setenv("RUN_ID", RUN)
    scripted({"a": ("continuous", lambda t: True)})
    result = go(repo, Clock())
    assert (result.run_id, result.fix_commit) == (RUN, head.stdout.strip())


def test_without_a_repo_fix_commit_is_null_and_never_binds(scripted, tmp_path, monkeypatch):
    monkeypatch.delenv("RUN_ID", raising=False)
    scripted({"a": ("continuous", lambda t: True)})
    result = go(tmp_path, Clock())
    doc = json.loads(Path(result.path).read_text())
    runner.validate_against(doc, runner.VERIFY_SCHEMA)
    assert doc["fix_commit"] is None and doc["run_id"].startswith("run-")
    assert not verified_pass(doc, incident_id=INCIDENT, fix_commit=FIX)


def test_rejects_a_malformed_run_id(tmp_path):
    with pytest.raises(ValueError, match="run id"):
        runner.run("oom", INCIDENT, env=env(tmp_path), out=False, runlog=False, run_id="oom-1")


def test_rejects_non_opaque_incident_id(tmp_path):
    with pytest.raises(ValueError, match="opaque"):
        runner.run("oom", "oom-cart-a", env=env(tmp_path), out=False, runlog=False)


def test_rejects_timeout_shorter_than_window(tmp_path):
    with pytest.raises(ValueError, match="at least the window"):
        runner.run("oom", INCIDENT, (), 120, 60, env=env(tmp_path), out=False, runlog=False)


def test_cluster_unreachable_is_a_failed_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "runs"))

    class DeadKube:
        def get_json(self, args):
            raise RuntimeError("connection refused")

    dead = runner.ClusterEnv(**{**env(tmp_path).__dict__, "kube": DeadKube()})
    result = runner.run("oom", INCIDENT, ("cartservice",), 0, 10, env=dead, runlog=False)
    assert not result.passed and "connection refused" in result.reason


class SleepyClock(Clock):
    """The host sleeps once (laptop lid closed): one sleep() call jumps far past poll_s."""

    def __init__(self, nap_s: float, at_call: int = 1) -> None:
        super().__init__()
        self.nap_s, self.at_call, self.calls = nap_s, at_call, 0

    def sleep(self, seconds: float) -> None:
        self.calls += 1
        super().sleep(seconds + (self.nap_s if self.calls == self.at_call else 0))


def test_unobserved_gap_does_not_count_toward_the_window(scripted, tmp_path):
    # Seen live: the Mac slept 22 min mid-verify. Two passing polls either side of a nap
    # must not "hold" the window; the streak restarts at the first poll after the gap.
    scripted({"a": ("continuous", lambda t: True)})
    clock = SleepyClock(nap_s=1000)
    result = go(tmp_path, clock, timeout_s=2000)
    assert result.passed
    assert clock.elapsed() == 1040  # 10 + 1000 nap, then a fresh 30 s window
    assert any(h.get("gap_s") for h in result.history)


def test_normal_poll_jitter_keeps_the_streak(scripted, tmp_path):
    scripted({"a": ("continuous", lambda t: True)})
    clock = SleepyClock(nap_s=15)  # one slow poll (e.g. a slow kubectl), below the limit
    result = go(tmp_path, clock)
    assert result.passed and clock.elapsed() == 35
    assert not any(h.get("gap_s") for h in result.history)


def test_late_recovery_at_timeout_fails_and_still_writes_valid_json(scripted, tmp_path):
    # Codex round 2 (#5), and the live benign_noise crash: every check passes at the end
    # but has not held for the window. The schema needs a failed check when pass is
    # false, so the runner adds a synthetic `window_held` failure instead of crashing.
    scripted({"a": ("continuous", lambda t: t >= 50)})
    clock = Clock()
    result = go(tmp_path, clock, timeout_s=60)
    assert not result.passed
    assert result.failed_checks == ["window_held"]
    assert "held only 10s of 30s" in result.reason
    doc = json.loads(Path(result.path).read_text())
    assert doc["pass"] is False
    assert any(c["name"] == "window_held" and not c["pass"] for c in doc["checks"])
