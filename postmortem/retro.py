"""Sections 6 and 7: what went well or not (from facts) and rule-based follow-up suggestions."""

from __future__ import annotations

from postmortem.context import Ctx, fmt_duration, plural
from postmortem.model import Fact
from postmortem.sections import quote, signature_status

# One suggestion per cause label in faults/causes.yaml (shared taxonomy). {target} is the
# fixed workload. Suggestions are advice, not facts: section 7 is not citation-checked.
FOLLOW_UPS = {
    "memory_limit_too_low": "set a memory alert at 80% of the container limit for {target}",
    "cpu_limit_too_low": "add a CPU-throttling alert for {target}",
    "missing_env_var": "check in CI that every required environment variable of {target} is set",
    "wrong_env_value": "check in CI that addresses and ports in {target}'s environment resolve",
    "probe_misconfigured": "test {target}'s probes against its real port and path before merge",
    "bad_image_tag": "check that {target}'s image tag exists in the registry before merge",
    "unschedulable_resources": "check {target}'s requests against node capacity before merge",
    "rollout_strategy_blocks": "alert when a rollout of {target} is paused or stalled",
    "networkpolicy_blocks_dependency": "test NetworkPolicies against {target}'s callers in CI",
    "injected_latency": "alert when a debug delay setting is present on {target}",
    "configmap_value_wrong": "validate {target}'s ConfigMap values in CI and restart readers",
    "service_selector_mismatch": "alert when {target}'s Service has zero ready endpoints",
    "benign_noise": "tune or silence the alert that fired without user impact",
    "unknown": "add the telemetry that would have named the cause for {target}",
}
DRIFT_SUGGESTION = "turn on Git-only changes for {target} so live edits can't drift from Git"


def _human_checks(ctx: Ctx, status: str) -> list[dict]:
    claims = (ctx.bundle.human or {}).get("claims", [])
    return [c for c in claims if c.get("check", {}).get("status") == status]


def _gate_refusals(ctx: Ctx) -> list[dict]:
    return [x for x in ctx.bundle.runlog if x["component"].startswith("gate") and not x["ok"]]


def went_well(ctx: Ctx) -> list[Fact]:
    facts = []
    if ctx.verdict["tier"] == "0" and not ctx.frontier_lines():
        facts.append(
            Fact(
                "Tier 0 handled the incident with zero frontier-model tokens.",
                (ctx.doc_ev("verdict"),),
            )
        )
    end = ctx.end()
    if ctx.verified and end:
        when, _, ids = end
        facts.append(
            Fact(
                f"Time to healthy: {fmt_duration(when - ctx.start)} from the first alert to a "
                "passing verify.",
                (ctx.doc_ev("incident"), *ids),
            )
        )
    refusals = _gate_refusals(ctx)
    if refusals:
        facts.append(
            Fact(
                f"The gate refused {plural(len(refusals), 'proposed action')} before it reached "
                "the cluster.",
                tuple(x["evidence_id"] for x in refusals),
            )
        )
    confirmed = _human_checks(ctx, "confirmed")
    if confirmed:
        facts.append(
            Fact(
                f"Telemetry confirmed {plural(len(confirmed), 'claim')} from people on call.",
                tuple(c["evidence_id"] for c in confirmed),
            )
        )
    return facts


def went_badly(ctx: Ctx) -> list[Fact]:
    facts = []
    lines = ctx.frontier_lines()
    if lines:
        tokens_in = sum(x["tokens_in"] for x in lines)
        tokens_out = sum(x["tokens_out"] for x in lines)
        cost = sum(x["cost_usd"] for x in lines)
        facts.append(
            Fact(
                f"Tier 0 could not settle it, so Tier 1 used {tokens_in} tokens in and "
                f"{tokens_out} tokens out (${cost:.4f}) over {plural(len(lines), 'model call')}.",
                tuple(x["evidence_id"] for x in lines),
            )
        )
    apply = ctx.bundle.apply
    if apply and apply.get("reverted"):
        named = (apply.get("verify") or {}).get("failed_checks") or []
        failed = ", ".join(named) or "no checks named"
        facts.append(
            Fact(f"The fix was reverted after verify failed ({failed}).", (ctx.apply_ev(),))
        )
    elif not ctx.verified:
        facts.append(Fact("No fix was verified for this incident.", (ctx.doc_ev("verdict"),)))
    if ctx.verify_disagrees:
        facts.append(
            Fact(
                "apply.json and verify.json disagree on whether verify passed, so treat the "
                "outcome with care.",
                (ctx.doc_ev("apply"), ctx.doc_ev("verify")),
            )
        )
    contradicted = _human_checks(ctx, "contradicted")
    if contradicted:
        quotes = ", ".join(quote(c["quote"]) for c in contradicted)
        facts.append(
            Fact(
                f"Telemetry contradicted {plural(len(contradicted), 'claim')} from people on call: "
                f"{quotes}.",
                tuple(c["evidence_id"] for c in contradicted),
            )
        )
    for name, doc in (("apply", apply), ("verify", ctx.bundle.verify)):
        if doc and signature_status(doc) == "signature INVALID":
            facts.append(Fact(f"{name}.json has an invalid signature.", (ctx.doc_ev(name),)))
    return facts


def _drift_seen(ctx: Ctx) -> bool:
    verify = ctx.bundle.verify or {}
    if any(c["name"].startswith("drift") and not c["pass"] for c in verify.get("checks", [])):
        return True
    apply = ctx.bundle.apply or {}
    failed = (apply.get("verify") or {}).get("failed_checks") or []
    notes = [*(apply.get("refusals") or []), *failed]
    return any("drift" in str(n).lower() for n in notes)


def follow_ups(ctx: Ctx) -> list[Fact]:
    target = ctx.target() or "the affected service"
    facts = []
    cause = ctx.chosen_cause()
    if cause and cause["cause"] in FOLLOW_UPS:
        text = FOLLOW_UPS[cause["cause"]].format(target=target)
        facts.append(Fact(f"Suggestion: {text}.", tuple(cause["evidence_ids"])))
    if _drift_seen(ctx):
        ids = (ctx.apply_ev(),) if ctx.bundle.apply else (ctx.verify_ev(),)
        facts.append(Fact(f"Suggestion: {DRIFT_SUGGESTION.format(target=target)}.", ids))
    return facts
