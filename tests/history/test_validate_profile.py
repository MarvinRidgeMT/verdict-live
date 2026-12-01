"""Validation checks and the per-family profile, on fixture histories."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from verdict_eval.history.config import HEALTHY_FAMILY
from verdict_eval.history.contract import incident_errors
from verdict_eval.history.profile import family_profile
from verdict_eval.history.runner import run_pending
from verdict_eval.history.simulated import SimulatedPlatform
from verdict_eval.history.validate import label_row_errors, timeline_row_errors, validate_history

GOOD_TIMELINE = {
    "sample_start_s": 0.0,
    "t_inject_s": 60.0,
    "first_alert_s": 200.0,
    "incident_built_s": 200.0,
    "cleared_s": 240.0,
}


@pytest.fixture
def finished(make_ctx, store):
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    run_pending(ctx, ctx.plan.specs)
    return sim, ctx, store


def _report(finished):
    sim, ctx, store = finished
    return validate_history(store, sim, ctx.variants.keys())


def test_clean_history_passes(finished) -> None:
    report = _report(finished)
    assert report.passed, report.lines()
    assert sum(report.family_counts.values()) == report.n_samples  # parts add up to the whole


def test_simulated_incidents_follow_the_contract(finished) -> None:
    _, _, store = finished
    for d in store.sample_dirs():
        assert incident_errors(json.loads((d / "incident.json").read_text())) == []


def test_empty_history_does_not_pass(store, sim) -> None:
    store.root.mkdir(parents=True)
    assert not validate_history(store, sim, []).passed


def test_duplicate_label_lines_fail(finished) -> None:
    _, _, store = finished
    store.append_label(store.labels()[0])
    report = _report(finished)
    assert report.duplicate_label_ids and not report.passed


def test_schema_violation_is_reported(finished) -> None:
    _, _, store = finished
    d = store.sample_dirs()[0]
    incident = json.loads((d / "incident.json").read_text())
    incident["alerts"] = []  # schema needs at least one alert
    (d / "incident.json").write_text(json.dumps(incident))
    assert d.name in _report(finished).schema_errors


def test_missing_file_and_orphan_folder(finished) -> None:
    _, _, store = finished
    a, b = store.sample_dirs()[:2]
    (a / "metrics.json").unlink()
    shutil.copytree(b, store.root / "hist-0000000000ff")
    report = _report(finished)
    assert report.incomplete_samples[a.name] == ["metrics.json"]
    assert report.folders_without_labels == ["hist-0000000000ff"]


def test_label_without_folder(finished) -> None:
    _, _, store = finished
    victim = store.sample_dirs()[0]
    shutil.rmtree(victim)
    assert _report(finished).labels_without_folders == [victim.name]


def test_imbalanced_families_fail(finished) -> None:
    _, _, store = finished
    oom = [r["sample_id"] for r in store.labels() if r["family"] == "oom"]
    for sid in oom[: len(oom) // 2]:
        shutil.rmtree(store.root / sid)
    store.compact_labels({p.name for p in store.sample_dirs()})
    report = _report(finished)
    assert "oom" in report.imbalanced_families and not report.passed


def test_healthy_share_far_from_target_is_a_warning(finished) -> None:
    _, _, store = finished
    for r in store.labels():
        if r["family"] == HEALTHY_FAMILY:
            shutil.rmtree(store.root / r["sample_id"])
    store.compact_labels({p.name for p in store.sample_dirs()})
    report = _report(finished)
    assert report.healthy_fraction == 0 and report.warnings
    assert report.passed  # a warning, not a failure


@pytest.mark.parametrize(
    "row,expected",
    [
        ({"split": "heldout"}, "split"),
        ({"family": HEALTHY_FAMILY, "variant_id": "v1"}, "healthy sample has a variant_id"),
        ({"variant_id": None}, "fault sample has no variant_id"),
        ({"label": ""}, "empty family or label"),
        ({"family": ["oom"]}, "wrong type"),
        ({"variant_id": 7}, "wrong type"),
    ],
)
def test_label_row_rules(row: dict, expected: str) -> None:
    base = {
        "sample_id": "hist-0123456789ab",
        "variant_id": "v1",
        "family": "oom",
        "label": "oom:x",
        "root_cause": {},
        "split": "train",
        "method": "chaos",
        "distractor": None,
    }
    assert any(expected in e for e in label_row_errors(base | row))


def test_label_row_missing_field() -> None:
    assert label_row_errors({"sample_id": "x"})[0].startswith("missing field")


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"t_inject_s": -1.0}, "negative"),
        ({"cleared_s": 100.0}, "out of order"),
        ({"first_alert_s": 999.0}, "outside the window"),
        ({"incident_built_s": None}, "missing"),
        ({"cleared_s": float("nan")}, "missing"),
        ({"t_inject_s": True}, "missing"),
        ({"first_alert_s": "soon"}, "not a number"),
    ],
)
def test_timeline_rules(change: dict, expected: str) -> None:
    assert any(expected in e for e in timeline_row_errors(GOOD_TIMELINE | change))


def test_timeline_without_alert_is_fine() -> None:
    assert timeline_row_errors(GOOD_TIMELINE | {"first_alert_s": None}) == []


def test_family_profile(finished) -> None:
    sim, _, store = finished
    labels = {r["sample_id"]: r for r in store.labels()}
    profile = family_profile(store, labels)
    assert sum(p["samples"] for p in profile.values()) == len(labels)
    assert profile["oom"]["alert_rate"] == 1.0
    assert profile[HEALTHY_FAMILY]["alert_rate"] == 0.0  # no false alarms in the simulation
    assert profile["benign_noise"]["median_time_to_alert_s"] is None
    # measured from t_inject: onset delay (20 s +/- 30%) plus 140 s or 160 s until the alert
    assert 140 + 14 <= profile["oom"]["median_time_to_alert_s"] <= 160 + 26
    for p in profile.values():
        assert p["duration_min_p50"] <= p["duration_min_p90"]
        assert p["extra_attempts"] == 0


def test_profile_counts_retries(make_ctx, store) -> None:
    sim = SimulatedPlatform(reset_failures=2)
    ctx = make_ctx(sim)
    spec = ctx.plan.specs[0]
    run_pending(ctx, [spec])  # fails
    run_pending(ctx, [spec])  # succeeds on the second attempt
    labels = {r["sample_id"]: r for r in store.labels()}
    (profile,) = family_profile(store, labels).values()
    assert profile["extra_attempts"] == 1


def test_profile_with_unreadable_timeline(finished) -> None:
    _, _, store = finished
    d = store.sample_dirs()[0]
    (d / "timeline.json").write_text("{not json")
    labels = {r["sample_id"]: r for r in store.labels()}
    family_profile(store, labels)  # does not raise
    assert Path(d / "timeline.json").exists()


def test_variant_id_glued_to_other_text_is_a_leak(tmp_path: Path) -> None:
    from verdict_eval.history.leaks import variant_id_findings

    d = tmp_path / "hist-0123456789ab"
    (d / "logs").mkdir(parents=True)
    (d / "logs" / "a__b.log").write_text("prefixsim-oom-cart-01suffix")
    assert variant_id_findings(d, ["sim-oom-cart-01"])


def test_sample_outside_the_plan_fails(finished) -> None:
    _, _, store = finished
    src = store.sample_dirs()[0]
    shutil.copytree(src, store.root / "hist-0000000000ff")
    row = next(r for r in store.labels() if r["sample_id"] == src.name)
    store.append_label(row | {"sample_id": "hist-0000000000ff"})
    report = _report(finished)
    assert report.unplanned_samples == ["hist-0000000000ff"] and not report.passed


@pytest.mark.parametrize("name,content", [("timeline.json", "null"), ("incident.json", "[1]")])
def test_wrong_json_root_type_is_reported_not_raised(finished, name: str, content: str) -> None:
    _, _, store = finished
    d = store.sample_dirs()[0]
    (d / name).write_text(content)
    report = _report(finished)
    errors = report.timeline_errors if name == "timeline.json" else report.schema_errors
    assert "not an object" in errors[d.name][0]


def test_garbage_label_lines_fail_validation(finished) -> None:
    _, _, store = finished
    with store.labels_path.open("a") as fh:
        fh.write("[1, 2]\n42\n")
    report = _report(finished)
    assert "<unreadable>" in report.invalid_labels and not report.passed


def test_report_carries_a_fingerprint_of_the_data(finished) -> None:
    from verdict_eval.history.package import history_fingerprint

    _, _, store = finished
    report = _report(finished)
    assert report.fingerprint == history_fingerprint(store.root)
    (store.sample_dirs()[0] / "metrics.json").write_text("{}")
    assert history_fingerprint(store.root) != report.fingerprint


def test_label_with_non_string_sample_id_does_not_crash(finished) -> None:
    _, _, store = finished
    with store.labels_path.open("a") as fh:
        fh.write('{"sample_id": [], "family": "oom"}\n')
    report = _report(finished)
    assert "<unreadable>" in report.invalid_labels


def test_fingerprint_sees_structure_not_just_files(finished) -> None:
    from verdict_eval.history.package import history_fingerprint

    _, _, store = finished
    before = history_fingerprint(store.root)
    (store.root / "hist-0000000000ee").mkdir()  # an empty folder is a change
    assert history_fingerprint(store.root) != before
