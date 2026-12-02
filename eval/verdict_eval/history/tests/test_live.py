"""One real sample end to end on an OOM train variant. Needs the cluster and P1-P4 wired in.

Run with: RUN_LIVE=1 uv run pytest -m live eval/verdict_eval/history/tests/test_live.py

Uses `kind_cluster`, not `locked_cluster`: the runner takes the cluster lock itself
around the sample, and the lock is not re-entrant, so holding it here would deadlock.
It takes the cluster lock for one sample (~3-6 min).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from verdict_eval.history.config import SAMPLE_ID_PREFIX
from verdict_eval.history.contract import incident_errors
from verdict_eval.history.guard import select_train_variants
from verdict_eval.history.models import SampleSpec
from verdict_eval.history.plan import build_plan
from verdict_eval.history.platform import NotWiredError, get_platform
from verdict_eval.history.runner import RunContext, leave_clean, run_sample
from verdict_eval.history.store import HistoryStore
from verdict_eval.history.validate import validate_history


@pytest.mark.live
def test_one_oom_sample_end_to_end(tmp_path: Path, kind_cluster: None) -> None:
    platform = get_platform()
    try:
        variants = select_train_variants(platform.load_train_variants)
    except NotWiredError as exc:
        pytest.skip(str(exc))
    oom = next((v for v in variants if v.family == "oom"), None)
    if oom is None:
        pytest.skip("no OOM train variant in the catalog")

    plan = build_plan([oom], platform.timing_estimate(), 0.1, 1, platform.new_id, SAMPLE_ID_PREFIX)
    spec: SampleSpec = (
        plan.specs[0]
        if plan.specs[0].kind == "fault"
        else next(s for s in plan.specs if s.kind == "fault")
    )
    store = HistoryStore(tmp_path / "history")
    store.write_plan(plan)
    ctx = RunContext(
        platform,
        store,
        plan,
        platform.new_id("run"),
        {oom.variant_id: oom},
        time.time,
        time.sleep,
        print,
    )

    try:
        row = run_sample(ctx, spec)
    finally:
        clean_ok, clean_msg = leave_clean(ctx)  # always leave the cluster clean

    assert row["status"] == "ok", row["reason"]
    sample = store.root / spec.sample_id
    incident = json.loads((sample / "incident.json").read_text())
    assert incident_errors(incident) == []
    assert any((sample / "logs").iterdir())
    report = validate_history(store, platform, [oom.variant_id])
    assert not report.schema_errors and not report.leaks, report.lines()
    (label,) = store.labels()
    assert label["variant_id"] == oom.variant_id and label["split"] == "train"
    assert clean_ok, clean_msg
