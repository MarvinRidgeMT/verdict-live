import json
from datetime import UTC, datetime

import pytest
from itbench_fixtures import CANARY, CART_POD, FE_POD, TELEMETRY_END, write_scenario
from verdict_eval.itbench.snapshot import Snapshot


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    return Snapshot.open(itbench_scenario, tmp_path / "cache")


def test_indexes_every_table(snap):
    for table, n in {"objects": 21, "events": 6, "logs": 9, "spans": 4, "alerts": 3}.items():
        assert snap.query(f"SELECT count(*) AS n FROM {table}")[0]["n"] == n
    assert snap.query("SELECT count(*) AS n FROM metrics")[0]["n"] == 50


def test_window_starts_at_first_alert_and_ends_with_the_telemetry(snap):
    # Alert files go on after the telemetry stops (as in every real snapshot), so "now" is the
    # newest telemetry timestamp; the last alert file is kept separately.
    assert snap.start == datetime(2026, 3, 12, 21, 30, tzinfo=UTC)
    assert abs((snap.end - TELEMETRY_END).total_seconds()) < 0.001
    assert snap.alerts_end == datetime(2026, 3, 12, 21, 40, 0, 500000, tzinfo=UTC)
    assert snap.namespace == "otel-demo"


def test_single_alert_file_layout(tmp_path):
    d = write_scenario(tmp_path / "s", fmt="otel", single_alert_file=True)
    snap = Snapshot.open(d, tmp_path / "cache")
    assert snap.alerts_end == datetime(2026, 3, 12, 21, 40, 0, 500000, tzinfo=UTC)
    assert abs((snap.end - TELEMETRY_END).total_seconds()) < 0.001
    # One file: the window starts at the earliest activeAt among non-Watchdog alerts.
    assert snap.start == datetime(2026, 3, 12, 21, 35, tzinfo=UTC)
    assert snap.query("SELECT count(*) AS n FROM alerts")[0]["n"] == 2


def test_namespace_is_where_the_app_logs_are(snap):
    # kube-system has more pods than otel-demo in the fixture, as in the real snapshots.
    assert snap.namespace == "otel-demo"


def test_objects_are_normalized(snap):
    rows = snap.query(
        "SELECT kind, namespace, name, body FROM objects WHERE name = ? ORDER BY ts", (CART_POD,)
    )
    assert [(r["kind"], r["namespace"]) for r in rows] == [("Pod", "otel-demo")] * 2
    assert json.loads(rows[-1]["body"])["status"]["containerStatuses"][0]["restartCount"] == 4


def test_events_are_normalized(snap):
    row = snap.query("SELECT * FROM events WHERE reason = 'BackOff' ORDER BY ts")[0]
    assert (row["watch_type"], row["uid"] or "flat") in (
        ("ADDED", "uid-backoff"),
        ("ADDED", "flat"),
    )
    assert row["ts"] == datetime(2026, 3, 12, 21, 36, tzinfo=UTC).timestamp()
    assert (row["type"], row["message"], row["count"]) == ("Warning", "Back-off restarting", 3)
    assert (row["object_kind"], row["object_name"]) == ("Pod", CART_POD)
    assert row["namespace"] == "otel-demo"
    assert row["last_ts"] == "2026-03-12T21:36:00Z"
    assert row["source"] == "kubelet"


def test_logs_carry_pod(snap):
    log = snap.query("SELECT * FROM logs WHERE service_name = 'frontend'")[0]
    assert (log["pod"], log["namespace"], log["severity"]) == (FE_POD, "otel-demo", "INFO")


def test_spans_are_normalized(snap):
    span = snap.query("SELECT * FROM spans WHERE span_name = 'GetCart'")[0]
    assert (span["duration_ns"], span["status_code"]) == (30_000_000, "Error")
    assert span["parent_span_id"] == "2" * 16
    assert span["service_name"] == "cart"


def test_otel_spans_carry_pod_flat_spans_do_not(tmp_path):
    for fmt, pod in (("otel", CART_POD), ("flat", "")):
        snap = Snapshot.open(write_scenario(tmp_path / fmt, fmt=fmt), tmp_path / "cache")
        assert snap.query("SELECT pod FROM spans WHERE span_name = 'GetCart'")[0]["pod"] == pod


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
    assert "tags" not in labels  # the tags dict is merged, not kept as one string
    pod = snap.query("SELECT labels FROM metrics WHERE metric_name LIKE 'container_%' LIMIT 1")
    labels = json.loads(pod[0]["labels"])
    assert labels["pod_name"] == CART_POD
    assert labels["namespace"] == "otel-demo"


def test_metric_tags_merged(tmp_path):
    d = write_scenario(tmp_path / "s", fmt="otel")
    sql = "SELECT labels FROM metrics WHERE metric_name LIKE 'container_%' LIMIT 1"
    labels = json.loads(Snapshot.open(d, tmp_path / "cache").query(sql)[0]["labels"])
    assert labels["container"] == "main"
    assert labels["pod"] == CART_POD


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


def test_symlinked_input_file_pointing_outside_is_refused(itbench_scenario, tmp_path):
    outside = tmp_path / "elsewhere.tsv"
    outside.write_text((itbench_scenario / "otel_logs_raw.tsv").read_text() + CANARY + "\n")
    (itbench_scenario / "otel_logs_raw.tsv").unlink()
    (itbench_scenario / "otel_logs_raw.tsv").symlink_to(outside)
    with pytest.raises(PermissionError, match="otel_logs_raw.tsv"):
        Snapshot.open(itbench_scenario, tmp_path / "cache")


def test_symlinked_metrics_dir_is_refused(itbench_scenario, tmp_path):
    real = tmp_path / "real-metrics"
    (itbench_scenario / "metrics").rename(real)
    (itbench_scenario / "metrics").symlink_to(real, target_is_directory=True)
    with pytest.raises(PermissionError, match="metrics"):
        Snapshot.open(itbench_scenario, tmp_path / "cache")


def test_cache_is_rebuilt_when_the_snapshot_changes(itbench_scenario, tmp_path):
    first = Snapshot.open(itbench_scenario, tmp_path / "cache")
    logs = itbench_scenario / "otel_logs_raw.tsv"
    kept = [ln for ln in logs.read_text().splitlines() if "cart line 1" not in ln]
    logs.write_text("\n".join(kept) + "\n")  # drop one whole log record
    second = Snapshot.open(itbench_scenario, tmp_path / "cache")
    # Rebuilt in place: one index per scenario, never a new 1 GB file per re-download.
    assert second.db_path == first.db_path
    assert len(list((tmp_path / "cache").glob("*.sqlite"))) == 1
    count = second.query("SELECT count(*) AS n FROM logs")[0]["n"]
    assert count == first.query("SELECT count(*) AS n FROM logs")[0]["n"] - 1


def test_rejected_rows_are_counted_not_silently_dropped(itbench_scenario, tmp_path):
    logs = itbench_scenario / "otel_logs_raw.tsv"
    header = logs.read_text().splitlines()[0]
    bad = "\t".join(["not-a-time"] + ["x"] * (len(header.split("\t")) - 1))
    logs.write_text(logs.read_text() + bad + "\n")
    snap = Snapshot.open(itbench_scenario, tmp_path / "cache")
    assert snap.rejected["logs"] == 1
    assert snap.query("SELECT count(*) AS n FROM logs WHERE ts IS NULL")[0]["n"] == 0


def test_failed_build_leaves_no_temp_file(itbench_scenario, tmp_path):
    alerts = sorted((itbench_scenario / "alerts").glob("*.json"))[0]
    alerts.write_text("{not json")
    with pytest.raises(ValueError):
        Snapshot.open(itbench_scenario, tmp_path / "cache")
    assert [p.name for p in (tmp_path / "cache").iterdir() if ".tmp" in p.name] == []


def test_missing_required_columns_fail_preparation(itbench_scenario, tmp_path):
    logs = itbench_scenario / "otel_logs_raw.tsv"
    first = logs.read_text().splitlines()[0].split("\t")[0]  # keep only the timestamp column
    logs.write_text(first + "\n2026-03-12 21:31:00.0\n")
    with pytest.raises(ValueError, match="otel_logs_raw.tsv.*missing columns"):
        Snapshot.open(itbench_scenario, tmp_path / "cache")


def test_rows_without_identity_are_rejected(tmp_path):
    d = write_scenario(tmp_path / "s", fmt="flat")
    spans = d / "otel_traces_raw.tsv"
    cols = spans.read_text().splitlines()[0].split("\t")
    row = ["2026-03-12 21:38:00.0" if c == "timestamp" else "" for c in cols]
    spans.write_text(spans.read_text() + "\t".join(row) + "\n")  # no trace or span id
    snap = Snapshot.open(d, tmp_path / "cache")
    assert snap.rejected["spans"] == 1


@pytest.mark.parametrize("body", ["[]", "null", '{"object": []}', '{"kind": "Pod", "metadata": 7}'])
def test_wrongly_shaped_json_rows_are_rejected_not_crashing(tmp_path, body):
    d = write_scenario(tmp_path / "s", fmt="otel")
    for name in ("k8s_objects_raw.tsv", "k8s_events_raw.tsv"):
        f = d / name
        cols = f.read_text().splitlines()[0].split("\t")
        row = [{"Timestamp": "2026-03-12 21:31:00.0", "Body": body}.get(c, "") for c in cols]
        f.write_text(
            f.read_text() + "\t".join('"' + v.replace('"', '""') + '"' for v in row) + "\n"
        )
    snap = Snapshot.open(d, tmp_path / "cache")
    assert snap.rejected["objects"] == 1
    assert snap.rejected["events"] == 1


def test_unparseable_attributes_and_tags_are_rejected(tmp_path):
    d = write_scenario(tmp_path / "s", fmt="otel")
    logs = d / "otel_logs_raw.tsv"
    cols = logs.read_text().splitlines()[0].split("\t")
    vals = {"Timestamp": "2026-03-12 21:31:00.0", "Body": "x", "ResourceAttributes": "{'k8s.pod"}
    logs.write_text(logs.read_text() + "\t".join(vals.get(c, "") for c in cols) + "\n")
    metric = d / "metrics" / "pod_extra_raw.tsv"
    metric.write_text(
        "metric_name\ttimestamp\tvalue\tpod_name\tnamespace\ttags\n"
        "m\t2026-03-12 21:31:00.000\t1\tp\tns\t{'broken\n"
        "m\t2026-03-12 21:32:00.000\t2\tp\tns\t{}\n"
    )
    snap = Snapshot.open(d, tmp_path / "cache")
    assert snap.rejected["logs"] == 1
    assert snap.rejected["metrics"] == 1
    assert snap.query("SELECT count(*) AS n FROM metrics WHERE metric_name = 'm'")[0]["n"] == 1
