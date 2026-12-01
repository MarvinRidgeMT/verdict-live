import json

from postmortem.build import build_postmortem
from postmortem.citations import check
from postmortem.load import load_run, read_runlog
from postmortem.render import to_json, to_markdown

NOW = "2026-12-03T15:00:00.000Z"
HEADINGS = [
    "## 1. Summary",
    "## 2. Impact",
    "## 3. Timeline",
    "## 4. Root cause",
    "## 5. Resolution",
    "## 6. What went well and what didn't",
    "## 7. Follow-ups",
    "## 8. Evidence index",
]


def _md(run_dir):
    bundle = load_run(run_dir)
    pm = build_postmortem(bundle, now=NOW)
    known = {x["evidence_id"] for x in read_runlog(run_dir / "runlog.jsonl", pm.incident_id)}
    return pm, to_markdown(pm), known


def test_markdown_has_eight_sections_in_order(run_dir):
    _, md, _ = _md(run_dir)
    positions = [md.index(h) for h in HEADINGS]
    assert positions == sorted(positions)


def test_markdown_passes_the_citation_check(run_dir):
    _, md, known = _md(run_dir)
    assert check(md, known) == []


def test_markdown_with_human_input_passes_and_shows_checks(human_run_dir):
    _, md, known = _md(human_run_dir)
    assert check(md, known) == []
    assert "| human (chat) |" in md
    assert "**contradicted**" in md


def test_timeline_table_and_diff_block(run_dir):
    _, md, _ = _md(run_dir)
    assert "| Time (UTC) | Source | What happened | Evidence |" in md
    assert "```diff\n--- a/platform/manifests/boutique/cartservice.yaml" in md


def test_evidence_index_links_to_runlog_lines(run_dir):
    _, md, _ = _md(run_dir)
    assert "[runlog.jsonl line " in md
    assert "](runlog.jsonl#L" in md


def test_table_cells_escape_pipes(run_dir):
    doc = json.loads((run_dir / "incident.json").read_text())
    doc["alerts"][0]["annotations"]["summary"] = "a | b"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    _, md, known = _md(run_dir)
    assert "a \\| b" in md
    assert check(md, known) == []


def test_json_has_same_data_with_utc_times(run_dir):
    pm, _, _ = _md(run_dir)
    doc = to_json(pm)
    assert doc["incident_id"] == "inc-3f9a1c0b7e2d"
    assert doc["generated_at"] == NOW
    assert set(doc) >= {
        "summary",
        "impact",
        "timeline",
        "root_cause",
        "resolution",
        "went_well",
        "went_badly",
        "follow_ups",
        "evidence_index",
        "diff",
    }
    assert all(row["ts"].endswith("Z") for row in doc["timeline"])
    json.dumps(doc)  # serializable
