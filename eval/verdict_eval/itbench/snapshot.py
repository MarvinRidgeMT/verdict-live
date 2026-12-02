"""Index one ITBench-AA scenario snapshot into SQLite, once, for the offline tools.

Reads only the snapshot's evidence files (an allowlist), never ``ground_truth*``:
- alerts: ``alerts/alerts_at_<YYYY-MM-DDTHH-MM-SS.ffffff>.json`` (one file a minute) or a single
  ``alerts_in_alerting_state_<YYYY-MM-DDTHHMMSS.ffffff>Z.json`` (Scenario-11)
- ``k8s_objects_raw.tsv``, ``k8s_events_raw.tsv``, ``otel_logs_raw.tsv``,
  ``otel_traces_raw.tsv``: tab-separated, CSV-quoted (multi-line cells occur), in either of the
  two formats handled by ``normalize``
- ``metrics/*_raw.tsv``: ``metric_name, timestamp, value`` then label columns

Every table has ``ts`` (epoch seconds, UTC). ``start`` is the first alert file (a single file:
the earliest non-Watchdog ``activeAt``). ``end``, which offline tools treat as "now", is the
newest telemetry row: in 39 of the 40 public scenarios the alert files go on 5-47 minutes after
the metrics, logs, traces, events and objects stop, and a clock at the last alert file would
leave the tools' default "last 15 minutes" windows empty. ``alerts_end`` keeps the last alert file.
Layout: https://huggingface.co/datasets/ArtificialAnalysis/ITBench-AA (revision in
docs/eval/itbench.md).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp_read.timeutil import now_utc
from verdict_eval.itbench import normalize as nz

INDEX_VERSION = "5"  # bump on any change to what is indexed
BATCH = 5000
TSV_FILES = {
    "objects": "k8s_objects_raw.tsv",
    "events": "k8s_events_raw.tsv",
    "logs": "otel_logs_raw.tsv",
    "spans": "otel_traces_raw.tsv",
}
INDEXES = (
    "CREATE INDEX objects_k ON objects(kind, namespace, name, ts)",
    "CREATE INDEX events_t ON events(namespace, ts)",
    "CREATE INDEX logs_p ON logs(pod, ts)",
    "CREATE INDEX spans_s ON spans(service_name, ts)",
    "CREATE INDEX spans_t ON spans(trace_id)",
    "CREATE INDEX metrics_n ON metrics(metric_name, ts)",
)
_ALERTS_AT = re.compile(r"alerts_at_(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})(?:\.(\d+))?\.json$")
_ALERTS_IN = re.compile(
    r"alerts_in_alerting_state_(\d{4}-\d{2}-\d{2})T(\d{2})(\d{2})(\d{2})(?:\.(\d+))?Z?\.json$"
)
NOISE_ALERTS = frozenset({"Watchdog"})

csv.field_size_limit(sys.maxsize)


def _alert_file_time(name: str) -> datetime | None:
    m = _ALERTS_AT.search(name) or _ALERTS_IN.search(name)
    if not m:
        return None
    day, hh, mm, ss, frac = m.groups()
    dt = datetime.fromisoformat(f"{day} {hh}:{mm}:{ss}").replace(tzinfo=UTC)
    return dt.replace(microsecond=int((frac or "0")[:6].ljust(6, "0")))


def _refuse_ground_truth(path: Path) -> None:
    if any(part.lower().startswith("ground_truth") for part in path.parts):
        raise PermissionError(f"refusing to read ground-truth path {path}")


def _rows(path: Path) -> Iterator[list[str]]:
    _refuse_ground_truth(path)
    with path.open(newline="", encoding="utf-8", errors="replace") as fh:
        yield from csv.reader(fh, delimiter="\t")


def _batched(it: Iterable[Any]) -> Iterator[list[Any]]:
    batch = []
    for item in it:
        batch.append(item)
        if len(batch) >= BATCH:
            yield batch
            batch = []
    if batch:
        yield batch


def _load_table(db: sqlite3.Connection, table: str, path: Path) -> None:
    cols = nz.COLUMNS[table]
    db.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    rows = _rows(path)
    header = next(rows, [])
    norm = nz.NORMALIZERS[table](header)
    marks = ", ".join("?" * len(cols))
    for batch in _batched(n for n in (norm(r) for r in rows if r) if n is not None):
        db.executemany(f"INSERT INTO {table} VALUES ({marks})", batch)


def _load_metrics(db: sqlite3.Connection, files: list[Path]) -> None:
    db.execute("CREATE TABLE metrics (metric_name TEXT, ts REAL, value REAL, labels TEXT)")

    def records(path: Path) -> Iterator[tuple[Any, ...]]:
        rows = _rows(path)
        names = next(rows, [])[3:]
        for r in rows:
            if len(r) < 3:
                continue
            try:
                value = float(r[2])
            except ValueError:
                continue
            labels = nz.metric_labels(names, r[3:])
            yield (r[0], nz.parse_ts(r[1]), value, json.dumps(labels, sort_keys=True))

    for path in files:
        for batch in _batched(records(path)):
            db.executemany("INSERT INTO metrics VALUES (?, ?, ?, ?)", batch)


def _alert_files(scenario_dir: Path) -> list[tuple[datetime, Path]]:
    candidates = [*scenario_dir.glob("alerts/*.json"), *scenario_dir.glob("alerts_*.json")]
    found = [(t, p) for p in candidates if (t := _alert_file_time(p.name)) is not None]
    if not found:
        raise FileNotFoundError(f"{scenario_dir}: no alert files")
    return sorted(found)


def _load_alerts(db: sqlite3.Connection, files: list[tuple[datetime, Path]]) -> None:
    db.execute("CREATE TABLE alerts (ts REAL, alertname TEXT, state TEXT, body TEXT)")
    for at, path in files:
        _refuse_ground_truth(path)
        items = nz.alert_items(json.loads(path.read_text()))
        rows = [
            (
                at.timestamp(),
                (a.get("labels") or {}).get("alertname"),
                a.get("state"),
                json.dumps(a),
            )
            for a in items
        ]
        db.executemany("INSERT INTO alerts VALUES (?, ?, ?, ?)", rows)


def _telemetry_end(db: sqlite3.Connection) -> datetime | None:
    newest = [db.execute(f"SELECT max(ts) FROM {t}").fetchone()[0] for t in (*TSV_FILES, "metrics")]
    newest = [t for t in newest if t is not None]
    return datetime.fromtimestamp(max(newest), UTC) if newest else None


def _window(db: sqlite3.Connection, files: list[tuple[datetime, Path]]) -> dict[str, str]:
    start, alerts_end = files[0][0], files[-1][0]
    if start == alerts_end:
        active = [
            nz.parse_ts(json.loads(body).get("activeAt", "").replace("Z", ""))
            for name, body in db.execute("SELECT alertname, body FROM alerts")
            if name not in NOISE_ALERTS
        ]
        active = [a for a in active if a is not None]
        if active:
            start = datetime.fromtimestamp(min(active), UTC)
    end = _telemetry_end(db) or alerts_end
    return {
        "start": min(start, end).isoformat(),
        "end": end.isoformat(),
        "alerts_end": alerts_end.isoformat(),
    }


def _build(scenario_dir: Path, db_path: Path) -> None:
    for name in TSV_FILES.values():
        if not (scenario_dir / name).is_file():
            raise FileNotFoundError(f"{scenario_dir}: missing {name}")
    alert_files = _alert_files(scenario_dir)
    tmp = db_path.with_suffix(f".tmp{os.getpid()}")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        for table, name in TSV_FILES.items():
            _load_table(db, table, scenario_dir / name)
        _load_metrics(db, sorted((scenario_dir / "metrics").glob("*_raw.tsv")))
        _load_alerts(db, alert_files)
        for stmt in INDEXES:
            db.execute(stmt)
        # Metrics whose files lost the labels that tell series apart (the flat scenarios drop
        # e.g. the container label): one label set, one timestamp, several values. Their values
        # can't be evaluated honestly, so the offline Prometheus refuses them.
        db.execute(
            "CREATE TABLE mixed_metrics AS SELECT DISTINCT metric_name FROM ("
            "SELECT metric_name FROM metrics GROUP BY metric_name, labels, ts "
            "HAVING count(DISTINCT value) > 1)"
        )
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        db.executemany("INSERT INTO meta VALUES (?, ?)", list(_window(db, alert_files).items()))
        db.commit()
    finally:
        db.close()
    os.replace(tmp, db_path)


@dataclass
class Snapshot:
    """Read-only view of one indexed scenario."""

    db_path: Path
    start: datetime
    end: datetime
    alerts_end: datetime
    namespace: str
    mixed_metrics: frozenset[str]
    _db: sqlite3.Connection

    @classmethod
    def open(cls, scenario_dir: Path, cache_dir: Path) -> Snapshot:
        scenario_dir = Path(scenario_dir).resolve()
        _refuse_ground_truth(scenario_dir)
        key = hashlib.sha256(f"{INDEX_VERSION}:{scenario_dir}".encode()).hexdigest()[:16]
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        db_path = cache_dir / f"{key}.sqlite"
        if not db_path.is_file():
            _build(scenario_dir, db_path)
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        db.row_factory = sqlite3.Row
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        # The application namespace: where most application logs come from (pods alone would
        # pick kube-system, which runs more pods than the demo app in these snapshots).
        ns = (
            db.execute(
                "SELECT namespace, count(*) AS n FROM logs WHERE namespace != '' "
                "GROUP BY namespace ORDER BY n DESC LIMIT 1"
            ).fetchone()
            or db.execute(
                "SELECT namespace, count(*) AS n FROM objects WHERE kind = 'Pod' "
                "GROUP BY namespace ORDER BY n DESC LIMIT 1"
            ).fetchone()
        )
        return cls(
            db_path=db_path,
            start=datetime.fromisoformat(meta["start"]),
            end=datetime.fromisoformat(meta["end"]),
            alerts_end=datetime.fromisoformat(meta["alerts_end"]),
            mixed_metrics=frozenset(
                r[0] for r in db.execute("SELECT metric_name FROM mixed_metrics")
            ),
            namespace=ns["namespace"] if ns else "default",
            _db=db,
        )

    def require_frozen_clock(self) -> None:
        """Readers whose answers depend on "now" (verdict-read asks for "the last N minutes")
        call this: outside ``frozen_clock(snap.end)`` those windows fall on today, and the
        empty answers would look like evidence of absence."""
        if abs((now_utc() - self.end).total_seconds()) > 1.0:
            raise RuntimeError(
                "offline snapshot readers must run inside mcp_read.timeutil.frozen_clock(snap.end)"
            )

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return self._db.execute(sql, params).fetchall()

    def dump_all_text(self) -> Iterator[str]:
        """Every stored cell as text (for leak tests)."""
        sql = "SELECT name FROM sqlite_master WHERE type='table'"
        for table in [r["name"] for r in self.query(sql)]:
            for row in self._db.execute(f"SELECT * FROM {table}"):
                yield "\t".join("" if v is None else str(v) for v in row)
