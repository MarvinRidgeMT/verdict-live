"""Optional: a model writes the 2-3 sentence summary from the code-built facts.

Off by default (`--llm-summary` or VERDICT_POSTMORTEM_LLM=1). The model sees only the facts
already in sections 2-5 with their evidence ids, and returns sentences as structured output,
each with the ids it rests on. build.py keeps the result only if every sentence cites ids
from those facts; otherwise, and on any API error or refusal, the template summary stands.
That template is the fallback, so no server-side model fallback is configured.

Every call writes one run-log line (component postmortem.write, tier "1") with tokens and
cost. SDK usage per the claude-api skill (python/claude-api/tool-use.md, Structured Outputs:
`client.messages.parse(..., output_format=<pydantic model>)` -> `response.parsed_output`).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from typing import Any

from pydantic import BaseModel, Field

from postmortem.load import RunBundle
from postmortem.model import Fact
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

MODEL = os.environ.get("VERDICT_POSTMORTEM_MODEL", "claude-opus-5-5")
# USD per million tokens (input, output); claude-api skill model table, cached 2026-11-03.
PRICES = {"claude-opus-5-5": (4.00, 20.00)}
MAX_TOKENS = 4000

SYSTEM = """You write the summary of a blameless incident postmortem for on-call engineers.

You get numbered facts about one incident. Each fact lists the evidence ids it rests on.
Write two or three plain sentences: what broke and when, the cause, and how it ended.

Rules, because a code check rejects anything else:
- Use only the facts given. Copy times, numbers and names exactly; add none of your own.
- Each sentence lists the evidence ids of the facts it uses, taken from those facts.
- One sentence per item. No bullet points, no ids inside the sentence text.
- Say what the system and people did; never assign blame."""


class SummarySentence(BaseModel):
    text: str = Field(description="One sentence, ending with a period, no evidence ids in it.")
    evidence_ids: list[str] = Field(description="Ids copied from the facts this sentence uses.")


class Summary(BaseModel):
    sentences: list[SummarySentence]


def _prompt(facts: Sequence[Fact]) -> str:
    lines = [
        f"{n}. {f.text} (evidence: {', '.join(f.evidence_ids) or 'none'})"
        for n, f in enumerate(facts, start=1)
    ]
    return "Facts:\n" + "\n".join(lines) + "\n\nWrite the summary."


def _log(bundle: RunBundle, model: str, usage: Any, ok: bool, summary: str, t0: float) -> None:
    tokens_in = getattr(usage, "input_tokens", 0) or 0
    tokens_out = getattr(usage, "output_tokens", 0) or 0
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    runlog = bundle.run_dir / "runlog.jsonl"
    append_runlog(
        runlog,
        run_id=os.environ.get("VERDICT_RUN_ID")
        or (bundle.runlog[-1]["run_id"] if bundle.runlog else new_id("run")),
        incident_id=bundle.incident_id,
        component="postmortem.write",
        tier="1",
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=round((tokens_in * price_in + tokens_out * price_out) / 1_000_000, 6),
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool="summary",
        args_digest=args_digest(summary),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=new_id("ev"),
    )


def model_writer(
    bundle: RunBundle, *, client: Any = None, model: str = MODEL
) -> Callable[[Sequence[Fact]], list[Fact]]:
    """A summary writer for build_postmortem; returns [] (template wins) on any failure."""

    def write(facts: Sequence[Fact]) -> list[Fact]:
        t0 = time.perf_counter()
        try:
            import anthropic
            from pydantic import ValidationError
        except ImportError as exc:
            _log(bundle, model, None, False, f"not available: {exc}", t0)
            return []
        try:
            api = client or anthropic.Anthropic()
            response = api.messages.parse(
                model=model,
                max_tokens=MAX_TOKENS,
                output_config={"effort": "low"},  # short, fully specified task
                system=SYSTEM,
                messages=[{"role": "user", "content": _prompt(facts)}],
                output_format=Summary,
            )
        except (anthropic.AnthropicError, ValidationError) as exc:
            # AnthropicError covers API errors and a missing key; ValidationError a bad parse.
            _log(bundle, model, None, False, f"failed: {type(exc).__name__}", t0)
            return []
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            _log(bundle, model, response.usage, False, f"stop {response.stop_reason}", t0)
            return []
        sentences = response.parsed_output.sentences
        _log(bundle, model, response.usage, True, f"{len(sentences)} sentences", t0)
        return [Fact(s.text.strip(), tuple(s.evidence_ids)) for s in sentences]

    return write
