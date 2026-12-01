"""Human approval of gated proposals.

Policies:
- `interactive`: a person decides on the approval page (`python -m agent.gate.approve_server`)
  or in the terminal (`python -m agent.gate.approval review --incident <id>`).
- `auto-approve-if-gate-passes`: eval only. Refused unless VERDICT_EVAL=1. Approves a gate
  `allow`, rejects everything else (never approves ask_human). Recorded on every run.
- `deny-all`: rejects everything.

Decisions: approve, reject, request_change. A gate `block` can never be approved. Approval is
bound to the exact diff the approver saw (`patch_sha256`). Each decision is written to the
proposal record, to `runs/<id>/verdict.json` (`approval`), and to the run log; a
request_change also appends the approver's text to `runs/<id>/constraints.jsonl`, which
Tier 1 reads as a new constraint for its next proposal (`pending_constraints`).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from agent.gate import reasons as R
from agent.gate.proposal import Proposal, ProposalStore, atomic_write_json, utc_now
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

INTERACTIVE = "interactive"
AUTO = "auto-approve-if-gate-passes"
DENY_ALL = "deny-all"
POLICIES = (INTERACTIVE, AUTO, DENY_ALL)
APPROVE, REJECT, REQUEST_CHANGE = "approve", "reject", "request_change"
DECISIONS = (APPROVE, REJECT, REQUEST_CHANGE)
EVAL_ENV = "VERDICT_EVAL"
MAX_COMMENT_CHARS = 2000
VERDICT_SCHEMA = Path(__file__).resolve().parents[2] / "contracts" / "verdict.schema.json"
TIERS = {"tier0": "0", "tier1": "1"}


class ApprovalRefused(ValueError):
    """The decision is not allowed; nothing was recorded."""


@dataclass(frozen=True)
class RunlogTarget:
    path: Path
    run_id: str


def approver() -> str:
    """Who is deciding: the OS user (or VERDICT_APPROVER), never a value from a web form."""
    name = os.environ.get("VERDICT_APPROVER") or getpass.getuser()
    return f"human:{name}"[:80]


def _check(proposal: Proposal, decision: str, policy: str, comment: str, shown: str | None) -> None:
    if policy not in POLICIES:
        raise ApprovalRefused(f"unknown policy {policy!r}")
    if decision not in DECISIONS:
        raise ApprovalRefused(f"unknown decision {decision!r}")
    if proposal.approval is not None:
        raise ApprovalRefused("this proposal has already been decided")
    gate = proposal.gate_decision or {}
    if gate.get("decision") not in R.DECISIONS:
        raise ApprovalRefused("this proposal has not been through the gate")
    if len(comment) > MAX_COMMENT_CHARS:
        raise ApprovalRefused(f"comment is longer than {MAX_COMMENT_CHARS} characters")
    if decision == APPROVE:
        if gate["decision"] == R.BLOCK:
            raise ApprovalRefused("the gate blocked this proposal; it cannot be approved")
        if policy == DENY_ALL:
            raise ApprovalRefused("policy deny-all rejects every proposal")
        if shown != proposal.patch_sha256:
            raise ApprovalRefused("the change shown is not the change on record; reload")
    if decision == REQUEST_CHANGE and not comment.strip():
        raise ApprovalRefused("say what should change")


def decide(
    store: ProposalStore,
    incident_id: str,
    proposal_id: str,
    decision: str,
    *,
    by: str,
    policy: str = INTERACTIVE,
    comment: str = "",
    shown_sha256: str | None = None,
    runlog: RunlogTarget | None = None,
) -> Proposal:
    proposal = store.load(incident_id, proposal_id)
    _check(proposal, decision, policy, comment, shown_sha256)
    record = {
        "by": by,
        "at": utc_now(),
        "decision": decision,
        "comment": comment or None,
        "policy": policy,
        "patch_sha256": proposal.patch_sha256,
        "gate_decision": proposal.gate_decision["decision"],  # type: ignore[index]
        "record_sha256": proposal.record_sha256(),
    }
    decided = proposal.with_approval(record)
    store.save(decided)
    incident_dir = store.incident_dir(incident_id)
    _update_verdict(incident_dir / "verdict.json", decided)
    if decision == REQUEST_CHANGE:
        _append_constraint(incident_dir / "constraints.jsonl", decided)
    _log(decided, runlog or _default_runlog(incident_dir))
    return decided


def auto_decide(
    store: ProposalStore,
    incident_id: str,
    proposal_id: str,
    policy: str,
    runlog: RunlogTarget | None = None,
) -> Proposal | None:
    """Apply a non-interactive policy. Returns None under `interactive` (a human decides)."""
    if policy == INTERACTIVE:
        return None
    proposal = store.load(incident_id, proposal_id)
    by = f"policy:{policy}"
    if policy == DENY_ALL:
        return decide(
            store,
            incident_id,
            proposal_id,
            REJECT,
            by=by,
            policy=policy,
            comment="policy deny-all",
            runlog=runlog,
        )
    if policy != AUTO:
        raise ApprovalRefused(f"unknown policy {policy!r}")
    if os.environ.get(EVAL_ENV) != "1":
        raise ApprovalRefused(f"{AUTO} is for the eval only (set {EVAL_ENV}=1)")
    if (proposal.gate_decision or {}).get("decision") == R.ALLOW:
        return decide(
            store,
            incident_id,
            proposal_id,
            APPROVE,
            by=by,
            policy=policy,
            shown_sha256=proposal.patch_sha256,
            runlog=runlog,
        )
    return decide(
        store,
        incident_id,
        proposal_id,
        REJECT,
        by=by,
        policy=policy,
        comment="auto policy approves only a gate allow",
        runlog=runlog,
    )


def pending(store: ProposalStore, incident_id: str) -> list[Proposal]:
    """Gated, undecided proposals that a human could approve (not blocked)."""
    return [
        p
        for p in store.list(incident_id)
        if p.approval is None and (p.gate_decision or {}).get("decision") in (R.ALLOW, R.ASK_HUMAN)
    ]


def pending_constraints(incident_dir: Path) -> list[str]:
    """Tier 1 reads these as constraints on its next proposal."""
    path = incident_dir / "constraints.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["constraint"] for line in path.read_text().splitlines() if line]


def _append_constraint(path: Path, proposal: Proposal) -> None:
    approval = proposal.approval or {}
    row = {
        "at": approval["at"],
        "by": approval["by"],
        "proposal_id": proposal.proposal_id,
        "constraint": approval["comment"],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _verdict_validator() -> Draft202012Validator:
    schema = json.loads(VERDICT_SCHEMA.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _update_verdict(path: Path, proposal: Proposal) -> None:
    """Write the approval into verdict.json if the agent has written one (S0/S2 own it)."""
    if not path.exists():
        return
    doc = json.loads(path.read_text(encoding="utf-8"))
    a = proposal.approval or {}
    doc["approval"] = {
        "required": True,
        "approved": a["decision"] == APPROVE,
        "by": a["by"],
        "at": a["at"],
        "decision": a["decision"],
        "comment": a["comment"],
        "policy": a["policy"],
        "proposal_id": proposal.proposal_id,
        "patch_sha256": proposal.patch_sha256,
    }
    errors = list(_verdict_validator().iter_errors(doc))
    if errors:
        raise ValueError(f"verdict.json would not match the contract: {errors[0].message}")
    atomic_write_json(path, doc)


def _default_runlog(incident_dir: Path) -> RunlogTarget:
    path = Path(os.environ.get("VERDICT_RUNLOG", incident_dir / "runlog.jsonl"))
    return RunlogTarget(path, os.environ.get("RUN_ID") or new_id("run"))


def _log(proposal: Proposal, target: RunlogTarget) -> None:
    a = proposal.approval or {}
    append_runlog(
        target.path,
        run_id=target.run_id,
        incident_id=proposal.incident_id,
        component="approval",
        tier=TIERS[proposal.source],
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=0.0,
        tool="approval.decide",
        args_digest=args_digest([proposal.proposal_id, a["decision"], a["patch_sha256"]]),
        ok=a["decision"] == APPROVE,
        result_summary=f"{a['decision']} by {a['by']} ({a['policy']})"[:300],
        evidence_id=new_id("ev"),
        extra={
            "proposal_id": proposal.proposal_id,
            "approval": {k: a[k] for k in ("by", "at", "decision", "policy")},
        },
    )


# --- terminal -----------------------------------------------------------------------------


def _print_summary(p: Proposal) -> None:
    gate = p.gate_decision or {}
    print(f"\nProposal {p.proposal_id} ({p.source}, {p.action}) for {p.incident_id}")
    print(f"Gate: {gate.get('decision')}  reasons: {', '.join(gate.get('reasons', [])) or 'none'}")
    for c in gate.get("checks", []):
        print(f"  {c['name']:<12} {c['status']:<10} {c.get('reason') or ''}")
    print("\nWhy:", p.rationale or "(none)")
    print("Evidence:", ", ".join(p.evidence_ids) or "(none)")
    print("\n" + (p.diff or f"resync {p.target_label} to Git HEAD"))


def review(store: ProposalStore, incident_id: str, read: Any = input) -> Proposal | None:
    items = pending(store, incident_id)
    if not items:
        print("Nothing is waiting for approval.")
        return None
    p = items[-1]
    _print_summary(p)
    choice = read("\n[a]pprove, [r]eject, ask for a [c]hange? ").strip().lower()[:1]
    decision = {"a": APPROVE, "r": REJECT, "c": REQUEST_CHANGE}.get(choice)
    if decision is None:
        print("No decision recorded.")
        return None
    comment = read("What should change? ") if decision == REQUEST_CHANGE else ""
    return decide(
        store,
        incident_id,
        p.proposal_id,
        decision,
        by=approver(),
        comment=comment,
        shown_sha256=p.patch_sha256,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.gate.approval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="decide the latest pending proposal in the terminal")
    r.add_argument("--incident", required=True)
    args = parser.parse_args(argv)
    try:
        review(ProposalStore(), args.incident)
    except ApprovalRefused as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
