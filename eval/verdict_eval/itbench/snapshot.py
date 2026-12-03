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
import fcntl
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

INDEX_VERSION = "6"  # bump on any change to what is indexed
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
    "CREATE INDEX spans_e ON spans(status_code, trace_id)",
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


def _check_input(root: Path, path: Path) -> Path:
    """An evidence file must be a regular file inside the scenario folder: no symlinks (which
    could point at the answers or anywhere else) and no ground-truth path."""
    _refuse_ground_truth(path)
    rel = path.relative_to(root) if path.is_relative_to(root) else path
    if path.is_symlink() or any(p.is_symlink() for p in path.parents if p.is_relative_to(root)):
        raise PermissionError(f"refusing symlinked input {rel}")
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise PermissionError(f"refusing input outside the scenario folder: {rel}")
    if not resolved.is_file():
        raise FileNotFoundError(f"{root}: missing {rel}")
    return resolved


def _inputs(root: Path) -> dict[str, Any]:
    """Every evidence file, checked. ``alerts`` and ``metrics`` must be real folders."""
    for folder in ("alerts", "metrics"):
        if (root / folder).is_symlink():
            raise PermissionError(f"refusing symlinked folder {folder}")
    tsv = {table: _check_input(root, root / name) for table, name in TSV_FILES.items()}
    metrics = [_check_input(root, p) for p in sorted((root / "metrics").glob("*_raw.tsv"))]
    candidates = [*root.glob("alerts/*.json"), *root.glob("alerts_*.json")]
    alerts = sorted(
        (t, _check_input(root, p)) for p in candidates if (t := _alert_file_time(p.name))
    )
    if not alerts:
        raise FileNotFoundError(f"{root}: no alert files")
    return {"tsv": tsv, "metrics": metrics, "alerts": alerts}


def _fingerprint(root: Path, inputs: dict[str, Any]) -> str:
    """Index version, folder, and every input's name, size and mtime: a re-downloaded or edited
    snapshot is re-indexed instead of being served stale evidence."""
    files = [*inputs["tsv"].values(), *inputs["metrics"], *(p for _, p in inputs["alerts"])]
    h = hashlib.sha256(f"{INDEX_VERSION}:{root}".encode())
    for p in sorted(files):
        st = p.stat()
        h.update(f"|{p.relative_to(root)}:{st.st_size}:{st.st_mtime_ns}".encode())
    return h.hexdigest()[:16]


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


def _load_table(db: sqlite3.Connection, table: str, path: Path) -> int:
    """Load one TSV; return how many rows were rejected (unparseable, or no timestamp)."""
    cols = nz.COLUMNS[table]
    db.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    rows = _rows(path)
    header = next(rows, [])
    missing = nz.missing_columns(table, header)
    if missing:
        raise ValueError(f"{path.name}: missing columns {', '.join(missing)}")
    norm = nz.NORMALIZERS[table](header)
    marks = ", ".join("?" * len(cols))
    rejected = 0

    def good() -> Iterator[tuple[Any, ...]]:
        nonlocal rejected
        for r in rows:
            if not r:
                continue
            n = norm(r)
            if n is None or n[0] is None or not nz.has_identity(table, n):
                rejected += 1
                continue
            yield n

    for batch in _batched(good()):
        db.executemany(f"INSERT INTO {table} VALUES ({marks})", batch)
    return rejected


def _load_metrics(db: sqlite3.Connection, files: list[Path]) -> int:
    """Load every metrics file; return how many rows were rejected."""
    db.execute("CREATE TABLE metrics (metric_name TEXT, ts REAL, value REAL, labels TEXT)")
    rejected = 0

    def records(path: Path) -> Iterator[tuple[Any, ...]]:
        nonlocal rejected
        rows = _rows(path)
        header = next(rows, [])
        if header[:3] != ["metric_name", "timestamp", "value"]:
            raise ValueError(f"{path.name}: expected columns metric_name, timestamp, value first")
        names = header[3:]
        for r in rows:
            if not r:
                continue
            ts = nz.parse_ts(r[1]) if len(r) >= 3 else None
            try:
                value = float(r[2]) if ts is not None else None
            except ValueError:
                value = None
            labels = nz.metric_labels(names, r[3:]) if value is not None and r[0] else None
            if labels is None:
                rejected += 1
                continue
            yield (r[0], ts, value, json.dumps(labels, sort_keys=True))

    for path in files:
        for batch in _batched(records(path)):
            db.executemany("INSERT INTO metrics VALUES (?, ?, ?, ?)", batch)
    return rejected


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


def _build(inputs: dict[str, Any], db_path: Path) -> None:
    alert_files = inputs["alerts"]
    tmp = db_path.with_suffix(f".tmp{os.getpid()}")
    tmp.unlink(missing_ok=True)
    try:
        _fill(tmp, inputs, alert_files)
        os.replace(tmp, db_path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # never leave a half-built (up to 1 GB) file behind
        raise


def _fill(tmp: Path, inputs: dict[str, Any], alert_files: list[tuple[datetime, Path]]) -> None:
    db = sqlite3.connect(tmp)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        rejected = {t: _load_table(db, t, p) for t, p in inputs["tsv"].items()}
        rejected["metrics"] = _load_metrics(db, inputs["metrics"])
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
        meta = {
            **_window(db, alert_files),
            "rejected": json.dumps(rejected),
            "fingerprint": inputs["fingerprint"],
        }
        db.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
        db.commit()
    finally:
        db.close()


def _cached_fingerprint(db_path: Path) -> str | None:
    """The input fingerprint an existing index was built from (None: absent or unreadable)."""
    if not db_path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM meta WHERE key = 'fingerprint'").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None


@dataclass
class Snapshot:
    """Read-only view of one indexed scenario."""

    db_path: Path
    start: datetime
    end: datetime
    alerts_end: datetime
    namespace: str
    mixed_metrics: frozenset[str]
    rejected: dict[str, int]  # rows per table that could not be indexed (shown by `prepare`)
    _db: sqlite3.Connection

    @classmethod
    def open(cls, scenario_dir: Path, cache_dir: Path) -> Snapshot:
        scenario_dir = Path(scenario_dir).resolve()
        _refuse_ground_truth(scenario_dir)
        inputs = _inputs(scenario_dir)
        inputs["fingerprint"] = _fingerprint(scenario_dir, inputs)
        key = hashlib.sha256(str(scenario_dir).encode()).hexdigest()[:16]  # one file per scenario
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        db_path = cache_dir / f"{key}.sqlite"
        if db_path.is_symlink():
            raise PermissionError(f"refusing symlinked cache file {db_path}")
        if _cached_fingerprint(db_path) != inputs["fingerprint"]:
            with (cache_dir / f"{key}.lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)  # one builder per scenario
                if _cached_fingerprint(db_path) != inputs["fingerprint"]:
                    _build(inputs, db_path)  # atomically replaces a stale index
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
            rejected=json.loads(meta.get("rejected", "{}")),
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
