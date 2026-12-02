"""Cross-reference checks between artifacts (Part B).

Each check returns messages naming the producer, the consumer and the exact field.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

from integration.contracts import CONTRACTS
from integration.mocks.manifests import PATCH_PREFIX

AGENT = "agent (Sid)"


def patch_violations(verdict: dict[str, Any], manifests_root: Path) -> list[str]:
    """The verdict's fix.patch must apply cleanly (`git apply --check`) to the manifests."""
    fix = verdict.get("fix")
    if not fix:
        return []
    with tempfile.TemporaryDirectory(prefix="verdict-patch-") as tmp:
        target = Path(tmp) / PATCH_PREFIX
        if manifests_root.exists():
            shutil.copytree(manifests_root, target)
        else:
            target.mkdir(parents=True)
        proc = subprocess.run(
            ["git", "apply", "--check", "--verbose", "-"],
            input=fix["patch"],
            capture_output=True,
            text=True,
            cwd=tmp,
            timeout=30,
        )
    # --verbose prints "Checking patch <path>..." per file; no such line means git skipped it.
    if proc.returncode == 0 and "Checking patch" in proc.stderr:
        return []
    detail = (proc.stderr.strip() or "git apply checked no file").splitlines()[-1]
    return [
        f"{AGENT} -> verify apply-and-check (Anish, P3): verdict.json field 'fix.patch' "
        f"does not apply to {manifests_root}: {detail}"
    ]


def _cited_ids(verdict: dict[str, Any]) -> list[tuple[str, str]]:
    """(field path, evidence_id) for every id the verdict cites."""
    out = []
    for section in ("cause_set", "claims"):
        for i, item in enumerate(verdict.get(section) or []):
            for j, eid in enumerate(item.get("evidence_ids") or []):
                out.append((f"{section}[{i}].evidence_ids[{j}]", eid))
    for j, eid in enumerate(verdict.get("evidence_ids") or []):
        out.append((f"evidence_ids[{j}]", eid))
    for field in ("gate", "verify"):
        eid = (verdict.get(field) or {}).get("evidence_id")
        if eid:
            out.append((f"{field}.evidence_id", eid))
    if verdict.get("verify_evidence_id"):
        out.append(("verify_evidence_id", verdict["verify_evidence_id"]))
    return out


def evidence_id_violations(verdict: dict[str, Any], runlog_lines: list[dict]) -> list[str]:
    """Every evidence_id the verdict cites must exist in some run-log line."""
    known = {line.get("evidence_id") for line in runlog_lines}
    return [
        f"{AGENT} -> eval (Anish, P5): verdict.json field '{path}': evidence_id {eid} "
        f"not found in any run-log line ({len(known)} lines)"
        for path, eid in _cited_ids(verdict)
        if eid not in known
    ]


def load_cause_labels(path: Path) -> list[str] | None:
    """Labels from faults/causes.yaml (list of labels or {label: ...} items); None if absent."""
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    items = data.get("causes", []) if isinstance(data, dict) else data
    return [str(item["label"]) if isinstance(item, dict) else str(item) for item in items]


def cause_violations(verdict: dict[str, Any], labels: list[str]) -> list[str]:
    """Every cause in the verdict's cause set must be a label in faults/causes.yaml."""
    allowed = set(labels)
    return [
        f"{AGENT} -> faults/causes.yaml (Anish, P2): verdict.json field "
        f"'cause_set[{i}].cause_label': '{item.get('cause_label')}' is not a label in "
        "faults/causes.yaml"
        for i, item in enumerate(verdict.get("cause_set") or [])
        if item.get("cause_label") not in allowed
    ]


def incident_id_violations(docs: dict[str, dict], runlog_lines: list[dict] = ()) -> list[str]:
    """All artifacts and run-log lines must carry the incident's incident_id."""
    expected = docs["incident"]["incident_id"]
    out = []
    for name, doc in docs.items():
        if name == "incident" or doc.get("incident_id") == expected:
            continue
        info = CONTRACTS[name]
        out.append(
            f"{info.producer} -> {info.consumer}: {name}.json field 'incident_id': "
            f"{doc.get('incident_id')} != incident {expected}"
        )
    consumer = CONTRACTS["runlog"].consumer
    for number, line in enumerate(runlog_lines, start=1):
        if line.get("incident_id") != expected:
            out.append(
                f"{line.get('component', 'run-log writer')} -> {consumer}: runlog.jsonl "
                f"line {number} field 'incident_id': {line.get('incident_id')} != "
                f"incident {expected}"
            )
    return out
