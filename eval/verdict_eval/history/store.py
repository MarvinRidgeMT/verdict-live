"""Files under data/history/: plan, progress, labels and sample folders.

Sample folders hold features only. Labels live in labels.jsonl and nowhere else
in the folder; plan.json and progress.jsonl sit beside it for resume.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from verdict_common.ids import is_valid_id

from .config import LABELS_FILE, PLAN_FILE, PROGRESS_FILE, TMP_SUFFIX, TRACE_CAP
from .models import Evidence, LogRef
from .plan import Plan

log = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def log_filename(ref: LogRef) -> str:
    """<pod>__<container>[__previous].log, with anything unsafe replaced."""
    parts = [_SAFE_NAME.sub("_", ref.pod), _SAFE_NAME.sub("_", ref.container)]
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"unusable pod/container name in log pointer: {ref}")
    suffix = "__previous" if ref.previous else ""
    return f"{parts[0]}__{parts[1]}{suffix}.log"


def _write_text(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


def _write_json(path: Path, data: Any) -> None:
    _write_text(path, json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ends_with_newline(path: Path) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return True
    with path.open("rb") as fh:
        fh.seek(-1, os.SEEK_END)
        return fh.read(1) == b"\n"


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    torn = not _ends_with_newline(path)  # a crash mid-write; start a fresh line
    with path.open("a", encoding="utf-8") as fh:
        if torn:
            fh.write("\n")
        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            # A crash mid-write leaves a torn line; that sample is simply redone on resume.
            log.warning("skipping torn line %s:%d", path, n)
            continue
        if not isinstance(row, dict) or not isinstance(row.get("sample_id"), str):
            log.warning("skipping %s:%d: not an object with a sample_id", path, n)
            continue
        rows.append(row)
    return rows


class HistoryStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    @property
    def plan_path(self) -> Path:
        return self.root / PLAN_FILE

    @property
    def progress_path(self) -> Path:
        return self.root / PROGRESS_FILE

    @property
    def labels_path(self) -> Path:
        return self.root / LABELS_FILE

    # --- plan ------------------------------------------------------------------
    def has_plan(self) -> bool:
        return self.plan_path.exists()

    def write_plan(self, plan: Plan) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.plan_path, plan.to_json())

    def read_plan(self) -> Plan:
        return Plan.from_json(json.loads(self.plan_path.read_text(encoding="utf-8")))

    # --- progress and labels -------------------------------------------------
    def progress(self) -> list[dict[str, Any]]:
        return read_jsonl(self.progress_path)

    def labels(self) -> list[dict[str, Any]]:
        return read_jsonl(self.labels_path)

    def done_ids(self) -> set[str]:
        ok = {r["sample_id"] for r in self.progress() if r.get("status") == "ok"}
        return {sid for sid in ok if (self.root / sid).is_dir()}

    def append_progress(self, row: Mapping[str, Any]) -> None:
        _append_jsonl(self.progress_path, row)

    def append_label(self, row: Mapping[str, Any]) -> None:
        _append_jsonl(self.labels_path, row)

    def compact_labels(self, keep: set[str]) -> None:
        """Drop label lines for unfinished samples and duplicates (keep the last)."""
        by_id = {r["sample_id"]: r for r in self.labels() if r["sample_id"] in keep}
        tmp = self.labels_path.with_suffix(".jsonl.tmp")
        tmp.write_text(
            "".join(json.dumps(r, sort_keys=True) + "\n" for r in by_id.values()), encoding="utf-8"
        )
        tmp.replace(self.labels_path)

    # --- sample folders ----------------------------------------------------------
    def sample_dirs(self) -> list[Path]:
        if not self.root.exists():
            return []
        return sorted(
            p for p in self.root.iterdir() if p.is_dir() and not p.name.endswith(TMP_SUFFIX)
        )

    def _sample_path(self, sample_id: str, suffix: str = "") -> Path:
        """Path of a sample folder. Refuses anything but an opaque id directly under root."""
        if not is_valid_id(sample_id):
            raise ValueError(f"not an opaque sample id: {sample_id!r}")
        path = self.root / f"{sample_id}{suffix}"
        if path.resolve().parent != self.root.resolve():
            raise ValueError(f"sample path escapes {self.root}: {path}")
        return path

    def discard(self, sample_ids: Iterable[str]) -> None:
        """Remove partial folders left by an interrupted run."""
        for sid in sample_ids:
            for path in (self._sample_path(sid), self._sample_path(sid, TMP_SUFFIX)):
                if path.exists():
                    shutil.rmtree(path)

    def stage_sample(
        self,
        sample_id: str,
        incident: Mapping[str, Any],
        evidence: Evidence,
        timeline: Mapping[str, Any],
    ) -> Path:
        """Write all sample files into <id>.tmp/ (fsynced). Nothing outside .tmp is touched,
        so a staged sample is never mistaken for a finished one."""
        if self._sample_path(sample_id).exists():
            raise FileExistsError(f"sample folder already exists: {self._sample_path(sample_id)}")
        tmp = self._sample_path(sample_id, TMP_SUFFIX)
        if tmp.exists():
            shutil.rmtree(tmp)
        (tmp / "logs").mkdir(parents=True)

        _write_json(tmp / "incident.json", incident)
        names: set[str] = set()
        for ref, text in evidence.logs.items():
            name = log_filename(ref)
            if name in names:
                raise ValueError(f"two log pointers map to the same file name {name}")
            names.add(name)
            _write_text(tmp / "logs" / name, text)
        traces = list(evidence.traces)
        _write_json(
            tmp / "traces.json",
            {"traces": traces[:TRACE_CAP], "truncated": max(0, len(traces) - TRACE_CAP)},
        )
        _write_json(tmp / "metrics.json", dict(evidence.metrics))
        _write_json(tmp / "timeline.json", dict(timeline))
        _fsync_dir(tmp / "logs")
        _fsync_dir(tmp)
        return tmp

    def commit_sample(self, sample_id: str) -> Path:
        """Rename a staged sample into place (call only after it passed the leak checks)."""
        final = self._sample_path(sample_id)
        self._sample_path(sample_id, TMP_SUFFIX).rename(final)
        _fsync_dir(self.root)
        return final

    def write_sample(
        self,
        sample_id: str,
        incident: Mapping[str, Any],
        evidence: Evidence,
        timeline: Mapping[str, Any],
    ) -> Path:
        """Stage and commit in one step (no leak check in between)."""
        self.stage_sample(sample_id, incident, evidence, timeline)
        return self.commit_sample(sample_id)
