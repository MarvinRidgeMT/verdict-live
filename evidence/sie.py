"""The only place SIE (Superlinked Inference Engine) is called.

    from evidence import sie
    vecs = sie.encode("embed", ["OOMKilled exit 137"], output_types=["dense"])
    hits = sie.score("rerank", "connection refused", ["doc a", "doc b"])
    ents = sie.extract("extract", ["panic: runtime error"], labels=["error_message"])
    ans  = sie.decide("decide", "facts...", {"q_oom": {"type": "noul", "instructions": "..."}})

`job` is a key in evidence/models.yaml. Every call is cached on disk by
sha256(model, call, inputs, options); a cache hit costs nothing and writes no ledger line.
Uncached calls are priced (SDK usage when returned, else ceil(chars/4) tokens, marked
estimated) and appended to <cache>/ledger.jsonl; once the ledger total reaches SIE_MAX_USD
every new call raises SieBudgetExceeded. VERDICT_SIE=off raises SieDisabled. Network
failures raise SieUnavailable after the SDK's own retries. Callers catch SieError and use
their rules-only fallback. When RUN_ID / INCIDENT_ID (or VERDICT_RUN_ID) and VERDICT_RUNLOG
are set, each uncached call also writes a run-log line (component `sie.<job>`).

API reference: sie-sdk 0.11.5 SIEClient.encode / score / extract / system_one / generate.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections.abc import Callable, Mapping, Sequence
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


def _usage_tokens(result: Any) -> int | None:
    """Input tokens the server reported (request.usage or usage), summed over a batch."""
    items = result if isinstance(result, list) else [result]
    total, found = 0, False
    for item in items:
        if not isinstance(item, Mapping):
            continue
        usage = (item.get("request") or {}).get("usage") or item.get("usage") or {}
        if isinstance(usage, Mapping) and isinstance(usage.get("input_tokens"), int):
            total += usage["input_tokens"]
            found = True
    return total if found else None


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
        tokens_out=0,
        cost_usd=round(cost, 8),
        latency_ms=round(latency_ms, 3),
        tool=f"sie.{job}",
        args_digest=args_digest(payload),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=evidence_id,
    )
    return evidence_id


def _call(job: str, call: str, payload: dict[str, Any], invoke: Callable[[Any, str], Any]) -> Any:
    spec = _check_enabled(job)
    model = spec["model"]
    key = cache_key(model, call, payload)
    cached = _cache_get(key)
    if cached is not None:
        return cached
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
        _runlog(job, model, 0, 0.0, latency, False, f"{type(exc).__name__}: {exc}", payload)
        raise SieUnavailable(f"{job} ({model}): {type(exc).__name__}: {exc}"[:300]) from exc
    latency = (time.perf_counter() - t0) * 1000
    result = _jsonable(raw)
    reported = _usage_tokens(result)
    units = reported if reported is not None else math.ceil(_text_chars(payload) / 4)
    cost = units * price_for(job) / 1_000_000
    _append_ledger(
        {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "job": job,
            "model": model,
            "units": units,
            "estimated": reported is None,
            "cost_usd_est": round(cost, 8),
            "latency_ms": round(latency, 1),
            "cached": False,
        }
    )
    _runlog(job, model, units, cost, latency, True, f"{call} ok", payload)
    _cache_put(key, result)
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


def extract(
    job: str,
    texts: Sequence[str],
    *,
    labels: Sequence[str] | None = None,
    instruction: str | None = None,
    output_schema: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One ExtractResult per text: {"entities"|"relations"|"classifications": [...]}."""
    payload = {
        "texts": list(texts),
        "labels": list(labels or []),
        "instruction": instruction,
        "schema": output_schema,
    }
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


def available() -> bool:
    """True when SIE is switched on and a key (or SIE Local URL) is configured."""
    config.load_dotenv()
    return config.settings().sie_on and bool(
        os.environ.get("SIE_API_KEY", "").strip()
        or os.environ.get("SIE_BASE_URL")
        or _factory is not None
    )
