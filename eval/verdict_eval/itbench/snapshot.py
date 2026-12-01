"""Index one ITBench-AA scenario snapshot into SQLite, once, for the offline tools.

Reads only the snapshot's evidence files (an allowlist), never ``ground_truth*``:
- ``alerts/alerts_at_<YYYY-MM-DDTHH-MM-SS.ffffff>.json``: the firing alerts each minute
- ``k8s_objects_raw.tsv``, ``k8s_events_raw.tsv``, ``otel_logs_raw.tsv``,
  ``otel_traces_raw.tsv``: tab-separated, CSV-quoted (multi-line cells occur)
- ``metrics/*_raw.tsv``: ``metric_name, timestamp, value`` then label columns

Every table gets ``ts`` (epoch seconds, UTC) next to the raw ``timestamp`` column. The
snapshot's window is first..last alert file; offline tools treat its end as "now".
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

INDEX_VERSION = "1"
BATCH = 5000
TSV_TABLES = {
    "objects": "k8s_objects_raw.tsv",
    "events": "k8s_events_raw.tsv",
    "logs": "otel_logs_raw.tsv",
    "spans": "otel_traces_raw.tsv",
}
INDEXES = (
    "CREATE INDEX objects_k ON objects(object_kind, namespace, object_name, ts)",
    "CREATE INDEX events_t ON events(namespace, ts)",
    "CREATE INDEX logs_p ON logs(k8s_pod_name, ts)",
    "CREATE INDEX spans_s ON spans(service_name, ts)",
    "CREATE INDEX spans_t ON spans(trace_id)",
    "CREATE INDEX metrics_n ON metrics(metric_name, ts)",
)
_ALERT_FILE = re.compile(r"alerts_at_(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:\.\d+)?)\.json$")
_IDENT = re.compile(r"[^a-z0-9_]")

csv.field_size_limit(sys.maxsize)


def parse_ts(text: str | None) -> float | None:
    """``2026-03-12 21:29:18.963876394`` (UTC, nanoseconds) -> epoch seconds."""
    if not text:
        return None
    head, _, frac = text.strip().partition(".")
    try:
        dt = datetime.fromisoformat(head.replace("T", " ")).replace(tzinfo=UTC)
    except ValueError:
        return None
    return dt.timestamp() + (float("0." + frac) if frac.isdigit() else 0.0)


def _alert_file_time(name: str) -> datetime | None:
    m = _ALERT_FILE.search(name)
    if not m:
        return None
    day, _, clock = m.group(1).partition("T")
    hms, _, frac = clock.partition(".")
    dt = datetime.fromisoformat(f"{day} {hms.replace('-', ':')}").replace(tzinfo=UTC)
    return dt.replace(microsecond=int(frac[:6].ljust(6, "0")) if frac else 0)


def _ident(name: str) -> str:
    out = _IDENT.sub("_", name.strip().lower())
    return out if out and out not in ("ts",) else f"c_{out}"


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


def _load_tsv(db: sqlite3.Connection, table: str, path: Path) -> None:
    rows = _rows(path)
    header = [_ident(h) for h in next(rows)]
    if "timestamp" not in header:
        raise ValueError(f"{path.name}: no timestamp column")
    ts_at = header.index("timestamp")
    cols = ", ".join(f'"{c}" TEXT' for c in header)
    db.execute(f"CREATE TABLE {table} (ts REAL, {cols})")
    marks = ", ".join("?" * (len(header) + 1))
    width = len(header)

    def fit(row: list[str]) -> list[Any]:
        row = (row + [""] * width)[:width]
        return [parse_ts(row[ts_at]), *row]

    for batch in _batched(fit(r) for r in rows if r):
        db.executemany(f"INSERT INTO {table} VALUES ({marks})", batch)


def _load_metrics(db: sqlite3.Connection, files: list[Path]) -> None:
    db.execute("CREATE TABLE metrics (metric_name TEXT, ts REAL, value REAL, labels TEXT)")

    def records(path: Path) -> Iterator[tuple[Any, ...]]:
        rows = _rows(path)
        header = next(rows)
        label_names = header[3:]
        for r in rows:
            if len(r) < 3:
                continue
            try:
                value = float(r[2])
            except ValueError:
                continue
            labels = {k: v for k, v in zip(label_names, r[3:], strict=False) if v != ""}
            yield (r[0], parse_ts(r[1]), value, json.dumps(labels, sort_keys=True))

    for path in files:
        for batch in _batched(records(path)):
            db.executemany("INSERT INTO metrics VALUES (?, ?, ?, ?)", batch)


def _load_alerts(db: sqlite3.Connection, files: list[tuple[datetime, Path]]) -> None:
    db.execute("CREATE TABLE alerts (ts REAL, alertname TEXT, state TEXT, body TEXT)")
    for at, path in files:
        _refuse_ground_truth(path)
        items = json.loads(path.read_text())
        dump = json.dumps
        rows = [
            (at.timestamp(), (a.get("labels") or {}).get("alertname"), a.get("state"), dump(a))
            for a in items
            if isinstance(a, dict)
        ]
        db.executemany("INSERT INTO alerts VALUES (?, ?, ?, ?)", rows)


def _alert_files(scenario_dir: Path) -> list[tuple[datetime, Path]]:
    found = []
    for path in (scenario_dir / "alerts").glob("alerts_at_*.json"):
        at = _alert_file_time(path.name)
        if at is not None:
            found.append((at, path))
    if not found:
        raise FileNotFoundError(f"{scenario_dir}: no alerts/alerts_at_*.json files")
    return sorted(found)


def _build(scenario_dir: Path, db_path: Path) -> None:
    for name in TSV_TABLES.values():
        if not (scenario_dir / name).is_file():
            raise FileNotFoundError(f"{scenario_dir}: missing {name}")
    alerts = _alert_files(scenario_dir)
    tmp = db_path.with_suffix(f".tmp{os.getpid()}")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        for table, name in TSV_TABLES.items():
            _load_tsv(db, table, scenario_dir / name)
        _load_metrics(db, sorted((scenario_dir / "metrics").glob("*_raw.tsv")))
        _load_alerts(db, alerts)
        for stmt in INDEXES:
            db.execute(stmt)
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        db.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [("start", alerts[0][0].isoformat()), ("end", alerts[-1][0].isoformat())],
        )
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
    namespace: str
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
        ns = db.execute(
            "SELECT namespace, count(*) AS n FROM objects WHERE object_kind = 'Pod' "
            "GROUP BY namespace ORDER BY n DESC LIMIT 1"
        ).fetchone()
        return cls(
            db_path=db_path,
            start=datetime.fromisoformat(meta["start"]),
            end=datetime.fromisoformat(meta["end"]),
            namespace=ns["namespace"] if ns else "default",
            _db=db,
        )

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return self._db.execute(sql, params).fetchall()

    def dump_all_text(self) -> Iterator[str]:
        """Every stored cell as text (for leak tests)."""
        sql = "SELECT name FROM sqlite_master WHERE type='table'"
        tables = [r["name"] for r in self.query(sql)]
        for table in tables:
            for row in self._db.execute(f"SELECT * FROM {table}"):
                yield "\t".join("" if v is None else str(v) for v in row)
