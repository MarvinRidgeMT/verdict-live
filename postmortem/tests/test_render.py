import json

from postmortem.load import load_run
from postmortem.pipeline import generate

NOW = "2026-12-03T15:00:00.000Z"


def _gen(run_dir):
    return generate(load_run(run_dir), now=NOW)


def test_markdown_passes_the_claim_check(run_dir):
    assert _gen(run_dir).doc["claim_check"] == {"passed": True, "failures": []}


def test_markdown_with_human_input_passes_and_shows_checks(human_run_dir):
    result = _gen(human_run_dir)
    assert result.doc["claim_check"]["passed"] is True
    assert "| human (chat) |" in result.markdown
    assert "**contradicted**" in result.markdown


def test_verdict_table_timeline_table_and_diff_block(run_dir):
    md = _gen(run_dir).markdown
    assert "| Field | Value | Evidence |" in md
    assert "| Time (UTC) | Source | What happened | Evidence |" in md
    assert "````diff\n--- a/platform/manifests/boutique/cartservice.yaml" in md


def test_evidence_index_links_to_runlog_lines(run_dir):
    md = _gen(run_dir).markdown
    assert "| Evidence id | Component | Tool | Args digest | Run-log line |" in md
    assert "](runlog.jsonl#L" in md


def test_table_cells_escape_pipes(run_dir):
    doc = json.loads((run_dir / "incident.json").read_text())
    doc["alerts"][0]["annotations"]["summary"] = "a | b"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    result = _gen(run_dir)
    assert "a \\| b" in result.markdown
    assert result.doc["claim_check"]["passed"] is True


def test_json_has_same_data_with_utc_times(run_dir):
    doc = _gen(run_dir).doc
    assert doc["incident_id"] == "inc-3f9a1c0b7e2d"
    assert doc["generated_at"] == NOW
    assert all(row["ts"].endswith("Z") for row in doc["timeline"])
    assert doc["resolution"]["diff"].startswith("--- a/platform/manifests/")
    json.dumps(doc)  # serializable
