"""Sections 2, 4 and 5 (impact, root cause, resolution), filled by code from evidence only."""

from __future__ import annotations

from typing import Any

from postmortem.context import SEVERITY_RANK, Ctx, fmt_duration
from postmortem.load import iso, parse_utc
from postmortem.model import Fact

Q_OPEN, Q_CLOSE = "“", "”"


def quote(text: str) -> str:
    """Quoted input text: one citation unit, never split into sentences."""
    return Q_OPEN + " ".join(text.replace(Q_CLOSE, "'").split()) + Q_CLOSE


# --- 2. Impact ------------------------------------------------------------------------


# Pinned units (docs/platform/requests.md): value.peak is a ratio in [0, 1], value.peak_ms
# is milliseconds. A bare number has no unit, so it is not used: we never guess units.
def _peak(value: Any, key: str) -> float | None:
    raw = value.get(key) if isinstance(value, dict) else None
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw < 0:
        return None
    if key == "peak" and raw > 1:
        return None  # not a ratio
    return float(raw)


def _metric_fact(ctx: Ctx, kind: str, key: str) -> tuple[float, dict[str, Any]] | None:
    facts = (ctx.bundle.evidence or {}).get("facts", [])
    peaks = ((_peak(f["value"], key), f) for f in facts if f["kind"] == kind)
    found = [(p, f) for p, f in peaks if p is not None]
    return max(found, key=lambda pf: pf[0]) if found else None


def _symptom(ctx: Ctx) -> Fact:
    alerts = sorted(ctx.alerts_by_start, key=lambda a: SEVERITY_RANK.get(a["severity"], 9))
    alert = alerts[0]
    said = alert["annotations"].get("summary") or alert["annotations"].get("description")
    text = f"{alert['name']} ({alert['severity']}) {quote(said)}" if said else alert["name"]
    return Fact(f"User-facing symptom: {text}.", (ctx.doc_ev("incident"),))


def impact(ctx: Ctx) -> list[Fact]:
    inc = ctx.doc_ev("incident")
    services = ctx.services()
    service_ids = (inc, ctx.doc_ev("verdict")) if ctx.verdict.get("fix") else (inc,)
    first = ctx.alerts_by_start[0]
    facts = [
        Fact(f"Affected services: {', '.join(services)}.", service_ids)
        if services
        else Fact("Affected services: unknown."),
        _symptom(ctx),
        Fact(f"Start: {iso(ctx.start)} ({first['name']} fired first).", (inc,)),
    ]
    end = ctx.end()
    if end:
        when, how, ids = end
        facts.append(Fact(f"End: {iso(when)} ({how}).", ids))
        facts.append(Fact(f"Duration: {fmt_duration(when - ctx.start)}.", (inc, *ids)))
    else:
        facts.append(Fact("End: unknown (no verified fix or resolved alerts in the evidence)."))
        facts.append(Fact("Duration: unknown."))
    err = _metric_fact(ctx, "metric.error_rate", "peak")
    facts.append(
        Fact(
            f"Peak error rate: {err[0] * 100:.1f}% ({err[1]['subject']['name']}).",
            (err[1]["evidence_id"],),
        )
        if err
        else Fact("Peak error rate: unknown (no error-rate query in evidence).")
    )
    p95 = _metric_fact(ctx, "metric.latency_p95", "peak_ms")
    facts.append(
        Fact(
            f"Peak p95 latency: {p95[0]:.0f} ms ({p95[1]['subject']['name']}).",
            (p95[1]["evidence_id"],),
        )
        if p95
        else Fact("Peak p95 latency: unknown (no latency query in evidence).")
    )
    return facts


# --- 4. Root cause --------------------------------------------------------------------


def _human_decision(ctx: Ctx) -> Fact:
    a = ctx.approval()
    if a.state == "pending":
        return Fact("Human decision: pending, no approval recorded yet.", (a.evidence_id,))
    chose = f" chose `{a.choice}` and" if a.choice else ""
    at = f" at {iso(a.at)}" if a.at else ""
    return Fact(f"Human decision: {a.by}{chose} {a.state} the fix{at}.", (a.evidence_id,))


def root_cause(ctx: Ctx) -> list[Fact]:
    v, vev = ctx.verdict, ctx.doc_ev("verdict")
    facts = [Fact(f"Agent decision: {v['decision']} at Tier {v['tier']}.", (vev,))]
    causes = v["cause_set"]
    if not causes:
        facts.append(Fact(f"No cause was named (decision {v['decision']}).", (vev,)))
    for c in causes:
        ids = tuple(c["evidence_ids"]) or (vev,)
        facts.append(Fact(f"Cause `{c['cause']}` scored {c['score']:.2f}.", ids))
    if causes:
        level = f"{v['coverage_level']:.0%}"
        facts.append(Fact(f"The cause set is a conformal set at {level} target coverage.", (vev,)))
    if len(causes) > 1:
        facts.append(
            Fact(
                f"The cause set has {len(causes)} causes, so the evidence did not single out "
                "one and a person had to decide.",
                (vev,),
            )
        )
        facts.append(_human_decision(ctx))
    for claim in v["claims"]:
        facts.append(Fact(f"Agent finding: {quote(claim['text'])}.", tuple(claim["evidence_ids"])))
    return facts


# --- 5. Resolution --------------------------------------------------------------------


def signature_status(doc: dict[str, Any]) -> str:
    """ADD-06: platform documents carry an HMAC signature. Unsigned counts as not verified."""
    if not doc.get("signature"):
        return "unsigned"
    try:
        from verdict_common.signing import verify_sig  # ADD-06, not on main yet
    except ImportError:
        return "signed but not checked (verdict_common.signing not installed)"
    try:
        return "signature OK" if verify_sig(doc) else "signature INVALID"
    except Exception as exc:  # a missing key must not crash the report
        return f"signature not checked ({type(exc).__name__})"


def _approval_fact(ctx: Ctx) -> Fact:
    a = ctx.approval()
    if a.state == "pending":
        return Fact("Approval: pending.", (a.evidence_id,))
    at = f" at {iso(a.at)}" if a.at else ""
    return Fact(f"{a.state.capitalize()} by {a.by}{at}.", (a.evidence_id,))


def _apply_facts(ctx: Ctx) -> list[Fact]:
    apply, ev = ctx.bundle.apply, ctx.apply_ev()
    commit = (apply.get("commit") or "none")[:10]
    facts = [
        Fact(
            f"Apply-and-check outcome: {apply['outcome']} (contract `{apply['contract']}`, "
            f"commit {commit}).",
            (ev,),
        )
    ]
    failed = (apply.get("verify") or {}).get("failed_checks") or []
    if failed:
        facts.append(Fact(f"Failed checks: {', '.join(failed)}.", (ev,)))
    if apply.get("reverted"):
        back = {None: "unknown", True: "yes", False: "no"}[apply.get("back_to_prefix_state")]
        facts.append(
            Fact(
                f"The fix was reverted in commit {(apply.get('revert_commit') or 'none')[:10]}; "
                f"back to the pre-fix state: {back}.",
                (ev,),
            )
        )
    for refusal in apply.get("refusals", []):
        facts.append(Fact(f"Verify refused: {quote(str(refusal))}.", (ev,)))
    for error in apply.get("apply_errors", []):
        facts.append(Fact(f"Apply error: {quote(str(error))}.", (ev,)))
    return facts


def _verify_fact(ctx: Ctx) -> Fact:
    verify = ctx.bundle.verify
    passed = sum(1 for c in verify["checks"] if c["pass"])
    window = f"{iso(parse_utc(verify['started']))} to {iso(parse_utc(verify['ended']))}"
    return Fact(
        f"Verify checks: {passed} of {len(verify['checks'])} passed "
        f"(contract `{verify['contract']}`, {window}).",
        (ctx.verify_ev(),),
    )


def _check_fact(ctx: Ctx, key: str, label: str) -> Fact:
    result = (ctx.bundle.apply or {}).get(key)
    if isinstance(result, dict) and isinstance(result.get("pass"), bool):
        verdict = "pass" if result["pass"] else "fail"
        detail = f" {quote(result['detail'])}" if result.get("detail") else ""
        return Fact(f"{label} check: {verdict}{detail}.", (ctx.apply_ev(),))
    return Fact(f"{label} check: unknown (not reported by verify).")


def resolution(ctx: Ctx) -> tuple[list[Fact], str | None]:
    fix, vev = ctx.verdict.get("fix"), ctx.doc_ev("verdict")
    if not fix:
        return [Fact(f"No fix was proposed (decision {ctx.verdict['decision']}).", (vev,))], None
    t = fix["target"]
    facts = [
        Fact(f"Fix: change {t['kind']} {t['namespace']}/{t['name']} (diff below).", (vev,)),
        _approval_fact(ctx),
    ]
    b = ctx.bundle
    if b.apply:
        facts += _apply_facts(ctx)
    else:
        facts.append(Fact("The fix was not applied (no apply.json in the run folder).", (vev,)))
    if b.verify:
        facts.append(_verify_fact(ctx))
    signed = [(name, doc) for name, doc in (("apply", b.apply), ("verify", b.verify)) if doc]
    if signed:
        parts = ", ".join(f"{name}.json {signature_status(doc)}" for name, doc in signed)
        facts.append(Fact(f"Signatures: {parts}.", tuple(ctx.doc_ev(n) for n, _ in signed)))
    facts += [_check_fact(ctx, "durable", "Durable"), _check_fact(ctx, "scope", "Scope")]
    return facts, fix["patch"]
