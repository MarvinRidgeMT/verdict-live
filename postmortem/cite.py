"""Citable evidence ids for facts taken straight from a run-folder document.

Alerts come from incident.json and outcomes from apply.json; neither carries an evidence id
of its own. Reading such a file for the postmortem writes one run-log line (component
`postmortem.source`, tool `read.<doc>`, the file's sha256 in `extra`) so the postmortem can
cite it like any other tool call. The same file content reuses the same line on reruns.
"""

from __future__ import annotations

import hashlib
import os
import time

from postmortem.load import RunBundle, read_runlog
from verdict_common.ids import is_valid_id, new_id
from verdict_common.runlog import append_runlog, args_digest

COMPONENT = "postmortem.source"


def _run_id(bundle: RunBundle) -> str:
    env = os.environ.get("VERDICT_RUN_ID", "")
    if env.startswith("run-") and is_valid_id(env):
        return env
    if bundle.runlog:
        return bundle.runlog[-1]["run_id"]
    return new_id("run")


def source_evidence(bundle: RunBundle, doc: str) -> str:
    """Evidence id of the postmortem.source line for `doc` (written on first use)."""
    path = bundle.path(doc)
    t0 = time.perf_counter()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    runlog = bundle.run_dir / "runlog.jsonl"
    tool = f"read.{doc}"
    for line in read_runlog(runlog, bundle.incident_id):
        if (
            line["component"] == COMPONENT
            and line["tool"] == tool
            and (line.get("extra") or {}).get("sha256") == digest
        ):
            return line["evidence_id"]
    evidence_id = new_id("ev")
    append_runlog(
        runlog,
        run_id=_run_id(bundle),
        incident_id=bundle.incident_id,
        component=COMPONENT,
        tier="platform",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool=tool,
        args_digest=args_digest({"file": path.name, "sha256": digest}),
        ok=True,
        result_summary=f"read {path.name} (sha256 {digest[:12]})",
        evidence_id=evidence_id,
        extra={"file": path.name, "sha256": digest},
    )
    return evidence_id
