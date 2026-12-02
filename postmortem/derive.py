"""Numbers the report computes (durations, sums, counts), logged so they can be cited.

The claim check needs every number in a sentence to appear in the payload of an id the
sentence cites. A duration or a token total appears in no tool call: the report computes it.
So the report logs one `report.derive` run-log line whose `extra.values` holds every number
it computed, each with the ids it was computed from, and sentences that show such a number
cite that line. The line is reused on reruns only if it is intact (its sha256 matches its
values) and its values equal the freshly computed ones; otherwise a new line is written.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from postmortem.context import fmt_duration, plural
from postmortem.load import RunBundle, read_runlog
from postmortem.payloads import DERIVE_COMPONENT, canonical_sha
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

if TYPE_CHECKING:
    from postmortem.context import Ctx

TOOL = "derive.values"


def _value(value: Any, display: str, sources: list[str]) -> dict[str, Any]:
    return {"value": value, "display": display, "from": sorted(set(sources))}


def compute(ctx: Ctx) -> dict[str, dict[str, Any]]:
    """Every number the report shows that no single piece of evidence holds."""
    values: dict[str, dict[str, Any]] = {}
    end = ctx.end()
    if end:
        when, _, ids = end
        seconds = int((when - ctx.start).total_seconds())
        sources = [ctx.doc_ev("incident"), *ids]
        values["duration"] = _value(seconds, fmt_duration(when - ctx.start), sources)
        if ctx.verified:
            values["time_to_healthy"] = _value(seconds, fmt_duration(when - ctx.start), sources)
    lines = ctx.frontier_lines()
    t_in, t_out = sum(x["tokens_in"] for x in lines), sum(x["tokens_out"] for x in lines)
    cost = round(sum(x["cost_usd"] for x in lines), 6)
    values["frontier"] = _value(
        {"tokens_in": t_in, "tokens_out": t_out, "cost_usd": cost, "calls": len(lines)},
        f"{t_in} in / {t_out} out tokens, ${cost:.4f} ({plural(len(lines), 'call')})",
        [x["evidence_id"] for x in lines],
    )
    verify = ctx.bundle.verify
    if verify:
        passed = sum(1 for c in verify["checks"] if c["pass"])
        total = len(verify["checks"])
        values["verify_checks"] = _value(
            {"passed": passed, "total": total}, f"{passed} of {total}", [ctx.doc_ev("verify")]
        )
    causes = ctx.verdict["cause_set"]
    values["cause_count"] = _value(len(causes), str(len(causes)), [ctx.doc_ev("verdict")])
    claims = ctx.verdict["claims"]
    values["claims_count"] = _value(len(claims), str(len(claims)), [ctx.doc_ev("verdict")])
    refusals = ctx.gate_refusals()
    values["gate_refusals"] = _value(
        len(refusals), str(len(refusals)), [x["evidence_id"] for x in refusals]
    )
    for status in ("confirmed", "contradicted"):
        found = ctx.human_checks(status)
        values[f"human_{status}"] = _value(
            len(found), str(len(found)), [c["evidence_id"] for c in found]
        )
    return values


def evidence(bundle: RunBundle, values: dict[str, dict[str, Any]]) -> str:
    """Evidence id of an intact `report.derive` line holding exactly `values` (written if new)."""
    sha = canonical_sha(values)
    for line in read_runlog(bundle.runlog_path, bundle.incident_id, bundle.run_id):
        extra = line.get("extra") or {}
        if (
            line["component"] == DERIVE_COMPONENT
            and line["tool"] == TOOL
            and extra.get("sha256") == sha
            and canonical_sha(extra.get("values")) == sha
        ):
            return line["evidence_id"]
    t0 = time.perf_counter()
    evidence_id = new_id("ev")
    append_runlog(
        bundle.runlog_path,
        run_id=bundle.run_id,
        incident_id=bundle.incident_id,
        component=DERIVE_COMPONENT,
        tier="platform",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool=TOOL,
        args_digest=args_digest({"sha256": sha}),
        ok=True,
        result_summary=f"{len(values)} computed values (sha256 {sha[:12]})",
        evidence_id=evidence_id,
        extra={"values": values, "sha256": sha},
    )
    return evidence_id
