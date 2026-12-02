"""Tier 0 vs Tier 1: the class.decide fact (act | escalate).

Rule core (always): act only when the top cause is a Tier 0 cause (code playbooks exist), its
score clears ACT_SCORE and beats the runner-up by ACT_MARGIN. With SIE on, GLiNER2.5-Decide
answers the typed questions in decide_questions.yaml and can veto an act (multiple services,
noise, dependency problems) but never turns an escalate into an act: escalating costs tokens,
acting wrongly costs an outage.
"""

from __future__ import annotations

from functools import cache
from typing import Any

import yaml

from evidence import config, sie
from evidence.cause_scores import target_of
from evidence.text import clip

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


def state_text(
    facts: list[dict[str, Any]], templates: list[dict[str, Any]], limit: int = 3500
) -> str:
    lines = [f"- {f['text']}" for f in facts if not f["kind"].startswith("class.")][:25]
    lines += [f"- log ({t['service']}, x{t['count']}): {t['template']}" for t in templates[:10]]
    return clip("\n".join(lines), limit) if lines else "No facts."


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
    label, why = rule_decision(scores)
    answers: dict[str, float] = {}
    source = "rules"
    if use_sie:
        try:
            answers = ask(state)
            source = "rules+sie"
        except sie.SieError as exc:
            why.append(f"decide model unavailable: {exc}"[:200])
    if label == "act":
        for q, spec in questions().items():
            p = answers.get(q)
            if p is None:
                continue
            wants_yes = str(spec["act_if"]).lower() in ("yes", "true")
            bad = (1 - p) >= VETO_P if wants_yes else p >= VETO_P
            if bad:
                label = "escalate"
                why.append(f"{q} vetoed act (P(yes)={p:.2f})")
    return {"label": label, "source": source, "answers": answers, "why": why}
