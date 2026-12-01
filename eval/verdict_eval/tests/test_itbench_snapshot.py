import json
from datetime import UTC, datetime

import pytest
from itbench_fixtures import CANARY
from verdict_eval.itbench.snapshot import Snapshot


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    return Snapshot.open(itbench_scenario, tmp_path / "cache")


def test_indexes_every_table(snap):
    for table, n in {"objects": 7, "events": 2, "logs": 9, "spans": 4, "alerts": 3}.items():
        assert snap.query(f"SELECT count(*) AS n FROM {table}")[0]["n"] == n
    assert snap.query("SELECT count(*) AS n FROM metrics")[0]["n"] == 30


def test_window_from_alert_filenames(snap):
    assert snap.start == datetime(2026, 3, 12, 21, 30, tzinfo=UTC)
    assert snap.end == datetime(2026, 3, 12, 21, 40, 0, 500000, tzinfo=UTC)
    assert snap.namespace == "otel-demo"


def test_timestamps_are_epoch_seconds(snap):
    row = snap.query("SELECT ts FROM events WHERE reason = 'BackOff'")[0]
    assert row["ts"] == datetime(2026, 3, 12, 21, 36, tzinfo=UTC).timestamp()


def test_multiline_quoted_field(snap):
    sql = "SELECT status_message FROM spans WHERE span_name = ?"
    msg = snap.query(sql, ("/oteldemo.CartService/GetCart",))
    assert msg[0]["status_message"] == 'rpc error:\n\tstatus = "UNAVAILABLE"'
    body = snap.query("SELECT body FROM logs WHERE service_name = 'frontend'")[0]["body"]
    assert body == "fe says\nsecond line"


def test_metric_labels_from_extra_columns(snap):
    rows = snap.query(
        "SELECT labels FROM metrics WHERE metric_name = 'traces_span_metrics_calls_total' LIMIT 1"
    )
    labels = json.loads(rows[0]["labels"])
    assert labels["service_name"] == "frontend"
    assert labels["status_code"] in ("STATUS_CODE_ERROR", "STATUS_CODE_UNSET")
    assert "bucket_le" not in labels  # empty cells are dropped
    pod = snap.query("SELECT labels FROM metrics WHERE metric_name LIKE 'container_%' LIMIT 1")
    expected = {"pod_name": "cart-7d4b9c-x2k1p", "namespace": "otel-demo"}
    assert json.loads(pod[0]["labels"]) == expected


def test_index_reused_second_open(itbench_scenario, tmp_path):
    first = Snapshot.open(itbench_scenario, tmp_path / "cache")
    mtime = first.db_path.stat().st_mtime_ns
    second = Snapshot.open(itbench_scenario, tmp_path / "cache")
    assert second.db_path == first.db_path
    assert second.db_path.stat().st_mtime_ns == mtime


def test_ground_truth_file_never_indexed(snap):
    dump = "\n".join(snap.dump_all_text())
    assert "cart line 1" in dump  # the dump really covers the data
    assert CANARY not in dump


def test_scenario_dir_named_ground_truth_refused(tmp_path):
    bad = tmp_path / "ground_truth"
    bad.mkdir()
    with pytest.raises(PermissionError):
        Snapshot.open(bad, tmp_path / "cache")


def test_missing_required_file_raises(itbench_scenario, tmp_path):
    (itbench_scenario / "otel_traces_raw.tsv").unlink()
    with pytest.raises(FileNotFoundError, match="otel_traces_raw.tsv"):
        Snapshot.open(itbench_scenario, tmp_path / "cache2")
