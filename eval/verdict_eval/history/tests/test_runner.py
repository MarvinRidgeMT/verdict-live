from __future__ import annotations

import json
from dataclasses import replace

import pytest
from verdict_eval.history.config import HEALTHY_FAMILY, LOCK_RELEASE_GAP_S
from verdict_eval.history.platform import NotWiredError
from verdict_eval.history.runner import RunAborted, leave_clean, run_pending, run_sample
from verdict_eval.history.simulated import SimulatedPlatform
from verdict_eval.history.validate import validate_history

SAMPLE_FILES = {"incident.json", "traces.json", "metrics.json", "timeline.json", "logs"}


def _first(plan, kind: str = "fault", family: str | None = None):
    return next(s for s in plan.specs if s.kind == kind and (family is None or s.family == family))


def test_full_run_produces_labelled_samples(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    rows = run_pending(ctx, ctx.plan.specs)

    assert all(r["status"] == "ok" for r in rows)
    labels = store.labels()
    assert {r["sample_id"] for r in labels} == {s.sample_id for s in ctx.plan.specs}
    assert all(r["split"] == "train" for r in labels)
    for d in store.sample_dirs():
        assert {p.name for p in d.iterdir()} == SAMPLE_FILES
    report = validate_history(store, sim, ctx.variants.keys())
    assert report.passed, report.lines()


def test_sample_folders_hold_no_labels(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    run_pending(ctx, ctx.plan.specs)
    forbidden = (
        {v.variant_id for v in sim.catalog}
        | {v.label for v in sim.catalog}
        | {"benign_noise", "healthy"}
    )
    for d in store.sample_dirs():
        text = " ".join(p.read_text() for p in d.rglob("*") if p.is_file())
        assert not [t for t in forbidden if t in text], d.name


def test_timeline_is_relative_and_healthy_looks_like_fault(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    fault, healthy = _first(ctx.plan, family="oom"), _first(ctx.plan, kind="healthy")
    run_pending(ctx, [fault, healthy])

    t_fault = json.loads((store.root / fault.sample_id / "timeline.json").read_text())
    t_healthy = json.loads((store.root / healthy.sample_id / "timeline.json").read_text())
    assert t_fault.keys() == t_healthy.keys()
    assert t_fault["sample_start_s"] == 0 and t_fault["first_alert_s"] > t_fault["t_inject_s"]
    assert t_healthy["first_alert_s"] is None
    assert max(v for v in t_fault.values() if v is not None) < 3600  # relative, not epoch


def test_every_cluster_change_is_under_the_lock_and_lock_is_released_between(make_ctx) -> None:
    sim = SimulatedPlatform()  # raises if reset/inject/clear run without the lock
    ctx = make_ctx(sim)
    slept: list[float] = []
    ctx = replace(ctx, sleep=lambda s: (slept.append(s), sim.sleep(s)))
    rows = run_pending(ctx, ctx.plan.specs[:3])
    assert [r["status"] for r in rows] == ["ok"] * 3  # a lock violation would fail a sample
    assert [c[0] for c in sim.calls].count("lock") == 3
    assert slept.count(LOCK_RELEASE_GAP_S) == 2  # between samples, not after the last


def test_reset_failure_is_retried_once(make_ctx, store) -> None:
    sim = SimulatedPlatform(reset_failures=1)
    ctx = make_ctx(sim)
    row = run_sample(ctx, ctx.plan.specs[0])
    assert row["status"] == "ok"
    assert [c[0] for c in sim.calls].count("reset") == 2


def test_reset_failing_twice_marks_sample_failed_and_moves_on(make_ctx, store) -> None:
    sim = SimulatedPlatform(reset_failures=2)
    ctx = make_ctx(sim)
    rows = run_pending(ctx, ctx.plan.specs[:2])
    assert rows[0]["status"] == "failed" and "reset failed" in rows[0]["reason"]
    assert rows[1]["status"] == "ok"
    assert not (store.root / rows[0]["sample_id"]).exists()
    assert rows[0]["sample_id"] not in {r["sample_id"] for r in store.labels()}
    assert [c[0] for c in sim.calls].count("clear") == 2  # the failed sample was cleared too


def test_missing_alert_fails_the_sample(make_ctx) -> None:
    ctx0 = make_ctx(SimulatedPlatform())
    spec = _first(ctx0.plan, family="oom")
    sim = SimulatedPlatform(silent_variants=frozenset({spec.variant_id}))
    ctx = replace(ctx0, platform=sim, clock=sim.clock, sleep=sim.sleep)
    row = run_sample(ctx, spec)
    assert row["status"] == "failed" and "no alert" in row["reason"]
    assert ("clear", spec.variant_id) in sim.calls  # cleaned up anyway


def test_benign_noise_without_alert_is_kept(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    spec = _first(ctx.plan, family="benign_noise")
    assert run_sample(ctx, spec)["status"] == "ok"


def test_leaky_sample_is_discarded(make_ctx, store) -> None:
    sim = SimulatedPlatform(leak_variant_ids=True)
    ctx = make_ctx(sim)
    row = run_sample(ctx, _first(ctx.plan))
    assert row["status"] == "failed" and "leak check" in row["reason"]
    assert store.sample_dirs() == []


def test_run_log_line_per_sample(make_ctx) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    run_pending(ctx, ctx.plan.specs[:2])
    assert len(sim.run_log_lines) == 2
    variant_ids = {v.variant_id for v in sim.catalog}
    for line in sim.run_log_lines:  # already validated against contracts/runlog.schema.json
        assert line["component"] == "platform" and line["tool"] == "history_sample"
        assert line["tier"] == "platform" and line["tokens_in"] == 0 and line["model"] is None
        assert not any(v in json.dumps(line) for v in variant_ids)


def test_failed_sample_run_log_has_category_not_variant(make_ctx) -> None:
    sim = SimulatedPlatform(reset_failures=2)
    ctx = make_ctx(sim)
    run_pending(ctx, ctx.plan.specs[:1])
    (line,) = sim.run_log_lines
    assert line["ok"] is False and line["result_summary"] == "sample failed: reset"


def test_aborts_after_consecutive_failures(make_ctx) -> None:
    sim = SimulatedPlatform(reset_failures=100)
    ctx = make_ctx(sim)
    with pytest.raises(RunAborted):
        run_pending(ctx, ctx.plan.specs)


def test_resume_skips_finished_and_redoes_partial(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    specs = ctx.plan.specs
    run_pending(ctx, specs[:4])
    # Simulate a crash mid-sample: a half-written temp folder and a stray label line.
    (store.root / f"{specs[4].sample_id}.tmp").mkdir()
    store.append_label({"sample_id": specs[4].sample_id, "family": "oom", "label": "x"})

    done = store.done_ids()
    assert done == {s.sample_id for s in specs[:4]}
    pending = [s for s in specs if s.sample_id not in done]
    store.discard(s.sample_id for s in pending)
    store.compact_labels(done)
    run_pending(ctx, pending)

    labels = [r["sample_id"] for r in store.labels()]
    assert sorted(labels) == sorted(s.sample_id for s in specs)  # no duplicates
    assert len(store.sample_dirs()) == len(specs)


def test_leave_clean_runs_baseline_contract(make_ctx) -> None:
    sim = SimulatedPlatform()
    ok, msg = leave_clean(make_ctx(sim))
    assert ok and msg == "passed"
    assert ("verify", "baseline_health") in sim.calls
    assert ("set_load", 1.0) in sim.calls


def test_healthy_label_row(make_ctx, store) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    spec = _first(ctx.plan, kind="healthy")
    run_sample(ctx, spec)
    (row,) = store.labels()
    assert row["family"] == HEALTHY_FAMILY and row["variant_id"] is None and row["split"] == "train"


def test_plan_budget_small_still_runs(make_plan) -> None:
    sim = SimulatedPlatform()
    plan = make_plan(sim, budget_h=0.1)
    assert plan.repeats == 2


def test_fatal_error_mid_sample_still_clears(make_ctx) -> None:
    class Broken(SimulatedPlatform):
        def build_incident(self, window):  # type: ignore[no-untyped-def]
            raise NotWiredError("P4 missing")

    sim = Broken()
    ctx = make_ctx(sim)
    spec = _first(ctx.plan, family="oom")
    with pytest.raises(NotWiredError):
        run_sample(ctx, spec)
    assert ("clear", spec.variant_id) in sim.calls and not sim.lock_held


def test_incident_window_opens_at_injection(make_ctx) -> None:
    windows: list = []

    class Spy(SimulatedPlatform):
        def build_incident(self, window):  # type: ignore[no-untyped-def]
            windows.append((window, self.calls[:]))
            return super().build_incident(window)

    sim = Spy()
    ctx = make_ctx(sim)
    t0 = sim.now
    run_sample(ctx, _first(ctx.plan, family="oom"))
    ((window, calls_before),) = windows
    assert ("reset", None) in calls_before
    assert window.start - t0 >= 60.0  # the simulated reset takes 60 s and is outside the window


def test_quiet_samples_use_their_planned_window(make_ctx) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    spec = _first(ctx.plan, kind="healthy")
    run_sample(ctx, spec)
    timeline = json.loads((ctx.store.root / spec.sample_id / "timeline.json").read_text())
    assert timeline["incident_built_s"] - timeline["t_inject_s"] == pytest.approx(spec.window_s)


def test_leaky_sample_never_appears_as_a_finished_folder(make_ctx, store) -> None:
    sim = SimulatedPlatform(leak_variant_ids=True)
    ctx = make_ctx(sim)
    run_sample(ctx, _first(ctx.plan))
    assert store.sample_dirs() == [] and not list(store.root.glob("*.tmp"))


def test_quiet_benign_window_counts_the_onset(make_ctx) -> None:
    # inject() spends the onset delay; the quiet window must still last window_s overall,
    # exactly like a healthy one, so window length can't tell them apart.
    windows = {}

    class Spy(SimulatedPlatform):
        def build_incident(self, window):  # type: ignore[no-untyped-def]
            windows[self._spec_kind] = window.end - window.start
            return super().build_incident(window)

    sim = Spy()
    ctx = make_ctx(sim)
    for kind, spec in (
        ("benign", _first(ctx.plan, family="benign_noise")),
        ("healthy", _first(ctx.plan, kind="healthy")),
    ):
        sim._spec_kind = kind  # type: ignore[attr-defined]
        assert run_sample(ctx, spec)["status"] == "ok"
        assert windows[kind] == pytest.approx(spec.window_s)


def test_lock_timeout_stops_the_run(make_ctx) -> None:
    from verdict_common.cluster import ClusterLockTimeout

    class Busy(SimulatedPlatform):
        def cluster_lock(self):  # type: ignore[no-untyped-def]
            raise ClusterLockTimeout("held by someone else")

    ctx = make_ctx(Busy())
    with pytest.raises(ClusterLockTimeout):
        run_pending(ctx, ctx.plan.specs[:3])
