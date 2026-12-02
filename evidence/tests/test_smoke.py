import json

import pytest

from evidence import smoke


def _report(tmp_path, jobs, **kw):
    return smoke.run_report(
        jobs, out_json=tmp_path / "smoke.json", out_md=tmp_path / "smoke.md", **kw
    )


def test_report_one_cold_and_three_warm_uncached_calls_per_job(fake_sie, tmp_path):
    jobs = ["embed", "rerank", "extract", "relex", "decide", "guard", "guard_second"]
    rows = _report(tmp_path, jobs)
    assert [r["job"] for r in rows] == jobs
    for r in rows:
        assert r["ok"], r
        assert r["cold_ms"] is not None and len(r["warm_ms"]) == 3
        assert r["warm_median_ms"] == sorted(r["warm_ms"])[1]
        assert r["shape"] and r["example"] and r["args"]
    assert len(fake_sie.calls) == 4 * len(jobs)  # distinct inputs: nothing served from cache


def test_report_passes_documented_args(fake_sie, tmp_path):
    _report(tmp_path, ["relex", "guard"])
    relex_kw, guard_kw = fake_sie.kwargs[0], fake_sie.kwargs[-1]
    assert relex_kw["options"]["relation_labels"]
    assert guard_kw == {
        "labels": ["safe", "unsafe"],
        "options": {"classification_task": "prompt_safety"},
    }


def test_failed_job_is_reported_not_raised(fake_sie, tmp_path):
    fake_sie.fail.add("score")
    rows = _report(tmp_path, ["rerank", "embed"])
    assert rows[0]["ok"] is False and "fake score down" in rows[0]["error"]
    assert rows[1]["ok"] is True


def test_budget_stop_skips_remaining_calls(fake_sie, tmp_path):
    rows = _report(tmp_path, ["embed", "rerank"], max_usd=1e-12)
    assert rows[0]["ok"] is True and len(rows[0]["warm_ms"]) == 0  # first call only
    assert rows[1]["ok"] is False and "budget" in rows[1]["error"]
    assert fake_sie.calls == ["encode"]


def test_writes_json_and_markdown_and_keeps_handwritten_text(fake_sie, tmp_path):
    md = tmp_path / "smoke.md"
    md.write_text(f"# Title\n\nhand notes\n\n{smoke.BEGIN}\nold table\n{smoke.END}\n\nmore notes\n")
    _report(tmp_path, ["embed"])
    text = md.read_text()
    assert "hand notes" in text and "more notes" in text and "old table" not in text
    assert "| embed |" in text and "BAAI/bge-m3" in text
    data = json.loads((tmp_path / "smoke.json").read_text())
    assert data["rows"][0]["job"] == "embed" and "total_cost_usd_est" in data


def test_shape_summarises_vectors_and_records():
    assert smoke.shape({"dense": [0.1] * 1024}) == "{dense: list[1024] of float}"
    assert smoke.shape([{"label": "a", "score": 0.5}]) == "list[1] of {label: str, score: float}"
    assert smoke.shape("Safety: Safe") == "str"


def test_example_truncates_long_lists():
    out = smoke.example({"dense": [0.5] * 1024, "label": "x"})
    assert "1021 more" in out and len(out) < 400


def test_shape_and_example_drop_billing_metadata():
    raw = {
        "entities": [],
        "model": "m",
        "id": "item-0",
        "request": {"usage": {"credits_charged": 1}},
        "gateway_timing": {"publish_ms": 1.0},
    }
    assert smoke.shape(smoke.strip_meta(raw)) == "{entities: list[0]}"
    assert "request" not in smoke.example(smoke.strip_meta(raw))


def test_rerender_rebuilds_from_cache_without_new_calls(fake_sie, tmp_path):
    _report(tmp_path, ["embed", "guard"])
    data = json.loads((tmp_path / "smoke.json").read_text())
    cold = [r["cold_ms"] for r in data["rows"]]
    n_calls = len(fake_sie.calls)
    smoke.rerender(out_json=tmp_path / "smoke.json", out_md=tmp_path / "smoke.md")
    assert len(fake_sie.calls) == n_calls  # everything came from the cache
    again = json.loads((tmp_path / "smoke.json").read_text())
    assert [r["cold_ms"] for r in again["rows"]] == cold  # measured timings kept
    assert "credits" in again["rows"][0]


def test_second_report_measures_again_instead_of_reading_the_cache(fake_sie, tmp_path):
    _report(tmp_path, ["embed"])
    _report(tmp_path, ["embed"])
    assert len(fake_sie.calls) == 8


def test_rerender_after_a_budget_stop_uses_only_measured_calls(fake_sie, tmp_path):
    _report(tmp_path, ["embed"], max_usd=1e-12)
    smoke.rerender(out_json=tmp_path / "smoke.json", out_md=tmp_path / "smoke.md")  # no crash


def test_rerender_prices_from_billed_credits(fake_sie, tmp_path, monkeypatch):
    def billed(model, items, output_types=None, is_query=None):
        fake_sie.calls.append("encode")
        req = {"id": items[0]["text"][:20], "usage": {"input_tokens": 9, "credits_charged": 1}}
        return [{"dense": [0.0], "request": req}]

    monkeypatch.setattr(fake_sie, "encode", billed)
    _report(tmp_path, ["embed"])
    smoke.rerender(out_json=tmp_path / "smoke.json", out_md=tmp_path / "smoke.md")
    row = json.loads((tmp_path / "smoke.json").read_text())["rows"][0]
    assert row["credits"] == 4 and row["cost_usd_est"] == 4 * 0.00001


def test_broken_markers_refuse_instead_of_eating_text(fake_sie, tmp_path):
    md = tmp_path / "smoke.md"
    md.write_text(f"# T\n\n{smoke.BEGIN}\nhand-written after an orphan marker\n")
    with pytest.raises(ValueError, match="marker"):
        _report(tmp_path, ["embed"])
    assert "hand-written" in md.read_text()


def test_rerender_keeps_a_row_whose_calls_are_not_cached(fake_sie, tmp_path):
    _report(tmp_path, ["embed", "rerank"])
    before = json.loads((tmp_path / "smoke.json").read_text())["rows"][1]
    for f in (tmp_path / "sie-cache" / "calls").rglob("*.json"):
        f.unlink()  # cache gone: nothing can be rebuilt
    smoke.rerender(out_json=tmp_path / "smoke.json", out_md=tmp_path / "smoke.md")
    after = json.loads((tmp_path / "smoke.json").read_text())["rows"][1]
    assert after["example"] == before["example"] and after["cost_usd_est"] == before["cost_usd_est"]
