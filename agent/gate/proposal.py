"""Proposal records: what a write tool asks for, before anything changes.

A proposal is only a record. It is stored at `runs/<incident_id>/proposals/<proposal_id>.json`
and goes through the gate and approval; the only code that applies it is `agent.gate.apply`.

Record: {proposal_id, incident_id, source: tier0|tier1, action: patch|resync, diff, resync,
rationale, evidence_ids[], created_at, patch_sha256, manifests_head, gate_decision, approval,
preview}.
`patch_sha256` binds approval to the exact bytes the human saw.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, replace  # noqa: F401
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id

INCIDENT_ID = re.compile(r"^inc-[0-9a-f]{12}$")
PROPOSAL_ID = re.compile(r"^prop-[0-9a-f]{12}$")
EVIDENCE_ID = re.compile(r"^ev-[0-9a-f]{12}$")
# RFC 1123 label, what Kubernetes accepts for these kinds' names.
OBJECT_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
RESYNC_KINDS = frozenset({"Deployment", "ConfigMap", "Service", "NetworkPolicy"})
APP_NAMESPACE = "boutique"
SOURCES = frozenset({"tier0", "tier1"})
ACTIONS = frozenset({"patch", "resync", "adopt"})
MAX_DIFF_BYTES = 256 * 1024
MAX_RATIONALE_CHARS = 4000
MAX_EVIDENCE_IDS = 50
RECORD_FIELDS = (
    "proposal_id",
    "incident_id",
    "source",
    "action",
    "diff",
    "resync",
    "rationale",
    "evidence_ids",
    "created_at",
    "patch_sha256",
    "manifests_head",
    "gate_decision",
    "approval",
    "via",
    "revert_of",
    "proposal_sha256",
    "preview",
    "guard_advisory",
)
VIAS = frozenset({"pipeline", "mcp"})


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def check_incident_id(value: Any) -> str:
    if not isinstance(value, str) or not INCIDENT_ID.fullmatch(value):
        raise ValueError("incident_id must look like inc-0123456789ab")
    return value


def check_proposal_id(value: Any) -> str:
    if not isinstance(value, str) or not PROPOSAL_ID.fullmatch(value):
        raise ValueError("proposal_id must look like prop-0123456789ab")
    return value


def _check_evidence_ids(ids: Any) -> tuple[str, ...]:
    if not isinstance(ids, list | tuple) or len(ids) > MAX_EVIDENCE_IDS:
        raise ValueError(f"evidence_ids must be a list of at most {MAX_EVIDENCE_IDS} ids")
    for ev in ids:
        if not isinstance(ev, str) or not EVIDENCE_ID.fullmatch(ev):
            raise ValueError("every evidence id must look like ev-0123456789ab")
    return tuple(ids)


def _check_source(source: Any) -> str:
    if source not in SOURCES:
        raise ValueError(f"source must be one of {sorted(SOURCES)}")
    return source


def _check_rationale(rationale: Any) -> str:
    if not isinstance(rationale, str) or len(rationale) > MAX_RATIONALE_CHARS:
        raise ValueError(f"rationale must be text of at most {MAX_RATIONALE_CHARS} characters")
    return rationale


@dataclass(frozen=True)
class Proposal:
    proposal_id: str
    incident_id: str
    source: str
    action: str
    diff: str
    resync: dict[str, str] | None
    rationale: str
    evidence_ids: tuple[str, ...]
    created_at: str
    patch_sha256: str
    manifests_head: str | None = None
    gate_decision: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    via: str = "pipeline"  # mcp: proposed through verdict-write (advisory; the pipeline re-gates)
    # the commit this diff reverses (the diff is computed from Git, not by the agent)
    revert_of: str | None = None
    # S0's agent.gate.proposal_sha256: action, target, base_rev, revert_sha, contract, diff.
    # A human approval covers exactly this; approve() refuses one for any other proposal.
    proposal_sha256: str | None = None
    # what apply would change on the cluster (agent.gate.preview), sealed with its own sha256;
    # a human approval records that hash and covers exactly this
    preview: dict[str, Any] | None = None
    # Qwen3Guard's advisory label (agent/gate/advisory.py): shown to the approver, never part
    # of gate_decision and never read by the gate or approval code.
    guard_advisory: dict[str, Any] | None = None

    @property
    def target_label(self) -> str:
        if self.resync:
            r = self.resync
            return f"{r['kind']}/{r['namespace']}/{r['name']}"
        return "patch"

    def with_gate(
        self,
        gate_decision: dict[str, Any],
        head: str | None = None,
        preview: dict[str, Any] | None = None,
    ) -> Proposal:
        return replace(
            self,
            gate_decision=gate_decision,
            manifests_head=head or self.manifests_head,
            preview=preview,
        )

    def with_advisory(self, advisory: dict[str, Any] | None) -> Proposal:
        return replace(self, guard_advisory=advisory)

    def with_approval(self, approval: dict[str, Any]) -> Proposal:
        return replace(self, approval=approval)

    def to_json(self) -> dict[str, Any]:
        doc = asdict(self)
        doc["evidence_ids"] = list(self.evidence_ids)
        return doc

    def record_sha256(self) -> str:
        canonical = json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"))
        return sha256_text(canonical)

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> Proposal:
        fields = {k: doc.get(k) for k in RECORD_FIELDS}
        check_proposal_id(fields["proposal_id"])
        check_incident_id(fields["incident_id"])
        if fields["action"] not in ACTIONS:
            raise ValueError("unknown proposal action")
        fields["evidence_ids"] = _check_evidence_ids(fields["evidence_ids"] or [])
        if (
            fields["action"] in ("patch", "adopt")
            and sha256_text(fields["diff"] or "") != fields["patch_sha256"]
        ):
            raise ValueError("proposal record's diff does not match its patch_sha256")
        fields["via"] = fields.get("via") or "pipeline"
        if fields["via"] not in VIAS:
            raise ValueError("unknown proposal origin")
        return cls(**fields)


def new_patch(
    incident_id: str, diff: str, rationale: str, evidence_ids: list[str], *, source: str
) -> Proposal:
    check_incident_id(incident_id)
    if not isinstance(diff, str) or not diff.strip():
        raise ValueError("diff must be a non-empty unified diff")
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValueError(f"diff is larger than {MAX_DIFF_BYTES} bytes")
    return Proposal(
        proposal_id=new_id("prop"),
        incident_id=incident_id,
        source=_check_source(source),
        action="patch",
        diff=diff,
        resync=None,
        rationale=_check_rationale(rationale),
        evidence_ids=_check_evidence_ids(evidence_ids),
        created_at=utc_now(),
        patch_sha256=sha256_text(diff),
    )


def new_adopt(
    incident_id: str,
    diff: str,
    kind: str,
    name: str,
    *,
    source: str,
    rationale: str = "",
    evidence_ids: list[str] | None = None,
) -> Proposal:
    """Adopt one live-only object into Git: the diff adds its manifest and one kustomization
    line. The target rides in `resync` (kind/namespace/name), as a resync's does."""
    base = new_resync(incident_id, kind, name, source=source, rationale=rationale,
                      evidence_ids=evidence_ids)  # fmt: skip
    patch = new_patch(incident_id, diff, rationale, list(evidence_ids or []), source=source)
    return replace(base, action="adopt", diff=diff, patch_sha256=patch.patch_sha256)


def new_resync(
    incident_id: str,
    kind: str,
    name: str,
    *,
    source: str,
    rationale: str = "",
    evidence_ids: list[str] | None = None,
) -> Proposal:
    check_incident_id(incident_id)
    if kind not in RESYNC_KINDS:
        raise ValueError(f"kind must be one of {sorted(RESYNC_KINDS)}")
    if not isinstance(name, str) or not OBJECT_NAME.fullmatch(name):
        raise ValueError("name must be a Kubernetes object name (lowercase, digits, '-')")
    target = {"kind": kind, "namespace": APP_NAMESPACE, "name": name}
    return Proposal(
        proposal_id=new_id("prop"),
        incident_id=incident_id,
        source=_check_source(source),
        action="resync",
        diff="",
        resync=target,
        rationale=_check_rationale(rationale),
        evidence_ids=_check_evidence_ids(evidence_ids or []),
        created_at=utc_now(),
        patch_sha256=sha256_text(json.dumps(target, sort_keys=True)),
    )


def atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ProposalStore:
    """<run_dir>/proposals/<proposal_id>.json, written atomically.

    The store lives in the agent's own --run-dir (docs/eval/sut-contract.md: the agent never
    reads other runs). The approval page finds stores with `find_stores(runs_root)`.
    """

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)
        self.folder = self.run_dir / "proposals"

    def path(self, proposal_id: str) -> Path:
        return self.folder / f"{check_proposal_id(proposal_id)}.json"

    def save(self, proposal: Proposal) -> Path:
        path = self.path(proposal.proposal_id)
        atomic_write_json(path, proposal.to_json())
        return path

    def load(self, proposal_id: str) -> Proposal:
        proposal = Proposal.from_json(json.loads(self.path(proposal_id).read_text("utf-8")))
        if proposal.proposal_id != proposal_id:
            raise ValueError("proposal record does not match its path")
        return proposal

    def list(self) -> list[Proposal]:
        if not self.folder.is_dir():
            return []
        out = [
            self.load(path.stem)
            for path in sorted(self.folder.glob("prop-*.json"))
            if PROPOSAL_ID.fullmatch(path.stem)
        ]
        return sorted(out, key=lambda p: p.created_at)


def find_stores(runs_root: Path, max_depth: int = 3) -> list[ProposalStore]:
    """Every run dir under `runs_root` (itself included) that has a proposals/ folder."""
    root = Path(runs_root)
    found = []
    for depth in range(max_depth + 1):
        pattern = "/".join(["*"] * depth + ["proposals"]) if depth else "proposals"
        for folder in sorted(root.glob(pattern)):
            if folder.is_dir() and not folder.is_symlink():
                found.append(ProposalStore(folder.parent))
    return found
