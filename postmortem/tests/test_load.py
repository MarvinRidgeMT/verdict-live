import json
from datetime import UTC, datetime

import pytest

from postmortem.cite import source_evidence
from postmortem.load import RunInputError, iso, load_run, parse_utc


def test_parse_utc_converts_offsets_to_utc():
    assert parse_utc("2026-12-03T19:34:40+05:30") == datetime(2026, 12, 3, 14, 4, 40, tzinfo=UTC)
    assert parse_utc("2026-12-03T14:01:30Z") == datetime(2026, 12, 3, 14, 1, 30, tzinfo=UTC)


def test_parse_utc_rejects_naive_timestamps():
    with pytest.raises(ValueError, match="no UTC offset"):
        parse_utc("2026-12-03T14:01:30")


def test_iso_is_utc_with_milliseconds():
    assert iso(parse_utc("2026-12-03T19:34:40.5+05:30")) == "2026-12-03T14:04:40.500Z"


def test_load_run_reads_required_and_optional_files(run_dir):
    bundle = load_run(run_dir)
    assert bundle.incident["incident_id"] == "inc-3f9a1c0b7e2d"
    assert bundle.apply["outcome"] == "verified"
    assert bundle.human is None


def test_load_run_ignores_runlog_lines_of_other_incidents(run_dir):
    bundle = load_run(run_dir)
    assert "ev-111111111111" not in {line["evidence_id"] for line in bundle.runlog}
    assert all(line["line_no"] >= 1 for line in bundle.runlog)


def test_load_run_requires_verdict(run_dir):
    (run_dir / "verdict.json").unlink()
    with pytest.raises(RunInputError, match="verdict.json"):
        load_run(run_dir)


def test_load_run_rejects_schema_invalid_incident(run_dir):
    doc = json.loads((run_dir / "incident.json").read_text())
    doc["alerts"] = []
    (run_dir / "incident.json").write_text(json.dumps(doc))
    with pytest.raises(RunInputError, match="incident.json"):
        load_run(run_dir)


def test_load_run_rejects_mismatched_incident_ids(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["incident_id"] = "inc-aaaaaaaaaaaa"
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    with pytest.raises(RunInputError, match="incident_id"):
        load_run(run_dir)


def test_source_evidence_writes_one_runlog_line_and_reuses_it(run_dir):
    first = source_evidence(load_run(run_dir), "incident")
    again = source_evidence(load_run(run_dir), "incident")
    assert first == again
    lines = [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]
    mine = [x for x in lines if x["evidence_id"] == first]
    assert len(mine) == 1
    assert mine[0]["component"] == "postmortem.source"
    assert mine[0]["tool"] == "read.incident"
    assert len(mine[0]["extra"]["sha256"]) == 64


def test_source_evidence_new_line_when_file_changes(run_dir):
    first = source_evidence(load_run(run_dir), "verify")
    (run_dir / "verify.json").write_text((run_dir / "verify.json").read_text() + "\n")
    assert source_evidence(load_run(run_dir), "verify") != first


# --- review findings ------------------------------------------------------------------


def test_runlog_line_that_is_not_an_object_is_an_input_error(run_dir):
    with (run_dir / "runlog.jsonl").open("a") as fh:
        fh.write("[1, 2]\n")
    with pytest.raises(RunInputError, match="line 14"):
        load_run(run_dir)


def test_runlog_line_missing_required_keys_is_an_input_error(run_dir):
    with (run_dir / "runlog.jsonl").open("a") as fh:
        fh.write(
            json.dumps({"incident_id": "inc-3f9a1c0b7e2d", "ts": "2026-12-03T14:00:00Z"}) + "\n"
        )
    with pytest.raises(RunInputError, match="line 14.*evidence_id"):
        load_run(run_dir)


def test_approval_record_needs_approved_by_and_at(run_dir):
    doc = json.loads((run_dir / "approval.json").read_text())
    del doc["by"]
    (run_dir / "approval.json").write_text(json.dumps(doc))
    with pytest.raises(RunInputError, match="approval.json.*by"):
        load_run(run_dir)


def test_apply_record_needs_outcome_contract_and_ended(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    del doc["ended"]
    (run_dir / "apply.json").write_text(json.dumps(doc))
    with pytest.raises(RunInputError, match="apply.json.*ended"):
        load_run(run_dir)


def test_null_extra_on_a_source_line_is_tolerated(run_dir):
    line = json.loads((run_dir / "runlog.jsonl").read_text().splitlines()[0])
    line.update(component="postmortem.source", tool="read.incident", extra=None)
    with (run_dir / "runlog.jsonl").open("a") as fh:
        fh.write(json.dumps(line) + "\n")
    assert source_evidence(load_run(run_dir), "incident").startswith("ev-")


@pytest.mark.parametrize(
    "forbidden", ["faults/ground_truth", "faults/heldout", "faults/.runs", "results"]
)
def test_ground_truth_paths_are_refused(forbidden):
    from postmortem.load import REPO_ROOT

    with pytest.raises(RunInputError, match="refusing"):
        load_run(REPO_ROOT / forbidden / "inc-3f9a1c0b7e2d")


def test_verify_json_with_extra_producer_fields_is_accepted(run_dir):
    # P3's verify writes history/reason/targets/... that contracts/verify.schema.json forbids.
    doc = json.loads((run_dir / "verify.json").read_text())
    doc.update(history=[], reason=None, targets=["Deployment/boutique/cartservice"])
    (run_dir / "verify.json").write_text(json.dumps(doc))
    assert load_run(run_dir).verify["pass"] is True


def test_verify_json_missing_pass_is_an_input_error(run_dir):
    doc = json.loads((run_dir / "verify.json").read_text())
    del doc["pass"]
    (run_dir / "verify.json").write_text(json.dumps(doc))
    with pytest.raises(RunInputError, match="verify.json.*pass"):
        load_run(run_dir)
