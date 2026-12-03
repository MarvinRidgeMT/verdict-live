"""Tier 0 vs Tier 1: the class.decide fact (act | escalate).

Rule core (always): act only when the top cause is a Tier 0 cause (code playbooks exist), its
score clears ACT_SCORE and beats the runner-up by ACT_MARGIN. With SIE on, GLiNER2.5-Decide
answers the typed questions in decide_questions.yaml and can veto an act (multiple services,
noise, dependency problems) but never turns an escalate into an act: escalating costs tokens,
acting wrongly costs an outage.

GLiNER2.5-Decide reads 512 tokens, questions included (about 174 for ours), and system_one
refuses a longer state instead of cutting it (overflow_policy "error"). So the state is a short
list of the most telling facts (STATE_CHARS), and on INPUT_TOO_LONG the call is retried once
with whole lines cut to half.
"""

from __future__ import annotations

from functools import cache
from typing import Any

import yaml

from evidence import config, sie
from evidence.cause_scores import target_of
from evidence.text import clip, mask

QUESTIONS_PATH = config.PACKAGE_DIR / "decide_questions.yaml"
TIER0_CAUSES = frozenset(
    {
        "memory_limit_too_low",
        "missing_env_var",
        "bad_image_tag",
        "unschedulable_resources",
        "probe_misconfigured",
    }
)
ACT_SCORE = 0.80
ACT_MARGIN = 0.30
VETO_P = 0.65  # a veto question answered "the wrong way" with P >= this blocks act


@cache
def questions() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(QUESTIONS_PATH.read_text(encoding="utf-8"))["questions"]


# ~1,000 chars of facts and log lines fit the 338 tokens the questions leave (live check,
# docs/evidence/live-check.md); INPUT_TOO_LONG still gets one retry at half.
STATE_CHARS = 1000
LINE_CHARS = 200
# Most telling first. log.error_template and log.entities are left out: templates are listed
# once below, and entities only restate error lines already shown.
STATE_ORDER = ("container.", "pod.", "event.", "alert.", "log.first_error_line", "change.")


def _rank(kind: str) -> int | None:
    return next((i for i, p in enumerate(STATE_ORDER) if kind.startswith(p)), None)


def shrink(state: str, limit: int) -> str:
    """Whole lines from the top while they fit in `limit` chars."""
    out: list[str] = []
    size = 0
    for line in state.splitlines():
        if size + len(line) + (1 if out else 0) > limit:
            break
        size += len(line) + (1 if out else 0)
        out.append(line)
    return "\n".join(out)


def state_text(
    facts: list[dict[str, Any]], templates: list[dict[str, Any]], limit: int = STATE_CHARS
) -> str:
    """The incident as short lines for the decide model: rule facts by STATE_ORDER, then log
    templates not already shown, cut to whole lines within `limit` chars."""
    ranked = sorted(
        (rank, i, f) for i, f in enumerate(facts) if (rank := _rank(f["kind"])) is not None
    )
    lines = [f"- {clip(f['text'], LINE_CHARS)}" for _, _, f in ranked]
    shown = [mask(ln) for ln in lines]
    for t in templates[:10]:
        if any(t["template"][:80] in s for s in shown):
            continue  # same text as a first error line above
        line = f"- log ({t['service']}, x{t['count']}): {clip(t['template'], LINE_CHARS)}"
        lines.append(line)
        shown.append(mask(line))
    lines = list(dict.fromkeys(lines))
    return shrink("\n".join(lines), limit) if lines else "No facts."


def rule_decision(scores: dict[str, float]) -> tuple[str, list[str]]:
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if not ranked:
        return "escalate", ["no cause candidates"]
    (k1, p1), p2 = ranked[0], (ranked[1][1] if len(ranked) > 1 else 0.0)
    label, _ = target_of(k1)
    why = [f"top {k1} p={p1:.2f}, runner-up p={p2:.2f}"]
    if label not in TIER0_CAUSES:
        return "escalate", why + [f"{label} has no Tier 0 playbook"]
    if p1 < ACT_SCORE or p1 - p2 < ACT_MARGIN:
        return "escalate", why + [f"needs p>={ACT_SCORE} and margin>={ACT_MARGIN}"]
    return "act", why


def ask(state: str) -> dict[str, float]:
    """{qid: P(yes)} from SIE. Raises SieError (caller falls back to rules only)."""
    qs = {
        q: {"type": v["type"], "instructions": " ".join(v["instructions"].split())}
        for q, v in questions().items()
    }
    answers = sie.decide("decide", state, qs)
    out = {}
    for q, a in answers.items():
        p = a.get("noul") if isinstance(a, dict) else a
        try:
            out[q] = float(p)
        except (TypeError, ValueError):
            continue
    return out


def decide(scores: dict[str, float], state: str, use_sie: bool) -> dict[str, Any]:
    """{label, score, target, source, answers, why, fallback}. `target` is the top cause's
    `Kind/ns/name` (None without candidates); `score` is the confidence in `label`: act = the
    top cause's p; escalate by a veto = that answer's P (the strongest veto); escalate by the
    rule = 1 - top p (so Tier 0's own threshold still decides close calls); no candidates = 1."""
    label, why = rule_decision(scores)
    top = max(scores.items(), key=lambda kv: kv[1], default=None)
    target = target_of(top[0])[1] if top else None
    score = top[1] if label == "act" else (1.0 - top[1] if top else 1.0)
    vetoes: list[float] = []
    answers: dict[str, float] = {}
    source = "rules"
    fallback: str | None = None
    if use_sie:
        try:
            try:
                answers = ask(state)
            except sie.SieInputTooLong:
                shorter = shrink(state, len(state) // 2)
                if not shorter:
                    raise
                why.append(f"state cut to {len(shorter)} chars to fit the decide model")
                answers = ask(shorter)
            source = "rules+sie"
        except sie.SieError as exc:
            fallback = str(exc)[:200]
            why.append(f"decide model unavailable: {exc}"[:200])
    if label == "act":
        for q, spec in questions().items():
            p = answers.get(q)
            if p is None:
                continue
            wants_yes = str(spec["act_if"]).lower() in ("yes", "true")
            bad = (1 - p) >= VETO_P if wants_yes else p >= VETO_P
            if bad:
                vetoes.append(1 - p if wants_yes else p)
                why.append(f"{q} vetoed act (P(yes)={p:.2f})")
        if vetoes:
            label, score = "escalate", max(vetoes)
    return {
        "label": label,
        "score": round(min(1.0, max(0.0, score)), 6),
        "target": target,
        "source": source,
        "answers": answers,
        "why": why,
        "fallback": fallback,
    }
