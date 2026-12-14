"""`make warm`: per-slot kubeconfigs + status, one SIE warm-up, elapsed times, no secrets."""

import subprocess
import sys

import pytest

from verdict_demo import config, sie_warm, slots, warm
from verdict_demo.makeutil import StepError


def _make_slot(main, n):
    wt = main / ".claude" / "worktrees" / f"cluster-{n}"
    wt.mkdir(parents=True)
    (wt / ".env.cluster").write_text(
        f"VERDICT_CLUSTER=verdict-{n}\nVERDICT_PORT_OFFSET={100 * (n - 1)}\n"
        f"KUBECONFIG={main}/kind-verdict-{n}.yaml\n"
    )
    return wt


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, "main_checkout", lambda repo, runner=None: tmp_path)
    calls = []

    def fake_run_logged(cmd, log_path, env, cwd, timeout_s, verbose=False, ok_codes=(0,)):
        calls.append((tuple(cmd), cwd, env.get("VERDICT_CLUSTER"), env.get("KUBECONFIG")))
        return 0

    monkeypatch.setattr(warm, "run_logged", fake_run_logged)
    sie = {}

    def fake_start(repo, env, log_path):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        code = sie.get("code", 0)
        text = sie.get("out", "ok   decide   fastino/GLiNER2.5-Decide   95.0s  $0.000100")
        script = f"print({text!r}); raise SystemExit({code})"
        with open(log_path, "ab") as log:
            return subprocess.Popen([sys.executable, "-c", script], stdout=log, stderr=log)

    monkeypatch.setattr(warm, "start_sie", fake_start)
    return tmp_path, calls, sie


def test_warm_refreshes_kubeconfigs_and_status_in_every_slot(setup, capsys):
    repo, calls, _ = setup
    wt2, wt3 = _make_slot(repo, 2), _make_slot(repo, 3)
    assert warm.main(repo, "") == warm.EXIT_OK
    assert calls == [
        (("make", "kubeconfigs"), repo, "verdict", None),
        (("make", "status"), repo, "verdict", None),
        (("make", "kubeconfigs"), wt2, "verdict-2", f"{repo}/kind-verdict-2.yaml"),
        (("make", "status"), wt2, "verdict-2", f"{repo}/kind-verdict-2.yaml"),
        (("make", "kubeconfigs"), wt3, "verdict-3", f"{repo}/kind-verdict-3.yaml"),
        (("make", "status"), wt3, "verdict-3", f"{repo}/kind-verdict-3.yaml"),
    ]
    out = capsys.readouterr().out
    for step in ("slot 1 kubeconfigs (", "slot 2 status (", "SIE warm-up", "total"):
        assert step in out
    assert "GLiNER2.5-Decide" in out


def test_warm_missing_slot_names_the_command_and_still_warms_the_rest(setup, capsys):
    repo, calls, _ = setup
    _make_slot(repo, 2)
    assert warm.main(repo, "1,2,3") == warm.EXIT_NOT_READY
    out = capsys.readouterr().out
    assert "Run: make cluster-slot N=3" in out
    assert {c[2] for c in calls} == {"verdict", "verdict-2"}
    assert "SIE warm-up" in out


def test_warm_slots_override(setup):
    repo, calls, _ = setup
    _make_slot(repo, 2)
    assert warm.main(repo, "2") == warm.EXIT_OK
    assert {c[2] for c in calls} == {"verdict-2"}


def test_warm_bad_slots(setup, capsys):
    repo, _, _ = setup
    assert warm.main(repo, "2,2") == warm.EXIT_USAGE


def test_failed_step_is_reported_redacted(setup, capsys, monkeypatch):
    repo, _, _ = setup
    secret = "sk-ant-" + "b" * 40

    def failing(cmd, log_path, env, cwd, timeout_s, verbose=False, ok_codes=(0,)):
        raise StepError(f"`make {cmd[-1]}` exited 2. Last lines: token {secret}")

    monkeypatch.setattr(warm, "run_logged", failing)
    assert warm.main(repo, "1") == warm.EXIT_FAIL
    out = capsys.readouterr().out
    assert secret not in out and "[REDACTED:anthropic-key]" in out


def test_sie_output_is_redacted_and_skip_is_not_a_failure(setup, capsys, monkeypatch):
    repo, _, sie = setup
    monkeypatch.setenv("SIE_API_KEY", "literal-sie-key-value-xyz")
    sie["out"] = "FAIL decide  oops literal-sie-key-value-xyz"
    sie["code"] = 1
    assert warm.main(repo, "1") == warm.EXIT_FAIL
    out = capsys.readouterr().out
    assert "literal-sie-key-value-xyz" not in out
    sie["code"], sie["out"] = 2, "SIE is off"
    assert warm.main(repo, "1") == warm.EXIT_OK
    assert "SIE off or SIE_API_KEY not set" in capsys.readouterr().out


def test_finish_sie_without_a_process():
    result = warm.finish_sie(None, 0.0, warm.Path("/nonexistent"), lambda t: t)
    assert result.status == "fail" and "make doctor" in result.note


def test_slot_steps_are_kubeconfigs_then_status():
    steps = warm.slot_steps(slots.Slot(2, None, None))
    assert [s[1] for s in steps] == [("make", "kubeconfigs"), ("make", "status")]


def test_sie_warm_puts_decide_first():
    assert sie_warm.order(["embed", "rerank", "decide", "guard"]) == [
        "decide",
        "embed",
        "rerank",
        "guard",
    ]
    assert sie_warm.order(["embed"]) == ["embed"]


def test_sie_warm_without_key_exits_2_and_prints_no_key(monkeypatch, capsys):
    from evidence import config as ev_config
    from evidence import sie

    monkeypatch.setattr(ev_config, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(sie, "available", lambda: False)
    assert sie_warm.main([]) == 2
    assert "nothing warmed" in capsys.readouterr().err


def test_sie_warm_makes_one_uncached_call_per_job(monkeypatch, capsys):
    from evidence import config as ev_config
    from evidence import sie, smoke

    monkeypatch.setattr(ev_config, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(sie, "available", lambda: True)
    texts = []
    fresh = {"on": False}

    class Fresh:
        def __enter__(self):
            fresh["on"] = True

        def __exit__(self, *a):
            fresh["on"] = False

    monkeypatch.setattr(sie, "fresh", Fresh)
    monkeypatch.setattr(sie, "ledger_total", lambda: 0.0)

    def probe(job):
        def call(text):
            assert fresh["on"], "warm-up calls must skip the cache"
            texts.append((job, text))
            if job == "rerank":
                raise sie.SieError("boom")

        return "args", call, ()

    monkeypatch.setattr(smoke, "_probe_spec", probe)
    assert sie_warm.main(["--jobs", "embed,decide,rerank"]) == 1
    assert [job for job, _ in texts] == ["decide", "embed", "rerank"]
    assert len({text for _, text in texts}) == 3  # a fresh nonce per call
    out = capsys.readouterr().out
    assert "FAIL rerank" in out and out.startswith("ok   decide")


def test_warm_and_live_targets_exist_in_demo_mk():
    text = (warm.Path(__file__).resolve().parents[1] / "demo.mk").read_text()
    assert "\ndemo-live:" in text and "\nwarm:" in text
    assert "$(DEMO) live" in text and "$(DEMO) warm" in text
    assert '--slots "$(SLOTS)"' in text and '--dry-run "$(DRY_RUN)"' in text
    assert config.LIVE_DIR.startswith("runs/")  # gitignored


def test_status_is_retried_once_after_a_pause(tmp_path, monkeypatch, capsys):
    attempts = []

    def flaky(cmd, log_path, env, cwd, timeout_s, verbose=False, ok_codes=(0,)):
        attempts.append(cmd)
        if len(attempts) == 1:
            raise StepError(
                "`make status` exited with code 1. Last lines of x.log:\n"
                "FAIL cluster kind cluster 'verdict-2' does not exist (make cluster-up)"
            )
        return 0

    monkeypatch.setattr(warm, "run_logged", flaky)
    slept = []
    result = warm.run_step(
        "slot 2 status", ("make", "status"), tmp_path, {}, tmp_path / "x.log", 60, lambda t: t,
        retries=1, sleep=slept.append,
    )  # fmt: skip
    assert result.status == "ok" and len(attempts) == 2 and slept == [warm.RETRY_AFTER_S]
    assert "ok on attempt 2" in result.note and "does not exist" in result.note
    assert "retrying in 10s" in capsys.readouterr().out


def test_status_failing_twice_reports_both_attempts(tmp_path, monkeypatch):
    calls = []

    def failing(cmd, log_path, env, cwd, timeout_s, verbose=False, ok_codes=(0,)):
        calls.append(cmd)
        raise StepError(f"`make status` exited 1. Last lines:\nred row {len(calls)}")

    monkeypatch.setattr(warm, "run_logged", failing)
    result = warm.run_step(
        "slot 2 status", ("make", "status"), tmp_path, {}, tmp_path / "x.log", 60, lambda t: t,
        retries=1, sleep=lambda s: None,
    )  # fmt: skip
    assert result.status == "fail" and len(calls) == 2
    assert result.note == "attempt 1: red row 1\nattempt 2: red row 2"


def test_only_status_gets_the_retry(setup, monkeypatch):
    repo, _, _ = setup
    seen = []
    real = warm.run_step

    def spy(*args, **kwargs):
        seen.append((args[1][-1], kwargs.get("retries", 0)))
        return real(*args, **kwargs)

    monkeypatch.setattr(warm, "run_step", spy)
    assert warm.main(repo, "1") == warm.EXIT_OK
    assert seen == [("kubeconfigs", 0), ("status", 1)]
