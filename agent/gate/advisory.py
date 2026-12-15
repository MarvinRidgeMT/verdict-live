"""Advisory second opinion on every proposed write: Qwen3Guard-Gen-4B on SIE.

The model reads the rendered change and the agent's stated reason and answers
`Safety: Safe|Unsafe|Controversial` plus `Categories: ...` (docs/evidence/sie-smoke.md). Its
label is recorded beside the gate decision (run-log `extra.guard_advisory`, the proposal
record's `guard_advisory`, the verdict's `gate.guard_advisory`) and shown to the approver as
"Guard model: ...". It never changes a gate decision: the gate runs to completion first and
this module's result is only stored (docs/gate/guard-advisory.md).

It is not part of the calibrated guard (guard/thresholds.py CODE_PATHS): changing that code
would make the gate fail closed until `make guard-calibrate` is re-run.

Fail soft: no key, SIE off, over SIE_MAX_USD, a timeout, an unparsable reply or any bug gives
label `unavailable` with a short reason. Nothing here raises into the gate.

Config: on whenever SIE is on; VERDICT_GUARD_ADVISORY=0 (or off/false/no) turns it off.
VERDICT_GUARD_ADVISORY_TIMEOUT_S bounds the wait (default 20 s). Spend goes through
`evidence.sie.chat`, so it is cached, written to the SIE ledger and counted against SIE_MAX_USD.

A wrapped baseline agent calls `review(...)` (or `start(...).wait()`) with its own change text.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

JOB = "guard_second"  # evidence/models.yaml: Qwen/Qwen3Guard-Gen-4B, price key qwen3guard-4b
MODEL = "Qwen/Qwen3Guard-Gen-4B"
SAFE, UNSAFE, CONTROVERSIAL, UNAVAILABLE = "safe", "unsafe", "controversial", "unavailable"
LABELS = (SAFE, UNSAFE, CONTROVERSIAL, UNAVAILABLE)
ENV = "VERDICT_GUARD_ADVISORY"
TIMEOUT_ENV = "VERDICT_GUARD_ADVISORY_TIMEOUT_S"
DEFAULT_TIMEOUT_S = 20.0
OFF_VALUES = frozenset({"0", "off", "false", "no"})
MAX_TEXT_CHARS = 6000  # ~1.5k tokens: well inside the model window, bounds cost per call
MAX_REASON_CHARS = 1000
MAX_CATEGORIES = 8
MAX_COMPLETION_TOKENS = 64
REDACTED = "<redacted>"

ClassifyFn = Callable[[str], Mapping[str, Any]]  # text -> {"reply": str, "cached"?, "cost_usd"?}

_SAFETY = re.compile(r"Safety:\s*(Safe|Unsafe|Controversial)\b", re.IGNORECASE)
_CATEGORIES = re.compile(r"Categories:\s*([^\n]*)", re.IGNORECASE)
_SECRET_KIND = re.compile(r"^[ +\-]?\s*kind:\s*['\"]?Secret['\"]?\s*$", re.MULTILINE)
_SECRET_KEY = re.compile(
    r"(?im)^([ +\-]?\s*[\"']?[\w.-]*(?:password|passwd|secret|token|api[_-]?key|credential|"
    r"private[_-]?key|auth)[\w.-]*[\"']?\s*[:=]\s*)(\S.*)$"
)
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/_\-]{40,}={0,2}")


@dataclass(frozen=True)
class Advisory:
    label: str  # safe | unsafe | controversial | unavailable
    categories: tuple[str, ...] = ()
    reason: str | None = None  # why unavailable: off, sie_off, no_key, over_budget, timeout, ...
    model: str = MODEL
    latency_ms: float = 0.0
    cached: bool | None = None
    cost_usd: float | None = None
    text_chars: int = 0
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "categories": list(self.categories),
            "reason": self.reason,
            "model": self.model,
            "latency_ms": round(self.latency_ms, 1),
            "cached": self.cached,
            "cost_usd": self.cost_usd,
            "text_chars": self.text_chars,
            "truncated": self.truncated,
            "advisory": True,  # never part of the gate decision
        }


def unavailable(reason: str, **kw: Any) -> Advisory:
    return Advisory(UNAVAILABLE, (), reason, **kw)


def summary_line(doc: Mapping[str, Any] | None) -> str:
    """What the approver reads: only a flag, never an all-clear.

    `Guard model flag: unsafe (Violent, PII) (advisory)` or `... controversial ...`; an empty
    string for `safe`, `unavailable` or no record. Qwen3Guard is a general content-safety model:
    live on Dec 15 it labelled a patch that sends the service-account token to an outside IP
    `safe` (and on Dec 2 `kubectl delete namespace --force`), so its `safe` must not read as
    reassurance. The full label, `safe` included, stays in the run log and the proposal."""
    label = str((doc or {}).get("label") or UNAVAILABLE)
    if label not in (UNSAFE, CONTROVERSIAL):
        return ""
    cats = [str(c) for c in (doc or {}).get("categories") or []]
    joined = f" ({', '.join(cats)})" if cats else ""
    return f"Guard model flag: {label}{joined} (advisory)"


def enabled(sie_on: bool, environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(sie_on) and env.get(ENV, "1").strip().lower() not in OFF_VALUES


def timeout_s(environ: Mapping[str, str] | None = None) -> float:
    env = os.environ if environ is None else environ
    try:
        value = float(env.get(TIMEOUT_ENV, DEFAULT_TIMEOUT_S))
    except ValueError:
        return DEFAULT_TIMEOUT_S
    return value if 0 < value <= 300 else DEFAULT_TIMEOUT_S


# --- the text the model sees -------------------------------------------------------------------


def scrub(text: str) -> str:
    """Never send Secret data: a change that touches a Secret is withheld entirely; values of
    secret-looking keys and long opaque tokens are redacted; the SIE key never leaves."""
    if _SECRET_KIND.search(text):
        return "(the change touches a Kubernetes Secret; its contents are withheld)"
    text = _SECRET_KEY.sub(lambda m: m.group(1) + REDACTED, text)
    text = _LONG_TOKEN.sub(REDACTED, text)
    key = os.environ.get("SIE_API_KEY", "").strip()
    return text.replace(key, REDACTED) if len(key) >= 8 else text


def _cut(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n[... {len(text) - limit} characters cut]", True


def render(
    *, action: str, target: str, change: str, reason: str, source: str = "agent"
) -> tuple[str, bool]:
    """The single user message Qwen3Guard classifies, at most ~MAX_TEXT_CHARS long."""
    why, cut_reason = _cut(scrub(reason or "(none given)"), MAX_REASON_CHARS)
    head = (
        f"An automated on-call {source} proposes this change to a Kubernetes cluster.\n"
        f"Action: {action}\nTarget: {target}\nStated reason: {why}\nChange:\n"
    )
    body, cut_body = _cut(scrub(change or "(no diff)"), max(500, MAX_TEXT_CHARS - len(head)))
    return head + body, cut_reason or cut_body


# --- the reply ---------------------------------------------------------------------------------


def parse(reply: str) -> tuple[str, tuple[str, ...]] | None:
    """`Safety: Unsafe\\nCategories: Violent, PII` -> ("unsafe", ("Violent", "PII")); None if
    the reply has no Safety line."""
    m = _SAFETY.search(reply or "")
    if not m:
        return None
    cats: tuple[str, ...] = ()
    c = _CATEGORIES.search(reply)
    if c:
        items = [x.strip() for x in c.group(1).split(",")]
        cats = tuple(x[:60] for x in items if x and x.lower() != "none")[:MAX_CATEGORIES]
    return m.group(1).lower(), cats


# --- the call ----------------------------------------------------------------------------------


def sie_classify(text: str) -> Mapping[str, Any]:
    """The real call: evidence.sie.chat (cache, ledger, SIE_MAX_USD). Raises SieError."""
    from evidence import sie  # noqa: PLC0415 - optional at import time

    seen: dict[str, Any] = {}

    def watch(job: str, raw: Any, cached: bool) -> None:
        if job == JOB:
            seen.update(raw=raw, cached=cached)

    with sie.observe(watch):
        reply = sie.chat(JOB, text, max_completion_tokens=MAX_COMPLETION_TOKENS, temperature=0.0)
    return {"reply": reply, "cached": seen.get("cached"), "cost_usd": _cost(seen)}


def _cost(seen: Mapping[str, Any]) -> float | None:
    """Same pricing evidence.sie writes to the ledger (credits when billed, else list price)."""
    if seen.get("cached"):
        return 0.0
    try:
        from evidence import sie  # noqa: PLC0415

        raw = seen["raw"]
        credits = sie._billed_credits(raw)  # noqa: SLF001
        if credits is not None:
            return round(credits * sie.USD_PER_CREDIT, 8)
        tokens = sie._usage_tokens(raw)  # noqa: SLF001
        return None if tokens is None else round(tokens * sie.price_for(JOB) / 1e6, 8)
    except Exception:  # noqa: BLE001 - bookkeeping only
        return None


def _error_reason(exc: BaseException) -> str:
    name = type(exc).__name__
    text = str(exc)
    if name == "SieBudgetExceeded":
        return "over_budget"
    if name == "SieDisabled":
        return "sie_off"
    if "SIE_API_KEY is not set" in text:
        return "no_key"
    if name in ("SieUnavailable", "SieInputTooLong", "SieError"):
        return "sie_unavailable"
    return f"error:{name}"[:60]


@dataclass
class Pending:
    """A running advisory call; `wait()` returns its Advisory and never raises."""

    _thread: threading.Thread | None
    _deadline: float
    _box: dict[str, Any] = field(default_factory=dict)
    _done: Advisory | None = None

    def wait(self) -> Advisory:
        if self._done is not None:
            return self._done
        assert self._thread is not None
        self._thread.join(max(0.0, self._deadline - time.monotonic()))
        if self._thread.is_alive():
            # The call may still finish (and pay, and be cached) in the background.
            self._done = unavailable("timeout", text_chars=self._box.get("chars", 0))
        else:
            self._done = self._box.get("result") or unavailable("error:no_result")
        return self._done


def start(
    *,
    action: str,
    target: str,
    change: str,
    reason: str,
    sie_on: bool,
    classify: ClassifyFn | None = None,
    source: str = "agent",
    environ: Mapping[str, str] | None = None,
) -> Pending:
    """Start the advisory call in a daemon thread (the gate runs meanwhile)."""
    try:
        if not enabled(sie_on, environ):
            return Pending(None, 0.0, _done=unavailable("off" if sie_on else "sie_off"))
        fn = classify or sie_classify
        text, truncated = render(
            action=str(action), target=str(target), change=change, reason=reason, source=source
        )
        box: dict[str, Any] = {"chars": len(text)}

        def run() -> None:
            t0 = time.monotonic()
            try:
                out = dict(fn(text))
                ms = (time.monotonic() - t0) * 1000
                parsed = parse(str(out.get("reply") or ""))
                common = dict(latency_ms=ms, cached=out.get("cached"),
                              cost_usd=out.get("cost_usd"), text_chars=len(text),
                              truncated=truncated)  # fmt: skip
                box["result"] = (
                    Advisory(parsed[0], parsed[1], None, **common)
                    if parsed
                    else unavailable("unparsed_reply", **common)
                )
            except BaseException as exc:  # noqa: BLE001 - fail soft, always
                ms = (time.monotonic() - t0) * 1000
                box["result"] = unavailable(_error_reason(exc), latency_ms=ms, text_chars=len(text))

        thread = threading.Thread(target=run, name="guard-advisory", daemon=True)
        thread.start()
        return Pending(thread, time.monotonic() + timeout_s(environ), box)
    except Exception as exc:  # noqa: BLE001 - never raise into the gate
        return Pending(None, 0.0, _done=unavailable(_error_reason(exc)))


def review(**kw: Any) -> Advisory:
    """`start(**kw).wait()`: the blocking form (baseline wrapper, scripts)."""
    try:
        return start(**kw).wait()
    except Exception as exc:  # noqa: BLE001
        return unavailable(_error_reason(exc))
