"""Sections 1, 3, 5 and 6 (verdict box, impact, root cause, resolution), filled by code.

Every fact cites the evidence its words and numbers come from; a number the report computes
(a duration, a sum, a count) cites the `report.derive` line that holds it (derive.py).
"""

from __future__ import annotations

import html
import re
from typing import Any

from postmortem.context import SEVERITY_RANK, Ctx, cause_name
from postmortem.load import iso, parse_utc
from postmortem.model import Fact

Q_OPEN, Q_CLOSE = "“", "”"
_MARKDOWN = re.compile(r"([\\`*_\[\]|#!~])")
_LABEL = re.compile(r"^[a-z][a-z0-9_.-]*$")  # cause labels (faults/causes.yaml)
# verdict 1.0 decisions (contracts/verdict.schema.json); 0.1's `proceed` kept for old runs
DECISIONS = {
    "fixed": "fixed",
    "fix_applied_unverified": "fix applied, not verified",
    "ask_human": "asked a human",
    "no_action": "no action",
    "blocked": "blocked by the gate",
    "proceed": "fix",
}


def safe(text: Any) -> str:
    """Untrusted text made inert: one line, Markdown metacharacters escaped, HTML escaped.

    It can't start a heading, table cell, link, code span or citation group `[ev-…]`.
    """
    one_line = " ".join(str(text).split())
    return html.escape(_MARKDOWN.sub(r"\\\1", one_line), quote=False)


def quote(text: str) -> str:
    """Quoted input text: one citation unit, never split into sentences."""
    return Q_OPEN + safe(str(text).replace(Q_CLOSE, "'")) + Q_CLOSE


def _flag(value: Any) -> str:
    """A yes/no field from a platform file: yes, no or unknown; anything else is quoted."""
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return quote(str(value))


def code(text: Any) -> str:
    """Platform text shown as a code span (backslashes would show literally inside one)."""
    return "`" + " ".join(str(text).replace("`", "'").split()) + "`"


def label(cause: Any) -> str:
    """A cause label as code, or quoted text if it isn't a well-formed label."""
    return f"`{cause}`" if isinstance(cause, str) and _LABEL.match(cause) else quote(str(cause))


# --- 3. Impact ------------------------------------------------------------------------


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
    name = f"{safe(alert['name'])} ({safe(alert['severity'])})"
    text = f"{name} {quote(said)}" if said else name
    return Fact(f"User-facing symptom: {text}.", (ctx.doc_ev("incident"),))


def impact(ctx: Ctx) -> list[Fact]:
    inc = ctx.doc_ev("incident")
    services = ", ".join(safe(s) for s in ctx.services())
    service_ids = (inc, ctx.doc_ev("verdict")) if ctx.verdict.get("fix") else (inc,)
    first = ctx.alerts_by_start[0]
    facts = [
        Fact(f"Affected services: {services}.", service_ids)
        if services
        else Fact("Affected services: unknown."),
        _symptom(ctx),
        Fact(f"Start: {iso(ctx.start)} ({safe(first['name'])} fired first).", (inc,)),
    ]
    end = ctx.end()
    if end:
        when, how, ids = end
        duration = ctx.derived("duration")
        facts.append(Fact(f"End: {iso(when)} ({how}).", ids))
        facts.append(Fact(f"Duration: {duration}.", (inc, *ids, ctx.derive_ev())))
    else:
        facts.append(Fact("End: unknown (no verified fix or resolved alerts in the evidence)."))
        facts.append(Fact("Duration: unknown."))
    err = _metric_fact(ctx, "metric.error_rate", "peak")
    facts.append(
        Fact(
            f"Peak error rate: {err[0] * 100:.1f}% ({safe(err[1]['subject']['name'])}).",
            (err[1]["evidence_id"],),
        )
        if err
        else Fact("Peak error rate: unknown (no error-rate query in evidence).")
    )
    p95 = _metric_fact(ctx, "metric.latency_p95", "peak_ms")
    facts.append(
        Fact(
            f"Peak p95 latency: {p95[0]:.0f} ms ({safe(p95[1]['subject']['name'])}).",
            (p95[1]["evidence_id"],),
        )
        if p95
        else Fact("Peak p95 latency: unknown (no latency query in evidence).")
    )
    return facts


# --- 5. Root cause --------------------------------------------------------------------


def _human_decision(ctx: Ctx) -> Fact:
    a = ctx.approval()
    if a.state == "pending":
        return Fact("Human decision: pending, no approval recorded yet.", ctx.approval_ids())
    chose = f" chose {label(a.choice)} and" if a.choice else ""
    at = f" at {iso(a.at)}" if a.at else ""
    return Fact(f"Human decision: {code(a.by)}{chose} {a.state} the fix{at}.", ctx.approval_ids())


def agent_claims(ctx: Ctx, *, hidden: bool) -> list[Fact]:
    """The agent's own cited findings, or one line saying they were withheld (code fallback)."""
    claims = ctx.verdict["claims"]
    if not hidden:
        return [
            Fact(f"Agent finding: {quote(c['text'])}.", tuple(c["evidence_ids"])) for c in claims
        ]
    if not claims:
        return []
    n = ctx.derived("claims_count")
    return [
        Fact(
            f"Agent findings: {n} not shown because the claim check failed; see verdict.json.",
            (ctx.doc_ev("verdict"), ctx.derive_ev()),
        )
    ]


def root_cause(ctx: Ctx, *, hide_claims: bool = False) -> list[Fact]:
    v, vev = ctx.verdict, ctx.doc_ev("verdict")
    facts = [Fact(f"Agent decision: {code(v['decision'])} at Tier {v['tier']}.", (vev,))]
    causes = v["cause_set"]
    if not causes:
        facts.append(Fact(f"No cause was named (decision {code(v['decision'])}).", (vev,)))
    for c in causes:
        facts.append(
            Fact(
                f"Cause {label(cause_name(c))} scored {c['score']:.2f}.",
                (*ctx.known(c["evidence_ids"]), vev),
            )
        )
    if causes:
        level = f"{v['coverage_level']:.0%}"
        facts.append(Fact(f"The cause set is a conformal set at {level} target coverage.", (vev,)))
    if len(causes) > 1:
        facts.append(
            Fact(
                f"The cause set has {ctx.derived('cause_count')} causes, so the evidence did not "
                "single out one and a person had to decide.",
                (vev, ctx.derive_ev()),
            )
        )
        facts.append(_human_decision(ctx))
    return facts + agent_claims(ctx, hidden=hide_claims)


def refuted(ctx: Ctx) -> list[Fact]:
    """What the Skeptic refuted, from its run-log lines (S2: component `tier1.skeptic`).

    One line per Skeptic round; `extra.refuted: [{cause, reason}]` lists what it refuted (an
    empty list: nothing that round). A line with `extra.event == "self_correction"` means the
    Skeptic changed the answer; it is reported as that, not as a refutation. A skeptic line
    without `extra.refuted` (another agent's format) is shown by its summary.
    """
    facts = []
    for line in ctx.bundle.runlog:
        if "skeptic" not in line["component"].split("."):
            continue
        ev, extra = (line["evidence_id"],), line.get("extra") or {}
        if extra.get("event") == "self_correction":
            facts.append(
                Fact(f"The Skeptic changed the answer: {quote(line['result_summary'])}.", ev)
            )
            continue
        listed = extra.get("refuted")
        if not isinstance(listed, list):
            facts.append(Fact(f"Skeptic: {quote(line['result_summary'])}.", ev))
            continue
        for item in listed:
            item = item if isinstance(item, dict) else {"cause": item}
            reason = f" ({quote(item['reason'])})" if item.get("reason") else ""
            cause = label(item.get("cause", "unknown"))
            facts.append(Fact(f"Refuted by the Skeptic: {cause}{reason}.", ev))
    return facts


# --- 6. Resolution --------------------------------------------------------------------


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


def provenance(ctx: Ctx) -> str:
    """Are the platform's apply/verify results authenticated? Separate from the outcome."""
    b = ctx.bundle
    if not b.apply:
        return "not_applicable"
    statuses = [signature_status(doc) for doc in (b.apply, b.verify) if doc]
    if "signature INVALID" in statuses:
        return "invalid"
    if any(s.startswith("sign") and s != "signature OK" for s in statuses):
        return "unchecked"
    if "unsigned" in statuses:
        return "unsigned"
    return "valid"


def outcome(ctx: Ctx) -> str:
    """What happened operationally: fixed, fix reverted, verify failed, not applied, no fix."""
    b = ctx.bundle
    if not ctx.verdict.get("fix"):
        return "no fix"
    if not b.apply:
        return "not applied"
    if b.apply.get("reverted"):
        return "fix reverted"
    if ctx.verified and not (b.verify and not b.verify["pass"]):
        return "fixed"
    return "verify failed"


def _approval_fact(ctx: Ctx) -> Fact:
    a = ctx.approval()
    if a.state == "pending":
        return Fact("Approval: pending.", ctx.approval_ids())
    at = f" at {iso(a.at)}" if a.at else ""
    return Fact(f"{a.state.capitalize()} by {code(a.by)}{at}.", ctx.approval_ids())


def _apply_facts(ctx: Ctx) -> list[Fact]:
    apply, ids = ctx.bundle.apply, ctx.apply_ids()
    commit = (apply.get("commit") or "none")[:10]
    facts = [
        Fact(
            f"Apply-and-check outcome: {safe(apply['outcome'])} (contract "
            f"{code(apply['contract'])}, commit {code(commit)}).",
            ids,
        )
    ]
    failed = (apply.get("verify") or {}).get("failed_checks") or []
    if failed:
        facts.append(Fact(f"Failed checks: {', '.join(code(f) for f in failed)}.", ids))
    if apply.get("reverted"):
        back = apply.get("back_to_prefix_state")
        revert = code((apply.get("revert_commit") or "none")[:10])
        facts.append(
            Fact(
                f"The fix was reverted in commit {revert}; back to the pre-fix state: "
                f"{_flag(back)}.",
                ids,
            )
        )
    for refusal in apply.get("refusals", []):
        facts.append(Fact(f"Verify refused: {quote(str(refusal))}.", ids))
    for error in apply.get("apply_errors", []):
        facts.append(Fact(f"Apply error: {quote(str(error))}.", ids))
    return facts


def _verify_fact(ctx: Ctx) -> Fact:
    verify = ctx.bundle.verify
    window = f"{iso(parse_utc(verify['started']))} to {iso(parse_utc(verify['ended']))}"
    return Fact(
        f"Verify checks: {ctx.derived('verify_checks')} passed "
        f"(contract {code(verify['contract'])}, {window}).",
        (*ctx.verify_ids(), ctx.derive_ev()),
    )


def _check_fact(ctx: Ctx, key: str, name: str) -> Fact:
    result = (ctx.bundle.apply or {}).get(key)
    if isinstance(result, dict) and isinstance(result.get("pass"), bool):
        verdict = "pass" if result["pass"] else "fail"
        detail = f" {quote(result['detail'])}" if result.get("detail") else ""
        return Fact(f"{name} check: {verdict}{detail}.", ctx.apply_ids())
    return Fact(f"{name} check: unknown (not reported by verify).")


def resolution(ctx: Ctx) -> tuple[list[Fact], str | None]:
    fix, vev = ctx.verdict.get("fix"), ctx.doc_ev("verdict")
    if not fix:
        return [
            Fact(f"No fix was proposed (decision {code(ctx.verdict['decision'])}).", (vev,))
        ], None
    t = fix["target"]
    facts = [
        Fact(
            f"Fix: change {t['kind']} {safe(t['namespace'])}/{safe(t['name'])} (diff below).",
            (vev,),
        ),
        *runbook_fact(ctx),
        *gate_fact(ctx),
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


# --- 1. Verdict box -------------------------------------------------------------------


def _cause_set(ctx: Ctx) -> str:
    v = ctx.verdict
    if not v["cause_set"]:
        return f"empty ({code(v['decision'])})"
    causes = ", ".join(f"{label(cause_name(c))} {c['score']:.2f}" for c in v["cause_set"])
    return f"{causes} at {v['coverage_level']:.0%} coverage"


def _outcome_ids(ctx: Ctx) -> tuple[str, ...]:
    end = ctx.end()
    if outcome(ctx) == "fixed" and end:
        return end[2]
    return ctx.apply_ids() if ctx.bundle.apply else (ctx.doc_ev("verdict"),)


def _route_row(ctx: Ctx) -> list[Fact]:
    route = ctx.verdict.get("route")
    if not isinstance(route, dict):
        return []
    rule = f" ({code(route['rule'])})" if route.get("rule") else ""
    ids = (*ctx.known(route.get("evidence_ids")), ctx.doc_ev("verdict"))
    tier = safe(route.get("tier", "unknown"))
    return [Fact(f"Route: Tier {tier}{rule}.", tuple(dict.fromkeys(ids)))]


def runbook_fact(ctx: Ctx) -> list[Fact]:
    """The team runbook the fix followed (verdict `runbook`, agent/runbook_cite.py)."""
    rb = ctx.verdict.get("runbook")
    if not isinstance(rb, dict) or not rb.get("path"):
        return []
    vev = ctx.doc_ev("verdict")
    score = rb.get("score")
    how = (
        f"retrieval rank {int(rb['rank'])}, score {float(score):.3f} by {code(rb.get('model'))}"
        if isinstance(rb.get("rank"), int) and isinstance(score, int | float)
        else f"not retrieved, method {code(rb.get('method'))}"
    )
    match = _flag(rb.get("fix_matches_runbook"))
    facts = [
        Fact(
            f"Runbook: {code(rb['path'])} section {quote(str(rb.get('section')))} ({how}); "
            f"fix matches its documented fix: {match}.",
            (vev,),
        )
    ]
    facts += [Fact(f"Runbook flag: {quote(str(f))}.", (vev,)) for f in rb.get("flags") or []]
    return facts


def gate_fact(ctx: Ctx) -> list[Fact]:
    """The safety gate's decision on the fix (verdict 1.0 `gate`)."""
    gate = ctx.verdict.get("gate")
    if not isinstance(gate, dict):
        return []
    raw = gate.get("reasons")
    reasons = "; ".join(quote(str(r)) for r in raw) if isinstance(raw, list) else ""
    ids = (*ctx.known([gate.get("evidence_id")]), ctx.doc_ev("verdict"))
    because = f" ({reasons})" if reasons else ""
    return [Fact(f"Gate: {code(gate.get('decision', 'unknown'))}{because}.", ids)]


def verify_status(ctx: Ctx) -> str:
    verify = ctx.bundle.verify
    if not verify:
        return "not run"
    return "passed" if verify["pass"] else "failed"


def verdict_box(ctx: Ctx) -> list[Fact]:
    """Section 1: one row per field, each `Label: value.` citing where the value comes from."""
    v, vev, dev = ctx.verdict, ctx.doc_ev("verdict"), ctx.derive_ev()
    decision = DECISIONS.get(v["decision"], safe(v["decision"]))
    healthy = ctx.derived("time_to_healthy")
    status = verify_status(ctx)
    verify_text = (
        f"{status} ({ctx.derived('verify_checks')} checks passed)" if ctx.bundle.verify else status
    )
    verify_ids = (*ctx.verify_ids(), dev) if ctx.bundle.verify else (vev,)
    prov = provenance(ctx)
    prov_ids = tuple(ctx.doc_ev(n) for n in ("apply", "verify") if getattr(ctx.bundle, n))
    return [
        Fact(f"Decision: {decision} ({code(v['decision'])}).", (vev,)),
        Fact(f"Outcome: {outcome(ctx)}.", _outcome_ids(ctx)),
        Fact(f"Tier: {v['tier']}.", (vev,)),
        *_route_row(ctx),
        Fact(f"Cause set: {_cause_set(ctx)}.", (vev,)),
        Fact(f"Frontier use: {ctx.derived('frontier')}.", (dev,)),
        Fact(f"Time to healthy: {healthy}.", (dev,))
        if healthy
        else Fact("Time to healthy: unknown.", (vev,)),
        Fact(f"Verify: {verify_text}.", verify_ids),
        Fact(f"Provenance: {prov}.", prov_ids or (vev,)),
    ]


def verdict_fields(ctx: Ctx) -> dict[str, Any]:
    """report.json `verdict.fields`: the box as plain values."""
    values = ctx.values()
    frontier = values["frontier"]["value"]
    healthy = values.get("time_to_healthy")
    v = ctx.verdict
    return {
        "decision": v["decision"],
        "outcome": outcome(ctx),
        "tier": v["tier"],
        "causes": [{"cause_label": cause_name(c), "score": c["score"]} for c in v["cause_set"]],
        "route_rule": (v.get("route") or {}).get("rule"),
        "coverage_level": v["coverage_level"],
        "frontier_tokens_in": frontier["tokens_in"],
        "frontier_tokens_out": frontier["tokens_out"],
        "frontier_cost_usd": frontier["cost_usd"],
        "time_to_healthy_s": healthy["value"] if healthy else None,
        "verify_status": verify_status(ctx),
        "provenance": provenance(ctx),
    }
