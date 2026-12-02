"""Assemble a Report from a RunBundle.

Everything except the summary is filled by code. The summary comes from a template by
default; a writer (a model, see summary_llm.py) may replace it. Its sentences are kept as
written apart from structural rejects (brackets, Markdown, more than three sentences): the
claim check in pipeline.py decides whether they stand. `code_only=True` is the fallback: the
template summary, and the agent's free-text findings withheld.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence

from postmortem.claimcheck import sentences
from postmortem.context import Ctx, cause_name
from postmortem.load import RunBundle, iso, read_runlog
from postmortem.model import EvidenceRef, Fact, Report
from postmortem.retro import follow_ups, went_badly, went_well
from postmortem.sections import (
    code,
    impact,
    label,
    refuted,
    resolution,
    root_cause,
    safe,
    verdict_box,
    verdict_fields,
)
from postmortem.timeline import TimelineRow, build_timeline
from verdict_common.runlog import utc_now_iso

SummaryWriter = Callable[[Sequence[Fact]], Sequence[Fact]]
MAX_SUMMARY_SENTENCES = 3
_FORBIDDEN_IN_SUMMARY = {
    "[": "brackets",
    "]": "brackets",
    "`": "Markdown",
    "|": "Markdown",
    "#": "Markdown",
    "\n": "a line break",
    "\r": "a line break",
    "\u201c": "quotes",
    "\u201d": "quotes",
}


def template_summary(ctx: Ctx) -> list[Fact]:
    first = ctx.alerts_by_start[0]
    services = ", ".join(safe(s) for s in ctx.services()) or "unknown services"
    facts = [
        Fact(
            f"{safe(first['name'])} fired at {iso(ctx.start)} and the incident touched {services}.",
            (ctx.doc_ev("incident"),),
        )
    ]
    v, cause = ctx.verdict, ctx.chosen_cause()
    if cause:
        n, level = ctx.derived("cause_count"), f"{v['coverage_level']:.0%}"
        decided = ctx.approval()
        confirmed = ctx.confirmed_choice() == cause_name(cause)
        picked = f", and {code(decided.by)} confirmed it" if confirmed else ""
        ids = (*ctx.known(cause["evidence_ids"]), ctx.doc_ev("verdict"), ctx.derive_ev())
        if confirmed:
            ids += ctx.approval_ids()
        if cause is v["cause_set"][0]:
            lead = "The most likely cause was"
        else:
            lead, picked = f"{code(decided.by)} picked and approved the cause", ""
        where = (
            f"the only cause in a {level} coverage set"
            if len(v["cause_set"]) == 1
            else f"one of {n} in a {level} coverage set"
        )
        facts.append(
            Fact(
                f"{lead} {label(cause_name(cause))} (score {cause['score']:.2f}, {where}){picked}.",
                tuple(dict.fromkeys(ids)),
            )
        )
    else:
        facts.append(
            Fact(f"The agent named no cause ({code(v['decision'])}).", (ctx.doc_ev("verdict"),))
        )
    end, fix = ctx.end(), v.get("fix")
    if fix and ctx.verified and end:
        t = fix["target"]
        facts.append(
            Fact(
                f"A change to {t['kind']} {safe(t['namespace'])}/{safe(t['name'])} passed verify "
                f"at {iso(end[0])}.",
                end[2],
            )
        )
    elif fix and ctx.bundle.apply and ctx.bundle.apply.get("reverted"):
        facts.append(Fact("The proposed fix failed verify and was reverted.", ctx.apply_ids()))
    else:
        facts.append(Fact("No fix has been verified yet.", (ctx.doc_ev("verdict"),)))
    return facts


def summary_problems(written: Sequence[Fact]) -> list[tuple[str, str]]:
    """Structural reasons to reject model-written summary sentences (empty = acceptable)."""
    if not 1 <= len(written) <= MAX_SUMMARY_SENTENCES:
        return [(f"{len(written)} sentences", "summary must be 1 to 3 sentences")]
    problems = []
    for fact in written:
        if not isinstance(fact, Fact):
            problems.append((repr(fact)[:200], "not a sentence"))
            continue
        bad = sorted({why for ch, why in _FORBIDDEN_IN_SUMMARY.items() if ch in fact.text})
        if not fact.evidence_ids:
            problems.append((fact.text, "summary sentence has no evidence id"))
        elif bad:
            problems.append((fact.text, f"summary sentence contains {', '.join(bad)}"))
        elif len(sentences(fact.text)) != 1:
            problems.append((fact.text, "summary item is not exactly one sentence"))
    return problems


def _evidence_index(
    bundle: RunBundle, facts: Sequence[Fact], rows: Sequence[TimelineRow]
) -> tuple[EvidenceRef, ...]:
    runlog = read_runlog(bundle.runlog_path, bundle.incident_id, bundle.run_id)
    lines = {x["evidence_id"]: x for x in runlog}
    cited = {e for f in facts for e in f.evidence_ids} | {r.evidence_id for r in rows}
    refs = []
    for evidence_id in cited:
        line = lines.get(evidence_id)
        if line:
            refs.append(
                EvidenceRef(
                    evidence_id,
                    line["component"],
                    line["tool"],
                    line["args_digest"],
                    line["line_no"],
                )
            )
        else:
            refs.append(EvidenceRef(evidence_id, "not in run log", None, None, None))
    return tuple(sorted(refs, key=lambda r: (r.line_no is None, r.line_no or 0, r.evidence_id)))


def _runlog_link(bundle: RunBundle) -> str:
    target = bundle.incident_dir or bundle.run_dir
    return os.path.relpath(bundle.runlog_path, target).replace(os.sep, "/")


def build_report(
    bundle: RunBundle,
    *,
    now: str | None = None,
    summary_writer: SummaryWriter | None = None,
    code_only: bool = False,
) -> Report:
    ctx = Ctx(bundle)
    sec_impact, sec_cause = impact(ctx), root_cause(ctx, hide_claims=code_only)
    sec_resolution, diff = resolution(ctx)
    summary, by_model, problems = template_summary(ctx), False, []
    if summary_writer and not code_only:
        given = [*sec_impact, *sec_cause, *sec_resolution]
        written = list(summary_writer(given))
        if written:
            problems = summary_problems(written)
            summary = [Fact(safe(f.text), tuple(f.evidence_ids)) for f in written]
            by_model = True
    rows = build_timeline(bundle)
    parts = {
        "verdict_box": verdict_box(ctx),
        "summary": summary,
        "impact": sec_impact,
        "root_cause": sec_cause,
        "refuted": refuted(ctx),
        "resolution": sec_resolution,
        "went_well": went_well(ctx),
        "went_badly": went_badly(ctx),
        "follow_ups": follow_ups(ctx),
    }
    every_fact = [f for facts in parts.values() for f in facts]
    return Report(
        incident_id=bundle.incident_id,
        run_id=bundle.run_id,
        generated_at=now or utc_now_iso(),
        verdict_fields=verdict_fields(ctx),
        timeline=tuple(rows),
        diff=diff,
        evidence_index=_evidence_index(bundle, every_fact, rows),
        runlog_link=_runlog_link(bundle),
        summary_by_model=by_model,
        summary_problems=tuple(problems),
        **{k: tuple(v) for k, v in parts.items()},
    )
