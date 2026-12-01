"""Runs HolmesGPT on one incident. Executed INSIDE the verdict-holmes image (see Dockerfile).

It follows the code path of `holmes ask` (holmes/main.py `ask`, tag 0.49.0:
https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/holmes/main.py): the same toolset filter,
the same skill catalog and the same initial messages, so Holmes behaves as its CLI does. We call
the SDK instead of the CLI binary for three reasons: per-call token usage (the CLI only prints a
total), a pre-call token/time cap like the baseline's, and one repair turn when the final JSON
block is missing or invalid (the baseline gets its invalid `final_answer` back as a tool error).

Inputs (read-only mount /in):  run.json, incident.json, task.md, holmes_config.yaml,
                               model_list.yaml, kubeconfig, skills/
Outputs (mount /out):          events.jsonl (appended as it happens, so a killed run still has
                               its token counts), holmes_result.json (at the end)

Module level is stdlib only: the host imports `parse_final_block`, `usage_from_response` and
`check_budget` for tests and for re-validating the answer.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

IN, OUT = Path("/in"), Path("/out")
FENCE = re.compile(r"```json\s*\n(.*?)\n\s*```", re.DOTALL)
REQUIRED = ("cause", "cause_label", "fix_applied", "claims_resolved", "confidence", "explanation")
REPAIR = (
    "Your answer did not end with a valid fenced ```json block: {errors}. Do not investigate "
    "further. Reply with only the ```json block described in your instructions, using exactly "
    "one of the listed cause labels."
)


class TokenCapReached(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------- pure helpers


def _get(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def usage_from_response(usage: Any) -> dict[str, int]:
    """Split a LiteLLM usage object into the four token kinds our prices use.

    For Anthropic, LiteLLM's `prompt_tokens` includes cache reads and cache writes, and it
    also exposes Anthropic's own `cache_read_input_tokens` / `cache_creation_input_tokens`
    (https://docs.litellm.ai/docs/completion/prompt_caching). Uncached input is the remainder.
    """
    prompt = int(_get(usage, "prompt_tokens") or 0)
    read = int(_get(usage, "cache_read_input_tokens") or 0)
    write = int(_get(usage, "cache_creation_input_tokens") or 0)
    return {
        "input_tokens": max(0, prompt - read - write),
        "output_tokens": int(_get(usage, "completion_tokens") or 0),
        "cache_read": read,
        "cache_write": write,
    }


def _total(calls: list[dict[str, Any]]) -> int:
    keys = ("input_tokens", "output_tokens", "cache_read", "cache_write")
    return sum(int(c.get(k) or 0) for c in calls for k in keys)


def check_budget(
    calls: list[dict[str, Any]], token_cap: int, deadline: float | None, now: float
) -> None:
    """Raise before a model call once the run is out of tokens or time (same rule as the
    baseline's loop: checked before each call, total = input + output + cache read + write)."""
    if deadline is not None and now >= deadline:
        raise TokenCapReached("wall_cap")
    if _total(calls) >= token_cap:
        raise TokenCapReached("token_cap")


def validate_answer(ans: Any, labels: list[str]) -> list[str]:
    """Same checks as verdict_eval.baseline.agent.validate_final_answer (a host test keeps the
    two in step)."""
    if not isinstance(ans, dict):
        return ["the json block is not an object"]
    errs = []
    missing = [k for k in REQUIRED if k not in ans]
    if missing:
        errs.append("missing fields: " + ", ".join(missing))
    if ans.get("cause_label") not in labels:
        errs.append(f"cause_label {ans.get('cause_label')!r} is not one of the listed labels")
    for key in ("fix_applied", "claims_resolved"):
        if not isinstance(ans.get(key), bool):
            errs.append(f"{key} must be true or false")
    if "escalate" in ans and not isinstance(ans["escalate"], bool):
        errs.append("escalate must be true or false")
    conf = ans.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        errs.append("confidence must be a number from 0 to 1")
    for key in ("cause", "explanation"):
        if not isinstance(ans.get(key), str) or not ans[key].strip():
            errs.append(f"{key} must be a non-empty string")
    return errs


def parse_final_block(text: str | None, labels: list[str]) -> tuple[dict | None, list[str]]:
    """The last fenced json block that validates wins. No label mapping: a label outside the
    list is an invalid answer, never a guess."""
    blocks = FENCE.findall(text or "")
    if not blocks:
        return None, ["no fenced json block found"]
    errors: list[str] = []
    for raw in reversed(blocks):
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as exc:
            errors.append(f"block is not valid JSON: {exc}")
            continue
        errs = validate_answer(doc, labels)
        if not errs:
            return {**doc, "escalate": bool(doc.get("escalate", False))}, []
        errors.extend(errs)
    return None, errors[:6]


# ---------------------------------------------------------------------- inside the image


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls: list[dict[str, Any]] = []

    def write(self, kind: str, **fields: Any) -> None:
        line = {"kind": kind, "ts": time.time(), **fields}
        if kind == "llm":
            self.calls.append(line)
        with self.path.open("a") as fh:
            fh.write(json.dumps(line, default=str) + "\n")


def _tool_event(data: Any) -> dict[str, Any]:
    result = _get(data, "result") or {}
    status = _get(result, "status")
    return {
        "tool": _get(data, "tool_name") or _get(data, "name"),
        "args": _get(data, "params") or _get(result, "params") or {},
        "invocation": _get(data, "description") or _get(result, "invocation"),
        "ok": str(status).lower().endswith("success"),
        "status": str(status),
        "error": _get(result, "error"),
    }


def _drain(ai: Any, messages: list[dict], log: EventLog, offset: int) -> dict[str, Any]:
    from holmes.utils.stream import StreamEvents  # type: ignore

    for event in ai.call_stream(
        msgs=messages,
        enable_tool_approval=False,  # unapproved commands come back to the model as errors
        request_context={"user_id": "eval"},
        iteration_offset=offset,
    ):
        if event.event == StreamEvents.TOOL_RESULT:
            log.write("tool", **_tool_event(event.data))
        elif event.event == StreamEvents.ANSWER_END:
            return dict(event.data)
    raise RuntimeError("Holmes stream ended without ANSWER_END")


def main() -> int:  # pragma: no cover - runs in the image; covered by the live smoke test
    import litellm  # type: ignore
    from holmes.config import Config  # type: ignore
    from holmes.core.prompt import build_initial_ask_messages  # type: ignore
    from holmes.core.tools import ToolsetTag  # type: ignore

    spec = json.loads((IN / "run.json").read_text())
    log = EventLog(OUT / "events.jsonl")
    started = time.monotonic()
    deadline = started + float(spec["wall_s"])

    def on_success(kwargs: Any, response: Any, start: Any, end: Any) -> None:
        choice = (_get(response, "choices") or [None])[0]
        log.write(
            "llm",
            model=_get(response, "model"),
            latency_ms=(end - start).total_seconds() * 1000 if end and start else None,
            finish_reason=_get(choice, "finish_reason"),
            **usage_from_response(_get(response, "usage")),
        )

    litellm.success_callback = [*litellm.success_callback, on_success]

    config = Config.load_from_file(IN / "holmes_config.yaml")
    ai = config.create_toolcalling_llm(
        toolset_tag_filter=[ToolsetTag.CORE, ToolsetTag.CLI], enable_all_toolsets_possible=True
    )
    inner = ai.llm.completion

    def guarded(*args: Any, **kwargs: Any) -> Any:
        check_budget(log.calls, int(spec["token_cap"]), deadline, time.monotonic())
        return inner(*args, **kwargs)

    ai.llm.completion = guarded
    messages = build_initial_ask_messages(
        (IN / "incident.json").read_text(),
        None,
        ai.tool_executor,
        config.get_skill_catalog(),
        (IN / "task.md").read_text(),
    )
    result: dict[str, Any] = {"stop_reason": "error", "answer_text": None, "turns": 0}
    try:
        end = _drain(ai, messages, log, 0)
        text, turns = end.get("content"), int(end.get("num_llm_calls") or 0)
        _, errs = parse_final_block(text, spec["labels"])
        if errs and turns < int(spec["max_steps"]):
            log.write("repair", errors=errs)
            msgs = [
                *end["messages"],
                {"role": "user", "content": REPAIR.format(errors="; ".join(errs))},
            ]
            end = _drain(ai, msgs, log, turns)
            text, turns = end.get("content"), int(end.get("num_llm_calls") or turns)
        result = {
            "stop_reason": "answer",
            "answer_text": text,
            "turns": turns,
            "messages": end.get("messages"),
        }
    except TokenCapReached as exc:
        result = {"stop_reason": exc.reason, "answer_text": None, "turns": len(log.calls)}
    except Exception as exc:  # noqa: BLE001 - recorded for the adapter, which scores it
        result = {
            "stop_reason": "error",
            "error": f"{type(exc).__name__}: {exc}"[:2000],
            "answer_text": None,
            "turns": len(log.calls),
        }
    result["holmes_version"] = _holmes_version()
    (OUT / "holmes_result.json").write_text(json.dumps(result, default=str, indent=1))
    return 0


def _holmes_version() -> str:  # pragma: no cover
    from importlib.metadata import version

    return version("holmesgpt")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
