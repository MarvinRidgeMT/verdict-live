"""What helped and what didn't (end of section 6, claim-checked) and section 7 follow-ups."""

from __future__ import annotations

from postmortem.context import Ctx, cause_name, plural
from postmortem.model import Fact
from postmortem.sections import code, outcome, quote, signature_status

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


def went_well(ctx: Ctx) -> list[Fact]:
    facts = []
    if ctx.verdict["tier"] == "0" and not ctx.frontier_lines():
        facts.append(
            Fact(
                "Tier 0 handled the incident with zero frontier-model tokens.",
                (ctx.doc_ev("verdict"),),
            )
        )
    end, healthy = ctx.end(), ctx.derived("time_to_healthy")
    if ctx.verified and end and healthy:
        facts.append(
            Fact(
                f"Time to healthy: {healthy} from the first alert to a passing verify.",
                (ctx.doc_ev("incident"), *end[2], ctx.derive_ev()),
            )
        )
    refusals = ctx.gate_refusals()
    if refusals:
        n = len(refusals)
        facts.append(
            Fact(
                f"The gate refused {plural(n, 'proposed action')} before it reached the cluster.",
                (*(x["evidence_id"] for x in refusals), ctx.derive_ev()),
            )
        )
    confirmed = ctx.human_checks("confirmed")
    if confirmed:
        facts.append(
            Fact(
                f"Telemetry confirmed {plural(len(confirmed), 'claim')} from people on call.",
                (*(c["evidence_id"] for c in confirmed), ctx.derive_ev()),
            )
        )
    return facts


def went_badly(ctx: Ctx) -> list[Fact]:
    facts = []
    lines = ctx.frontier_lines()
    if lines:
        facts.append(
            Fact(
                f"The incident needed Tier 1, which used {ctx.derived('frontier')}.",
                (*(x["evidence_id"] for x in lines), ctx.doc_ev("verdict"), ctx.derive_ev()),
            )
        )
    apply = ctx.bundle.apply
    if apply and apply.get("reverted"):
        named = (apply.get("verify") or {}).get("failed_checks") or []
        failed = ", ".join(code(n) for n in named) or "no checks named"
        facts.append(Fact(f"The fix was reverted after verify failed ({failed}).", ctx.apply_ids()))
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
    contradicted = ctx.human_checks("contradicted")
    if contradicted:
        quotes = ", ".join(quote(c["quote"]) for c in contradicted)
        facts.append(
            Fact(
                f"Telemetry contradicted {plural(len(contradicted), 'claim')} from people on call: "
                f"{quotes}.",
                (*(c["evidence_id"] for c in contradicted), ctx.derive_ev()),
            )
        )
    claimed, shown = ctx.verdict["decision"], outcome(ctx)
    if claimed == "fixed" and shown != "fixed":
        facts.append(
            Fact(
                f"The agent reported {code(claimed)}, but the evidence shows {shown}.",
                (ctx.doc_ev("verdict"), *(ctx.apply_ids() if apply else ())),
            )
        )
    if ctx.verdict.get("error"):
        facts.append(
            Fact(
                f"The agent stopped early: {quote(ctx.verdict['error'])}.", (ctx.doc_ev("verdict"),)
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
    target = code(ctx.target()) if ctx.target() else "the affected service"
    facts = []
    cause = ctx.chosen_cause()
    key = cause_name(cause).rsplit(".", 1)[-1] if cause else None  # "resource.x" -> "x"
    if key in FOLLOW_UPS:
        text = FOLLOW_UPS[key].format(target=target)
        ids = ctx.known(cause["evidence_ids"]) or (ctx.doc_ev("verdict"),)
        facts.append(Fact(f"Suggestion: {text}.", ids))
    if _drift_seen(ctx):
        ids = (ctx.apply_ev(),) if ctx.bundle.apply else (ctx.verify_ev(),)
        facts.append(Fact(f"Suggestion: {DRIFT_SUGGESTION.format(target=target)}.", ids))
    return facts
