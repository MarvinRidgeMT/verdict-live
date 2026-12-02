"""Get evidence.json for this run: the file, else $VERDICT_EVIDENCE_CMD, else the P11 mock.

    evidence = load_evidence(incident_path, run_dir, config=cfg, sie_on=True, run_log=log,
                             run_id=run_id)

The result always validates against contracts/evidence.schema.json, or EvidenceError is
raised (the pipeline then asks a human). One run-log line (component `evidence`) records
where the facts came from.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from agent.config import REPO_ROOT
from agent.runlog import RunLogger
from integration.steps import kill_group

SCHEMA_PATH = REPO_ROOT / "contracts" / "evidence.schema.json"
EVIDENCE_CMD_ENV = "VERDICT_EVIDENCE_CMD"
MOCK_MODULE = "integration.mocks.evidence"


class EvidenceError(RuntimeError):
    """No valid evidence.json could be found or produced."""


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(
        json.loads(SCHEMA_PATH.read_text(encoding="utf-8")), format_checker=FormatChecker()
    )


def validate_evidence(doc: Any, incident_id: str) -> None:
    errors = sorted(_validator().iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        e = errors[0]
        where = "/".join(map(str, e.absolute_path)) or "<root>"
        raise EvidenceError(f"evidence.json field {where}: {e.message}"[:300])
    if doc["incident_id"] != incident_id:
        raise EvidenceError(f"evidence.json is for {doc['incident_id']}, not {incident_id}")


def _render(template: list[str], **values: Any) -> list[str]:
    mapping = {"python": sys.executable, **{k: str(v) for k, v in values.items()}}
    out = []
    for part in template:
        for key, value in mapping.items():
            part = part.replace("{" + key + "}", value)
        out.append(part)
    return out


def _produce(argv: list[str], env: Mapping[str, str], timeout_s: float) -> tuple[bool, str]:
    """Run the evidence command in its own process group; kill the whole group on timeout."""
    try:
        proc = subprocess.Popen(
            argv, cwd=REPO_ROOT, env=dict(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )  # fmt: skip
    except OSError as exc:
        return False, str(exc)
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        return False, f"timed out after {timeout_s:.0f}s"
    tail = (err or out).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, f"exit {proc.returncode}: {tail[0]}"[:200]


def load_evidence(
    incident_path: Path,
    run_dir: Path,
    *,
    config: Mapping[str, Any],
    sie_on: bool,
    run_log: RunLogger,
    run_id: str,
    environ: Mapping[str, str] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Return a validated evidence document (see module docstring for the order)."""
    environ = os.environ if environ is None else environ
    incident_id = json.loads(incident_path.read_text(encoding="utf-8"))["incident_id"]
    path = run_dir / "evidence.json"
    started = time.monotonic()
    source, note = "file", "found in run dir"
    if not path.exists():
        evcfg = config.get("evidence") or {}
        timeout_s = float(evcfg.get("timeout_s", 180))
        if deadline is not None:
            timeout_s = max(1.0, min(timeout_s, deadline - time.monotonic()))
        env = {**environ, "VERDICT_SIE": "on" if sie_on else "off", "VERDICT_RUN_ID": run_id}
        if environ.get(EVIDENCE_CMD_ENV):
            source = "command"
            argv = _render(
                shlex.split(environ[EVIDENCE_CMD_ENV]), incident=incident_path, run_dir=run_dir
            )
        elif evcfg.get("allow_mock", False):
            source = "mock"
            argv = [
                sys.executable, "-m", MOCK_MODULE, "--incident", str(incident_path),
                "--run-dir", str(run_dir), "--run-id", run_id, "--logs", "auto",
            ]  # fmt: skip
        else:
            _fail(run_log, "no evidence.json, no $VERDICT_EVIDENCE_CMD, mock disabled", started)
        ok, note = _produce(argv, env, timeout_s)
        if not ok or not path.exists():
            _fail(run_log, f"{source} produced no evidence.json ({note})", started)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        validate_evidence(doc, incident_id)
    except (OSError, ValueError, EvidenceError) as exc:
        _fail(run_log, f"invalid evidence.json from {source}: {exc}", started)
    if doc.get("run_id") != run_id:  # a hand-off quirk, not a reason to stop: say so
        note += f"; evidence run_id {doc.get('run_id')} differs from {run_id}"
    run_log.log(
        component="evidence",
        tier="0",
        ok=True,
        tool=f"evidence.{source}",
        latency_ms=(time.monotonic() - started) * 1000,
        args={"source": source},
        result_summary=f"{len(doc['facts'])} facts from {doc['producer']} ({source}; {note})",
    )
    return doc


def _fail(run_log: RunLogger, message: str, started: float) -> None:
    run_log.log(
        component="evidence",
        tier="0",
        ok=False,
        tool="evidence.load",
        latency_ms=(time.monotonic() - started) * 1000,
        result_summary=message,
    )
    raise EvidenceError(message)


def evidence_ids(evidence: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(f["evidence_id"] for f in evidence.get("facts") or [])


def _conformal_hook():
    """Abhinav's conformal step (evidence.conformal), or None until conformal.json holds a frozen
    calibration on Tier 1 probabilities. agent.tier1.conformal falls back to its labelled stub
    when this module has no `conformal_set`."""
    try:
        from evidence.conformal import agent_hook  # noqa: PLC0415
    except ImportError:
        return None
    return agent_hook()


_hook = _conformal_hook()
if _hook is not None:
    conformal_set = _hook
