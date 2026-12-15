"""Human decisions on gated proposals: the approval page and the terminal write them here.

Policies live in `agent.gate.approve` (S0's seam): `auto-approve-if-gate-passes` (eval only)
and `deny-all` never ask anyone. Under `interactive`, a person decides on the approval page
(`python -m agent.gate.approve_server`) or in the terminal (`python -m agent.gate.approval
review --run-dir <dir>`), and the pipeline waits for that decision (`wait_for_decision`).

Decisions: approve, reject, request_change. A gate `block` can never be approved. An approval
covers exactly the diff the person saw (`patch_sha256`) and the preview of what apply would
change on the cluster (`preview_sha256`, agent.gate.preview): no verified preview, or a preview
other than the one shown, and the approval is refused. Each decision is written to the
proposal record and the run log; a request_change also appends the person's text to
`<run_dir>/constraints.jsonl`, which Tier 1 reads as a new constraint (`pending_constraints`).
The approver's name comes from the OS user (or VERDICT_APPROVER), never from a web form.
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent.gate import advisory
from agent.gate import preview as preview_mod
from agent.gate import reasons as R
from agent.gate.proposal import Proposal, ProposalStore, utc_now
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

APPROVE, REJECT, REQUEST_CHANGE = "approve", "reject", "request_change"
DECISIONS = (APPROVE, REJECT, REQUEST_CHANGE)
MAX_COMMENT_CHARS = 2000
TIERS = {"tier0": "0", "tier1": "1"}
POLL_S = 1.0


class ApprovalRefused(ValueError):
    """The decision is not allowed; nothing was recorded."""


def approver() -> str:
    name = os.environ.get("VERDICT_APPROVER") or getpass.getuser()
    return f"human:{name}"[:80]


def preview_sha256(proposal: Proposal) -> str | None:
    return (proposal.preview or {}).get("sha256")


def _check(
    proposal: Proposal,
    decision: str,
    comment: str,
    shown: str | None,
    shown_preview: str | None = None,
) -> None:
    if decision not in DECISIONS:
        raise ApprovalRefused(f"unknown decision {decision!r}")
    if proposal.approval is not None:
        raise ApprovalRefused("this proposal has already been decided")
    gate = (proposal.gate_decision or {}).get("decision")
    if gate not in R.DECISIONS:
        raise ApprovalRefused("this proposal has not been through the gate")
    if len(comment) > MAX_COMMENT_CHARS:
        raise ApprovalRefused(f"keep the note under {MAX_COMMENT_CHARS} characters")
    if decision == APPROVE:
        if gate == R.BLOCK:
            raise ApprovalRefused("the gate blocked this change, so it can't be approved")
        if shown != proposal.patch_sha256:
            raise ApprovalRefused("the change on record is not the one shown; reload the page")
        if not preview_mod.is_sealed(proposal.preview):
            raise ApprovalRefused(
                "there is no verified preview of what this would change, so it can't be approved"
            )
        if shown_preview != preview_sha256(proposal):
            raise ApprovalRefused(
                "the cluster change on record is not the one shown; reload the page"
            )
    if decision == REQUEST_CHANGE and not comment.strip():
        raise ApprovalRefused("say what should change")


@contextmanager
def _locked(store: ProposalStore) -> Iterator[None]:
    """One decision at a time per run (the page's worker threads, the terminal, the pipeline)."""
    store.folder.mkdir(parents=True, exist_ok=True)
    with (store.folder / ".decide.lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def decide(
    store: ProposalStore,
    proposal_id: str,
    decision: str,
    *,
    by: str,
    comment: str = "",
    shown_sha256: str | None = None,
    shown_preview_sha256: str | None = None,
    runlog_path: Path | None = None,
    run_id: str | None = None,
) -> Proposal:
    """`shown_sha256` / `shown_preview_sha256`: the diff and the cluster preview the person
    saw; an approval must name both as they are on record."""
    with _locked(store):
        return _decide(store, proposal_id, decision, by, comment,
                       (shown_sha256, shown_preview_sha256), runlog_path, run_id)  # fmt: skip


def _decide(
    store: ProposalStore,
    proposal_id: str,
    decision: str,
    by: str,
    comment: str,
    shown: tuple[str | None, str | None],
    runlog_path: Path | None,
    run_id: str | None,
) -> Proposal:
    proposal = store.load(proposal_id)
    if proposal.via != "pipeline":
        raise ApprovalRefused(
            "this was proposed through the write tool; decide the fix the pipeline gates"
        )
    _check(proposal, decision, comment, *shown)
    record = {
        "by": by,
        "at": utc_now(),
        "decision": decision,
        "comment": comment.strip() or None,
        "patch_sha256": proposal.patch_sha256,
        "proposal_sha256": proposal.proposal_sha256,
        "preview_sha256": preview_sha256(proposal),
        "gate_decision": proposal.gate_decision["decision"],  # type: ignore[index]
        "record_sha256": proposal.record_sha256(),
    }
    decided = proposal.with_approval(record)
    store.save(decided)
    if decision == REQUEST_CHANGE:
        _append_constraint(store.run_dir / "constraints.jsonl", decided)
    _log(decided, runlog_path or store.run_dir / "runlog.jsonl", run_id)
    return decided


def pending(store: ProposalStore) -> list[Proposal]:
    """Gated, undecided proposals a person may approve (allow or ask_human, never block)."""
    return [
        p
        for p in store.list()
        if p.approval is None
        and p.via == "pipeline"
        and (p.gate_decision or {}).get("decision") in (R.ALLOW, R.ASK_HUMAN)
    ]


def wait_for_decision(
    store: ProposalStore,
    proposal_id: str,
    timeout_s: float,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any] | None:
    """Block until a person decides on the page or terminal; None on timeout."""
    deadline = clock() + max(0.0, timeout_s)
    while True:
        approval = store.load(proposal_id).approval
        if approval is not None:
            return approval
        if clock() >= deadline:
            return None
        sleep(POLL_S)


def is_unchanged_since_approval(proposal: Proposal) -> bool:
    """The record still matches what the person approved (nothing edited afterwards),
    including the sealed preview of the cluster change they saw."""
    a = proposal.approval or {}
    before = proposal.with_approval(None)  # type: ignore[arg-type]
    return (
        a.get("record_sha256") == before.record_sha256()
        and a.get("patch_sha256") == proposal.patch_sha256
        and a.get("preview_sha256") == preview_sha256(proposal)
        and (a.get("decision") != APPROVE or preview_mod.is_sealed(proposal.preview))
    )


def pending_constraints(run_dir: Path) -> list[str]:
    """Tier 1 reads these as constraints on its next proposal."""
    path = Path(run_dir) / "constraints.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["constraint"] for line in path.read_text().splitlines() if line]


def _append_constraint(path: Path, proposal: Proposal) -> None:
    a = proposal.approval or {}
    row = {
        "at": a["at"],
        "by": a["by"],
        "proposal_id": proposal.proposal_id,
        "constraint": a["comment"],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _log(proposal: Proposal, path: Path, run_id: str | None) -> None:
    a = proposal.approval or {}
    append_runlog(
        Path(os.environ.get("VERDICT_RUNLOG", path)),
        run_id=run_id or os.environ.get("RUN_ID") or new_id("run"),
        incident_id=proposal.incident_id,
        component="approval",
        tier=TIERS[proposal.source],
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=0.0,
        tool="approval.human",
        args_digest=args_digest([proposal.proposal_id, a["decision"], a["patch_sha256"]]),
        ok=a["decision"] == APPROVE,
        result_summary=f"{a['decision']} by {a['by']} (patch {a['patch_sha256'][:12]})",
        evidence_id=new_id("ev"),
        extra={"proposal_id": proposal.proposal_id, "decision": a["decision"], "by": a["by"]},
    )


# --- terminal -----------------------------------------------------------------------------


def summary_text(p: Proposal) -> str:
    gate = p.gate_decision or {}
    lines = [
        f"Proposal {p.proposal_id} ({p.source}, {p.action}) for {p.incident_id}",
        f"Gate: {gate.get('decision')}   reasons: {', '.join(gate.get('reasons', [])) or 'none'}",
    ]
    lines += [
        f"  {c['name']:<12} {c['status']:<10} {c.get('reason') or ''}"
        for c in gate.get("checks", [])
    ]
    flag = advisory.summary_line(p.guard_advisory)  # a flag only; the gate decided above
    lines += [
        *([flag] if flag else []),
        "",
        f"Why: {p.rationale or '(none)'}",
        f"Evidence: {', '.join(p.evidence_ids) or '(none)'}",
        "",
    ]
    lines += [preview_mod.text(p.preview), ""]
    return "\n".join(lines) + (p.diff or f"resync {p.target_label} to Git HEAD")


def review(store: ProposalStore, read: Callable[[str], str] = input) -> Proposal | None:
    items = pending(store)
    if not items:
        print("Nothing is waiting for approval.")
        return None
    p = items[-1]
    print(summary_text(p))
    choice = read("\n[a]pprove, [r]eject, or ask for a [c]hange? ").strip().lower()[:1]
    decision = {"a": APPROVE, "r": REJECT, "c": REQUEST_CHANGE}.get(choice)
    if decision is None:
        print("No decision recorded.")
        return None
    comment = read("What should change? ") if decision == REQUEST_CHANGE else ""
    return decide(store, p.proposal_id, decision, by=approver(), comment=comment,
                  shown_sha256=p.patch_sha256, shown_preview_sha256=preview_sha256(p))  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.gate.approval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="decide the latest pending proposal in the terminal")
    r.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        review(ProposalStore(args.run_dir))
    except ApprovalRefused as exc:
        print(f"Not recorded: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
