"""A model writes the 2-3 sentence summary from the code-built facts (S4: model-written).

The model sees only the facts already in the report with their evidence ids and returns
sentences as structured output, each with the ids it rests on. pipeline.py then runs the
claim check over them like everything else; a failure falls back to the code-only report.
On any error the writer returns [] and the template summary stands.

Two routes, as in the team's eval (`docs/integration/README.md`: model calls go through
`claude -p` signed in to the Max plan, never an API key in the environment):
- `claude_code` (default): `claude -p --output-format json --json-schema …`, run as an argv
  list (no shell) from an empty temp folder, prompt on stdin, with only an allowlisted
  environment, every tool, MCP server, customization and permission prompt switched off.
  Flags checked against `claude --help`, Claude Code 2.1.331 (2026-12-01); the JSON result
  carries `is_error`, `result`, `structured_output` and `usage`. Not `--bare`: it skips
  keychain reads, so the Max-plan login would not load.
- `api`: the Anthropic SDK (`client.messages.parse(..., output_format=...)`), for when an API
  key is the agreed route.

Every call writes one run-log line (component `report.write`, tier `platform` so report
writing never counts as incident spend) with tokens and the list-price cost.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from postmortem.load import RunBundle
from postmortem.model import Fact
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

MODEL = os.environ.get("VERDICT_REPORT_MODEL", "claude-opus-5-5")
ROUTES = ("claude_code", "api")
TIMEOUT_S = 120
# Only these reach `claude -p`: no ANTHROPIC_* (it would switch billing to the API key).
ENV_ALLOW = ("PATH", "HOME", "LANG", "LC_ALL", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN")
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


def _usage(usage: Any, key: str) -> int:
    raw = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, 0)
    return raw if isinstance(raw, int) and raw >= 0 else 0


def _log(bundle: RunBundle, model: str, usage: Any, ok: bool, summary: str, t0: float) -> None:
    tokens_in = _usage(usage, "input_tokens")
    tokens_out = _usage(usage, "output_tokens")
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    runlog = bundle.runlog_path
    append_runlog(
        runlog,
        run_id=bundle.run_id,
        incident_id=bundle.incident_id,
        component="report.write",
        tier="platform",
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


def claude_argv(model: str) -> list[str]:
    """`claude -p` with structured output and nothing else switched on."""
    return [
        "claude",
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(Summary.model_json_schema(), separators=(",", ":")),
        "--model",
        model,
        "--system-prompt",
        SYSTEM,
        "--tools",
        "",
        "--strict-mcp-config",
        "--safe-mode",
        "--permission-prompts",
        "none",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]


def _child_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ENV_ALLOW if os.environ.get(k)}


def _facts_from(sentences: Any) -> list[Fact]:
    parsed = Summary.model_validate({"sentences": sentences})
    return [Fact(x.text.strip(), tuple(x.evidence_ids)) for x in parsed.sentences]


def _claude_code(bundle: RunBundle, model: str, runner: Callable[..., Any]) -> Callable:
    def write(facts: Sequence[Fact]) -> list[Fact]:
        t0 = time.perf_counter()
        try:
            with tempfile.TemporaryDirectory(prefix="report-summary-") as cwd:
                done = runner(
                    claude_argv(model),
                    input=_prompt(facts),
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_S,
                    cwd=cwd,
                    env=_child_env(),
                    check=False,
                )
            result = json.loads(done.stdout or "{}")
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            _log(bundle, model, None, False, f"claude -p failed: {type(exc).__name__}", t0)
            return []
        usage = result.get("usage") if isinstance(result, dict) else None
        if not isinstance(result, dict) or result.get("is_error"):
            why = str(result.get("result", "error"))[:120] if isinstance(result, dict) else "?"
            _log(bundle, model, usage, False, f"claude -p error: {why}", t0)
            return []
        output = result.get("structured_output")
        try:
            facts_out = _facts_from((output or {}).get("sentences"))
        except (ValidationError, AttributeError, TypeError):
            _log(bundle, model, usage, False, "claude -p: no valid structured output", t0)
            return []
        _log(bundle, model, usage, True, f"{len(facts_out)} sentences", t0)
        return facts_out

    return write


def _api(bundle: RunBundle, model: str, client: Any) -> Callable:
    def write(facts: Sequence[Fact]) -> list[Fact]:
        t0 = time.perf_counter()
        try:
            import anthropic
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
        return [Fact(x.text.strip(), tuple(x.evidence_ids)) for x in sentences]

    return write


def model_writer(
    bundle: RunBundle,
    *,
    route: str = "claude_code",
    runner: Callable[..., Any] = subprocess.run,
    client: Any = None,
    model: str = MODEL,
) -> Callable[[Sequence[Fact]], list[Fact]]:
    """A summary writer for build_report; returns [] (template wins) on any failure."""
    if route not in ROUTES:
        raise ValueError(f"route must be one of {ROUTES}, not {route!r}")
    return (
        _claude_code(bundle, model, runner)
        if route == "claude_code"
        else _api(bundle, model, client)
    )
