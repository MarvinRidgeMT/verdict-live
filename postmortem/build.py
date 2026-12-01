"""Assemble a Postmortem from a RunBundle.

Everything except the summary is filled by code. The summary comes from a template by
default; an optional writer (e.g. a model, see summary_llm.py) may replace it, but only
if every sentence it returns cites ids taken from the facts it was given.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from postmortem.citations import check, sentences
from postmortem.context import Ctx
from postmortem.load import RunBundle, iso, read_runlog
from postmortem.model import EvidenceRef, Fact, Postmortem
from postmortem.render import cite
from postmortem.retro import follow_ups, went_badly, went_well
from postmortem.sections import impact, resolution, root_cause
from postmortem.timeline import TimelineRow, build_timeline
from verdict_common.runlog import utc_now_iso

SummaryWriter = Callable[[Sequence[Fact]], Sequence[Fact]]
MAX_SUMMARY_SENTENCES = 3


def template_summary(ctx: Ctx) -> list[Fact]:
    first = ctx.alerts_by_start[0]
    services = ", ".join(ctx.services()) or "unknown services"
    facts = [
        Fact(
            f"{first['name']} fired at {iso(ctx.start)} and the incident touched {services}.",
            (ctx.doc_ev("incident"),),
        )
    ]
    v, cause = ctx.verdict, ctx.chosen_cause()
    if cause:
        n, level = len(v["cause_set"]), f"{v['coverage_level']:.0%}"
        decided = ctx.approval()
        confirmed = ctx.confirmed_choice() == cause["cause"]
        picked = f", and {decided.by} confirmed it" if confirmed else ""
        ids = tuple(cause["evidence_ids"]) or (ctx.doc_ev("verdict"),)
        if confirmed:
            ids += (decided.evidence_id,)
        if cause is v["cause_set"][0]:
            lead = "The most likely cause was"
        else:
            lead, picked = f"{decided.by} picked and approved the cause", ""
        facts.append(
            Fact(
                f"{lead} `{cause['cause']}` (score {cause['score']:.2f}, "
                f"one of {n} in a {level} coverage set){picked}.",
                ids,
            )
        )
    else:
        facts.append(Fact(f"The agent named no cause ({v['decision']}).", (ctx.doc_ev("verdict"),)))
    end, fix = ctx.end(), v.get("fix")
    if fix and ctx.verified and end:
        t = fix["target"]
        facts.append(
            Fact(
                f"A change to {t['kind']} {t['namespace']}/{t['name']} passed verify at "
                f"{iso(end[0])}.",
                (ctx.apply_ev(),),
            )
        )
    elif fix and ctx.bundle.apply and ctx.bundle.apply.get("reverted"):
        facts.append(Fact("The proposed fix failed verify and was reverted.", (ctx.apply_ev(),)))
    else:
        facts.append(Fact("No fix has been verified yet.", (ctx.doc_ev("verdict"),)))
    return facts


def _valid_summary(written: Sequence[Fact], allowed: set[str]) -> bool:
    """Accept model text only if it renders to cited single sentences the real check passes."""
    if not 1 <= len(written) <= MAX_SUMMARY_SENTENCES:
        return False
    for fact in written:
        if not isinstance(fact, Fact) or not fact.evidence_ids:
            return False
        if not set(fact.evidence_ids) <= allowed or len(sentences(fact.text)) != 1:
            return False
        if any(ch in fact.text for ch in "\n\r|#`\u201c\u201d"):
            return False
    rendered = "## 1. Summary\n\n" + " ".join(cite(f) for f in written)
    return check(rendered, allowed) == []


def _evidence_index(
    bundle: RunBundle, facts: Sequence[Fact], rows: Sequence[TimelineRow]
) -> tuple[EvidenceRef, ...]:
    runlog = read_runlog(bundle.run_dir / "runlog.jsonl", bundle.incident_id)
    lines = {x["evidence_id"]: x for x in runlog}
    cited = {e for f in facts for e in f.evidence_ids} | {r.evidence_id for r in rows}
    refs = []
    for evidence_id in cited:
        line = lines.get(evidence_id)
        if line:
            refs.append(EvidenceRef(evidence_id, line["component"], line["tool"], line["line_no"]))
        else:
            refs.append(EvidenceRef(evidence_id, "not in run log", None, None))
    return tuple(sorted(refs, key=lambda r: (r.line_no is None, r.line_no or 0, r.evidence_id)))


def build_postmortem(
    bundle: RunBundle, *, now: str | None = None, summary_writer: SummaryWriter | None = None
) -> Postmortem:
    ctx = Ctx(bundle)
    sec_impact, sec_cause = impact(ctx), root_cause(ctx)
    sec_resolution, diff = resolution(ctx)
    summary = template_summary(ctx)
    if summary_writer:
        given = [*sec_impact, *sec_cause, *sec_resolution]
        allowed = {e for f in given for e in f.evidence_ids}
        written = list(summary_writer(given))
        if _valid_summary(written, allowed):
            summary = written
    rows = build_timeline(bundle)
    parts = {
        "summary": summary,
        "impact": sec_impact,
        "root_cause": sec_cause,
        "resolution": sec_resolution,
        "went_well": went_well(ctx),
        "went_badly": went_badly(ctx),
        "follow_ups": follow_ups(ctx),
    }
    every_fact = [f for facts in parts.values() for f in facts]
    return Postmortem(
        incident_id=bundle.incident_id,
        generated_at=now or utc_now_iso(),
        timeline=tuple(rows),
        diff=diff,
        evidence_index=_evidence_index(bundle, every_fact, rows),
        **{k: tuple(v) for k, v in parts.items()},
    )
