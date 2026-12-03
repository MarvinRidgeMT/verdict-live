"""The only place SIE (Superlinked Inference Engine) is called.

    from evidence import sie
    vecs = sie.encode("embed", ["OOMKilled exit 137"], output_types=["dense"])
    hits = sie.score("rerank", "connection refused", ["doc a", "doc b"])
    ents = sie.extract("extract", ["panic: runtime error"], labels=["error_message"])
    ans  = sie.decide("decide", "facts...", {"q_oom": {"type": "noul", "instructions": "..."}})
    rels = sie.extract("relex", [line], labels=["service"], options={"relation_labels": [...]})
    text = sie.chat("guard_second", "kubectl patch ...")   # Qwen3Guard via chat completions

`job` is a key in evidence/models.yaml. Every call is cached on disk by sha256(model, call,
inputs, options); a cache hit costs nothing and writes no ledger line. Uncached calls are priced
from the credits SIE billed (request.usage.credits_charged x $0.00001) when the response says,
else tokens (SDK usage, or ceil(chars/4) marked estimated) x the list price in prices.yaml, and
appended to <cache>/ledger.jsonl; once the ledger total reaches SIE_MAX_USD every new call
raises SieBudgetExceeded. VERDICT_SIE=off raises SieDisabled. Network failures raise
SieUnavailable after the SDK's own retries. Callers catch SieError and use their rules-only
fallback. When RUN_ID / INCIDENT_ID (or VERDICT_RUN_ID) and VERDICT_RUNLOG are set, each
uncached call also writes a run-log line (component `sie.<job>`).

API reference: sie-sdk 0.11.5 SIEClient.encode / score / extract / system_one / generate /
chat_completions. Live results per job: docs/evidence/sie-smoke.md.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from evidence import config

# --- errors -----------------------------------------------------------------------------


class SieError(RuntimeError):
    """Base class: the caller should fall back to its rules-only path."""


class SieDisabled(SieError):
    pass


class SieUnavailable(SieError):
    pass


class SieInputTooLong(SieUnavailable):
    """The model refused the input because it does not fit its window (RequestError
    code INPUT_TOO_LONG; system_one always sends overflow_policy "error"). A shorter input may
    work, so callers can retry once before falling back."""


class SieBudgetExceeded(SieError):
    pass


# --- client factory (replaceable in tests) -------------------------------------------------

_client: Any = None
_factory: Callable[[], Any] | None = None


def set_client_factory(factory: Callable[[], Any] | None) -> None:
    """Tests inject a fake client here. None restores the real sie-sdk client."""
    global _client, _factory
    _client, _factory = None, factory


def get_client() -> Any:
    global _client
    if _client is not None:
        return _client
    if _factory is not None:
        _client = _factory()
        return _client
    config.load_dotenv()
    if not os.environ.get("SIE_API_KEY", "").strip() and not os.environ.get("SIE_BASE_URL"):
        raise SieUnavailable("SIE_API_KEY is not set (and no SIE_BASE_URL for SIE Local)")
    try:
        from sie_sdk import SIEClient  # noqa: PLC0415 - optional dependency
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise SieUnavailable(f"sie-sdk not installed: {exc}") from exc
    # base_url/api_key resolve from SIE_BASE_URL / SIE_API_KEY (sie_sdk.client._shared).
    _client = SIEClient(timeout_s=float(os.environ.get("SIE_TIMEOUT_S", "120")))
    return _client


# --- cache + ledger ---------------------------------------------------------------------------


def _jsonable(obj: Any) -> Any:
    """numpy arrays -> lists, recursively, so results can be cached as JSON."""
    if hasattr(obj, "tolist"):
        return obj.tolist()
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def cache_key(model: str, call: str, payload: Any) -> str:
    blob = json.dumps([model, call, _jsonable(payload)], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cache_path(key: str) -> Path:
    return config.settings().cache_dir / "calls" / key[:2] / f"{key}.json"


def _cache_get(key: str) -> Any | None:
    path = _cache_path(key)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))["result"]
    except (OSError, ValueError, KeyError):
        return None


def _cache_put(key: str, result: Any) -> None:
    path = _cache_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"result": result}), encoding="utf-8")
    tmp.replace(path)


def ledger_path() -> Path:
    return config.settings().cache_dir / "ledger.jsonl"


def ledger_total() -> float:
    path = ledger_path()
    if not path.is_file():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            total += float(json.loads(line).get("cost_usd_est") or 0.0)
        except (ValueError, AttributeError):
            continue
    return total


def ledger_summary() -> dict[str, dict[str, float]]:
    """{job: {calls, cost_usd_est, units}} for `make sie-cost`."""
    out: dict[str, dict[str, float]] = {}
    path = ledger_path()
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        row = out.setdefault(f"{rec.get('job')} ({rec.get('model')})", {})
        row["calls"] = row.get("calls", 0) + 1
        row["units"] = row.get("units", 0) + float(rec.get("units") or 0)
        row["cost_usd_est"] = row.get("cost_usd_est", 0.0) + float(rec.get("cost_usd_est") or 0)
    return out


def _append_ledger(rec: dict[str, Any]) -> None:
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


# --- cost ---------------------------------------------------------------------------------------


def _text_chars(payload: Any) -> int:
    if isinstance(payload, str):
        return len(payload)
    if isinstance(payload, Mapping):
        return sum(_text_chars(v) for v in payload.values())
    if isinstance(payload, list | tuple):
        return sum(_text_chars(v) for v in payload)
    return 0


def _request_usages(result: Any) -> list[Mapping[str, Any]]:
    """One usage dict per HTTP request. SIE repeats the request-scoped `request.usage` on every
    item of a batch (sie_sdk/types.py), so items sharing a request id count once."""
    items = result if isinstance(result, list) else [result]
    seen: set[str] = set()
    out: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        request = item.get("request") or {}
        usage = request.get("usage") or item.get("usage")
        if not isinstance(usage, Mapping):
            continue
        rid = request.get("id")
        if isinstance(rid, str):
            if rid in seen:
                continue
            seen.add(rid)
        out.append(usage)
    return out


def _sum_ints(usages: list[Mapping[str, Any]], *keys: str) -> int | None:
    total, found = 0, False
    for usage in usages:
        value = next((usage[k] for k in keys if k in usage), None)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
            found = True
    return total if found else None


def _usage_tokens(result: Any) -> int | None:
    """Input tokens reported: extract/encode/score say input_tokens, chat says prompt_tokens."""
    return _sum_ints(_request_usages(result), "input_tokens", "prompt_tokens")


def _output_tokens(result: Any) -> int:
    return _sum_ints(_request_usages(result), "completion_tokens", "output_tokens") or 0


# https://superlinked.com/docs/cloud/faq ("Account and credits"): "One credit is worth $0.00001".
USD_PER_CREDIT = 0.00001


def _billed_credits(result: Any) -> int | None:
    """Credits SIE Serverless billed (request.usage.credits_charged), once per request."""
    return _sum_ints(_request_usages(result), "credits_charged")


def price_for(job: str) -> float:
    spec = config.models()[job]
    table = config.prices()
    return table.get(spec.get("price", ""), table["default"])


# --- the call path ------------------------------------------------------------------------------


def _check_enabled(job: str) -> dict[str, Any]:
    st = config.settings()
    if not st.sie_on:
        raise SieDisabled("VERDICT_SIE=off")
    if job in st.jobs_off:
        raise SieDisabled(f"job {job} turned off by VERDICT_SIE_OFF")
    try:
        return config.models()[job]
    except KeyError as exc:
        raise SieError(f"unknown SIE job {job!r} (see evidence/models.yaml)") from exc


_run_ctx: dict[str, str] = {}


def set_run_context(runlog_path: str | None, run_id: str | None, incident_id: str | None) -> None:
    """The pipeline sets this so each uncached SIE call writes its own run-log line."""
    _run_ctx.clear()
    if runlog_path and run_id and incident_id:
        _run_ctx.update(path=str(runlog_path), run_id=run_id, incident_id=incident_id)


def _runlog(
    job: str,
    model: str,
    tokens: int,
    cost: float,
    latency_ms: float,
    ok: bool,
    summary: str,
    payload: Any,
    tokens_out: int = 0,
) -> str | None:
    """Write a run-log line when this process belongs to a run. Returns the evidence id."""
    path = _run_ctx.get("path") or os.environ.get("VERDICT_RUNLOG")
    run_id = _run_ctx.get("run_id") or os.environ.get("RUN_ID") or os.environ.get("VERDICT_RUN_ID")
    incident_id = _run_ctx.get("incident_id") or os.environ.get("INCIDENT_ID")
    if not (path and run_id and incident_id):
        return None
    from verdict_common.ids import new_id  # noqa: PLC0415
    from verdict_common.runlog import append_runlog, args_digest  # noqa: PLC0415

    evidence_id = new_id("ev")
    append_runlog(
        path,
        run_id=run_id,
        incident_id=incident_id,
        component=f"sie.{job}",
        tier="0",
        model=model,
        tokens_in=tokens,
        tokens_out=tokens_out,
        cost_usd=round(cost, 8),
        latency_ms=round(latency_ms, 3),
        tool=f"sie.{job}",
        args_digest=args_digest(payload),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=evidence_id,
    )
    return evidence_id


def log_fallback(stage: str, reason: str) -> str | None:
    """A rules-only step that ran where an SIE step would have: one `fallback.<stage>` run-log
    line (model null, cost 0, docs/eval/sut-contract.md), written only when this process belongs
    to a run (same context as the `sie.<job>` lines). Returns the evidence id, or None."""
    path = _run_ctx.get("path") or os.environ.get("VERDICT_RUNLOG")
    run_id = _run_ctx.get("run_id") or os.environ.get("RUN_ID") or os.environ.get("VERDICT_RUN_ID")
    incident_id = _run_ctx.get("incident_id") or os.environ.get("INCIDENT_ID")
    if not (path and run_id and incident_id):
        return None
    from verdict_common.ids import new_id  # noqa: PLC0415
    from verdict_common.runlog import append_runlog, args_digest  # noqa: PLC0415

    evidence_id = new_id("ev")
    append_runlog(
        path,
        run_id=run_id,
        incident_id=incident_id,
        component=f"fallback.{stage}",
        tier="0",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=0.0,
        tool=f"rules.{stage}",
        args_digest=args_digest({"stage": stage}),
        ok=True,
        result_summary=_redact(reason)[:300],
        evidence_id=evidence_id,
    )
    return evidence_id


_observers: list[Callable[[str, Any, bool], None]] = []
_cache_only_depth = 0
_fresh_depth = 0


@contextlib.contextmanager
def fresh() -> Iterator[None]:
    """Inside the block calls skip the cache read (and pay); results are still cached.
    The smoke report uses it so a rerun measures real latency instead of disk hits."""
    global _fresh_depth
    _fresh_depth += 1
    try:
        yield
    finally:
        _fresh_depth -= 1


def _redact(text: str) -> str:
    """Never let the API key reach an exception message, the run log or a report."""
    key = os.environ.get("SIE_API_KEY", "").strip()
    return text.replace(key, "<redacted>") if len(key) >= 8 else text


@contextlib.contextmanager
def observe(fn: Callable[[str, Any, bool], None]) -> Iterator[None]:
    """Call fn(job, raw_result, cached) for every successful SIE call inside the block."""
    _observers.append(fn)
    try:
        yield
    finally:
        _observers.remove(fn)


@contextlib.contextmanager
def cache_only() -> Iterator[None]:
    """Inside the block a cache miss raises SieUnavailable instead of calling (and paying)."""
    global _cache_only_depth
    _cache_only_depth += 1
    try:
        yield
    finally:
        _cache_only_depth -= 1


def _notify(job: str, result: Any, cached: bool) -> None:
    # Observers are bookkeeping (the smoke report); a bug in one must never fail the call.
    for fn in list(_observers):
        with contextlib.suppress(Exception):
            fn(job, result, cached)


def _call(job: str, call: str, payload: dict[str, Any], invoke: Callable[[Any, str], Any]) -> Any:
    spec = _check_enabled(job)
    model = spec["model"]
    key = cache_key(model, call, payload)
    cached = None if _fresh_depth else _cache_get(key)
    if cached is not None:
        _notify(job, cached, True)
        return cached
    if _cache_only_depth:
        raise SieUnavailable(f"{job}: not in the cache (cache_only)")
    st = config.settings()
    spent = ledger_total()
    if spent >= st.max_usd:
        raise SieBudgetExceeded(f"SIE spend estimate ${spent:.2f} >= SIE_MAX_USD ${st.max_usd}")
    client = get_client()
    t0 = time.perf_counter()
    try:
        raw = invoke(client, model)
    except SieError:
        raise
    except Exception as exc:  # sie_sdk errors, network, HTTP: all mean "use the fallback"
        latency = (time.perf_counter() - t0) * 1000
        detail = _redact(f"{type(exc).__name__}: {exc}")
        _runlog(job, model, 0, 0.0, latency, False, detail, payload)
        too_long = getattr(exc, "code", None) == "INPUT_TOO_LONG"
        error = SieInputTooLong if too_long else SieUnavailable
        raise error(f"{job} ({model}): {detail}"[:300]) from exc
    latency = (time.perf_counter() - t0) * 1000
    result = _jsonable(raw)
    reported = _usage_tokens(result)
    units = reported if reported is not None else math.ceil(_text_chars(payload) / 4)
    credits = _billed_credits(result)
    # What SIE actually billed when it says so; else tokens x list price (prices.yaml).
    if credits is not None:
        cost, source = credits * USD_PER_CREDIT, "credits"
    else:
        cost, source = units * price_for(job) / 1_000_000, "tokens"
    _append_ledger(
        {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "job": job,
            "model": model,
            "units": units,
            "estimated": reported is None,
            "credits": credits,
            "cost_usd_est": round(cost, 8),
            "cost_source": source,
            "latency_ms": round(latency, 1),
            "cached": False,
        }
    )
    _runlog(job, model, units, cost, latency, True, f"{call} ok", payload, _output_tokens(result))
    _cache_put(key, result)
    _notify(job, result, False)
    return result


def _items(texts: Sequence[str]) -> list[dict[str, str]]:
    return [{"text": t} for t in texts]


def encode(
    job: str,
    texts: Sequence[str],
    *,
    output_types: Sequence[str] | None = None,
    is_query: bool | None = None,
) -> list[dict[str, Any]]:
    """One EncodeResult per text: {"dense": [...], "sparse": {"indices", "values"}}."""
    spec = config.models().get(job, {})
    types = list(output_types or spec.get("output_types") or ["dense"])
    payload = {"texts": list(texts), "output_types": types, "is_query": is_query}
    return _call(
        job,
        "encode",
        payload,
        lambda c, m: c.encode(m, _items(texts), output_types=types, is_query=is_query),
    )


def score(job: str, query: str, texts: Sequence[str]) -> list[dict[str, Any]]:
    """Rerank: [{"index": i, "score": s}] sorted by score, index into `texts`."""
    payload = {"query": query, "texts": list(texts)}
    result = _call(
        job,
        "score",
        payload,
        lambda c, m: c.score(
            m, {"text": query}, [{"text": t, "id": str(i)} for i, t in enumerate(texts)]
        ),
    )
    out = []
    for entry in result.get("scores") or []:
        try:
            out.append({"index": int(entry["item_id"]), "score": float(entry["score"])})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda e: -e["score"])


def _extract_payload(
    texts: Sequence[str],
    labels: Sequence[str] | None,
    instruction: str | None,
    output_schema: dict[str, Any] | None,
    options: dict[str, Any] | None,
) -> dict[str, Any]:
    """The cache-key payload. `options` only when set, so keys from before it existed still hit."""
    payload: dict[str, Any] = {
        "texts": list(texts),
        "labels": list(labels or []),
        "instruction": instruction,
        "schema": output_schema,
    }
    if options:
        payload["options"] = options
    return payload


def extract(
    job: str,
    texts: Sequence[str],
    *,
    labels: Sequence[str] | None = None,
    instruction: str | None = None,
    output_schema: dict[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One ExtractResult per text: {"entities"|"relations"|"classifications": [...]}.

    `options` is the model's runtime options, e.g. relex `{"relation_labels": [...],
    "threshold": 0.3, "relation_threshold": 0.7}` (https://superlinked.com/docs/extract/relations)
    or GLiGuard `{"classification_task": "prompt_safety"}`
    (https://superlinked.com/models/fastino-gliguard-llmguardrails-300m).
    """
    opts = dict(options) if options else None
    payload = _extract_payload(texts, labels, instruction, output_schema, opts)
    return _call(
        job,
        "extract",
        payload,
        lambda c, m: c.extract(
            m,
            _items(texts),
            labels=list(labels) if labels else None,
            instruction=instruction,
            output_schema=output_schema,
            options=opts,
        ),
    )


def decide(job: str, state: str, questions: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Typed questions about one state (SIEClient.system_one). Returns {qid: answer};
    a `noul` answer carries `noul` = P(yes)."""
    payload = {"state": state, "questions": dict(questions)}
    result = _call(job, "system_one", payload, lambda c, m: c.system_one(m, state, dict(questions)))
    return dict(result.get("answers") or {})


def generate(job: str, prompt: str, *, max_new_tokens: int = 64) -> str:
    payload = {"prompt": prompt, "max_new_tokens": max_new_tokens}
    result = _call(
        job, "generate", payload, lambda c, m: c.generate(m, prompt, max_new_tokens=max_new_tokens)
    )
    if isinstance(result, Mapping):
        return str(result.get("text") or result.get("output") or "")
    return str(result)


def chat(
    job: str,
    prompt: str | Sequence[Mapping[str, str]],
    *,
    max_completion_tokens: int = 64,
    temperature: float = 0.0,
) -> str:
    """OpenAI-compatible chat completion; returns the first choice's message text.

    Qwen3Guard-Gen-4B is served this way (https://superlinked.com/models/qwen-qwen3guard-gen-4b):
    one user message holding the text to check; the reply reads "Safety: Safe|Unsafe|
    Controversial" then "Categories: ...". A string prompt becomes that single user message.
    """
    messages = (
        [{"role": "user", "content": prompt}]
        if isinstance(prompt, str)
        else [dict(m) for m in prompt]
    )
    payload = {
        "messages": messages,
        "max_completion_tokens": max_completion_tokens,
        "temperature": temperature,
    }
    result = _call(
        job,
        "chat",
        payload,
        lambda c, m: c.chat_completions(
            m, messages, max_completion_tokens=max_completion_tokens, temperature=temperature
        ),
    )
    try:
        return str(result["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError) as exc:
        raise SieUnavailable(f"{job}: unexpected chat response shape") from exc


def available() -> bool:
    """True when SIE is switched on and a key (or SIE Local URL) is configured."""
    config.load_dotenv()
    return config.settings().sie_on and bool(
        os.environ.get("SIE_API_KEY", "").strip()
        or os.environ.get("SIE_BASE_URL")
        or _factory is not None
    )
