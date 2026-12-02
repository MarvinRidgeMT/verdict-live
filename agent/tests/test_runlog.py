import json

from verdict_common.ids import is_valid_id


def test_log_returns_evidence_id_and_writes_a_valid_line(run_log) -> None:
    eid = run_log.log(component="route", tier="1", ok=True, result_summary="x" * 400)
    assert eid.startswith("ev-") and is_valid_id(eid)
    [line] = [json.loads(ln) for ln in run_log.path.read_text().splitlines()]
    assert line["evidence_id"] == eid
    assert line["schema_version"] == "1.0"
    assert len(line["result_summary"]) == 300
    assert run_log.ids() == {eid}
