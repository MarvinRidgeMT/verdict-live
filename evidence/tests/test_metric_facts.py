"""Spanmetrics peaks as metric.* facts (requests.md row "Spanmetrics peaks ...")."""

import json
import math
import shutil

from evidence import facts, pipeline
from evidence.config import REPO_ROOT
from verdict_common.ids import new_id

EXAMPLE_DIR = REPO_ROOT / "docs" / "examples" / "oom-train"


def _metric(service, err=0.25, p95=1200.0):
    return {
        "service": service,
        "error_rate_peak": err,
        "error_rate_peak_at": "2026-12-03T14:05:00.000Z" if err is not None else None,
        "latency_p95_peak_ms": p95,
        "latency_p95_peak_at": "2026-12-03T14:04:45.000Z" if p95 is not None else None,
        "step_s": 15,
        "source": "spanmetrics",
    }


def test_one_fact_per_peak_with_the_report_shape():
    out = facts.metric_facts({"metrics": [_metric("checkoutservice")]})
    assert [f["kind"] for f in out] == ["metric.error_rate", "metric.latency_p95"]
    err, p95 = out
    want = {"kind": "Deployment", "name": "checkoutservice", "namespace": "boutique"}
    assert err["subject"] == want
    assert err["value"] == {"peak": 0.25, "at": "2026-12-03T14:05:00.000Z"}
    assert p95["value"] == {"peak_ms": 1200.0, "at": "2026-12-03T14:04:45.000Z"}
    assert "25.0%" in err["text"] and "1200 ms" in p95["text"]


def test_null_peaks_give_no_fact():
    out = facts.metric_facts({"metrics": [_metric("productcatalogservice", err=None)]})
    assert [f["kind"] for f in out] == ["metric.latency_p95"]
    assert facts.metric_facts({"metrics": [_metric("x", err=None, p95=None)]}) == []


def test_bad_numbers_give_no_fact():
    bad = [math.nan, math.inf, -0.1, True, "0.5"]
    for value in bad:
        assert facts.metric_facts({"metrics": [_metric("svc", err=value, p95=value)]}) == []
    # a ratio above 1 is not a ratio; the latency is still fine
    out = facts.metric_facts({"metrics": [_metric("svc", err=1.5)]})
    assert [f["kind"] for f in out] == ["metric.latency_p95"]


def test_no_metrics_and_ignored_services_give_nothing():
    assert facts.metric_facts({}) == []  # incident schema 1.0 / 0.1: no metrics field
    assert facts.metric_facts({"metrics": []}) == []
    assert facts.metric_facts({"metrics": [_metric("jaeger"), {"service": ""}, "junk"]}) == []


def _build(incident_dir, tmp_path, name):
    run = tmp_path / name
    run.mkdir()
    return pipeline.build(
        incident_dir / "incident.json", run, run_id=new_id("run"), logs_mode="files"
    )


def test_pipeline_adds_them_last_and_changes_nothing_else(tmp_path, evidence_validator):
    with_dir = tmp_path / "with"
    shutil.copytree(EXAMPLE_DIR, with_dir)
    without_dir = tmp_path / "without"
    shutil.copytree(EXAMPLE_DIR, without_dir)
    inc = json.loads((without_dir / "incident.json").read_text())
    assert inc["metrics"], "the example should carry spanmetrics peaks"
    del inc["metrics"]
    (without_dir / "incident.json").write_text(json.dumps(inc))

    with_doc = _build(with_dir, tmp_path, "run-with")
    without_doc = _build(without_dir, tmp_path, "run-without")
    assert not list(evidence_validator.iter_errors(with_doc))

    kinds = [f["kind"] for f in with_doc["facts"]]
    n_metric = sum(k.startswith("metric.") for k in kinds)
    # checkoutservice and frontend have both peaks, productcatalogservice only p95
    assert n_metric == 5
    assert all(k.startswith("metric.") for k in kinds[-n_metric:])  # last, after everything
    assert not any(k.startswith("metric.") for k in kinds[:-n_metric])

    def strip(doc):
        return [(f["kind"], f["subject"], f["text"]) for f in doc["facts"]]

    assert strip(with_doc)[:-n_metric] == strip(without_doc)
    for key in ("cause_scores", "decide", "runbook_hits", "similar_incidents", "groups"):
        assert with_doc["extra"][key] == without_doc["extra"][key], key

    lines = [
        json.loads(x) for x in (tmp_path / "run-with" / "runlog.jsonl").read_text().splitlines()
    ]
    logged = {ln["evidence_id"] for ln in lines if ln["component"] == "evidence"}
    metric_ids = {f["evidence_id"] for f in with_doc["facts"] if f["kind"].startswith("metric.")}
    assert metric_ids <= logged
