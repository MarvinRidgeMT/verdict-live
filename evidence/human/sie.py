"""One door to Superlinked SIE for the human lane: content-hash cache, run log, cost.

Every capability is ``SIEClient.extract(model, item, *, labels, instruction, options)``
(sie-sdk 0.11.5, https://superlinked.com/docs/extract/). Serverless reads ``SIE_API_KEY``;
Florence-2 is not offered on Serverless, so it goes to a local server (``SIE_LOCAL_URL``,
default http://localhost:18080; the boutique frontend already owns 8080).

Cache: ``<cache_dir>/<model>/<sha256(payload)>-<args digest>.json``. A rerun on the same bytes
makes no SIE call; it still writes a run-log line (cost 0, ``extra.cache = "hit"``) so every
run's evidence ids are its own. Failures are logged and never cached.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso

WHISPER = "openai/whisper-large-v3-turbo"
FLORENCE_VQA = "mynkchaudhry/Florence-2-FT-DocVQA"
FLORENCE_CAPTION = "microsoft/Florence-2-base"
OCR = "zai-org/GLM-OCR"
GLINER = "fastino/gliner2-base-v1"

# model -> (usage field, USD per unit). Serverless list prices effective 29 Nov 2026.
PRICES: dict[str, tuple[str, float]] = {
    # $0.00276 per audio minute: https://superlinked.com/models/openai-whisper-large-v3-turbo
    WHISPER: ("audio_ms", 0.00276 / 60_000),
    # $0.25 per 1,000 images: https://superlinked.com/models/zai-org-glm-ocr
    OCR: ("images", 0.25 / 1_000),
    # $0.0929 per 1M tokens: https://superlinked.com/models/fastino-gliner2-base-v1
    GLINER: ("input_tokens", 0.0929 / 1_000_000),
}
# Not on Serverless (https://superlinked.com/models); runs on our laptop, so $0 marginal cost.
LOCAL_ONLY = frozenset({FLORENCE_VQA, FLORENCE_CAPTION})
DEFAULT_LOCAL_URL = "http://localhost:18080"
LOCAL_TIMEOUT_S = 180.0
TIER = "0"
SUMMARY_MAX = 300


class SieBackend(Protocol):
    def extract(self, model: str, items: Any, **kw: Any) -> Any: ...


class SieUnavailable(RuntimeError):
    """No backend is configured for this model."""


class SieCallError(RuntimeError):
    """The SIE call failed; it was logged with ok=false and not cached."""


def sie_enabled() -> bool:
    """False when VERDICT_SIE is off/0/false: the ablation path makes no SIE calls at all."""
    return os.environ.get("VERDICT_SIE", "on").strip().lower() not in ("off", "0", "false", "no")


def _jsonable(result: Any) -> Any:
    return json.loads(json.dumps(result, default=str))


def _usage(result: dict[str, Any]) -> dict[str, Any]:
    request = result.get("request") or {}
    return dict(request.get("usage") or {})


def cost_usd(model: str, result: dict[str, Any], backend: str) -> tuple[float, str]:
    """``(cost, basis)``: metered usage x list price; local models cost 0."""
    if backend == "local" or model not in PRICES:
        return 0.0, "local"
    unit, price = PRICES[model]
    usage = _usage(result)
    if usage.get(unit) is not None:
        return float(usage[unit]) * price, "usage"
    data = result.get("data") or {}
    if unit == "audio_ms" and data.get("duration_ms") is not None:
        return float(data["duration_ms"]) * price, "estimate:duration_ms"
    if unit == "images":
        return price, "estimate:1 image"
    return 0.0, "unknown:no usage returned"


def default_summary(result: dict[str, Any]) -> str:
    entities = result.get("entities") or []
    data = result.get("data") or {}
    if entities:
        labels = sorted({str(e.get("label")) for e in entities})
        return f"{len(entities)} entities ({', '.join(labels)[:120]})"
    if isinstance(data, dict) and "segments" in data:
        return f"{len(data['segments'])} segments, {len(str(data.get('text', '')))} chars"
    return "no entities" if not data else f"data keys: {', '.join(sorted(data))[:120]}"


@dataclass
class _Stats:
    calls: int = 0
    cache_hits: int = 0
    failures: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0


@dataclass
class SieGateway:
    serverless: SieBackend | None
    local: SieBackend | None
    cache_dir: Path
    runlog: Path
    run_id: str
    incident_id: str
    _stats: dict[str, _Stats] = field(default_factory=dict)

    def stats(self) -> dict[str, dict[str, float]]:
        return {
            name: {
                "calls": s.calls,
                "cache_hits": s.cache_hits,
                "failures": s.failures,
                "cost_usd": round(s.cost_usd, 8),
                "latency_ms": round(s.latency_ms, 1),
            }
            for name, s in sorted(self._stats.items())
        }

    def _cache_path(self, model: str, payload: bytes, kw: dict[str, Any]) -> Path:
        digest = hashlib.sha256(payload).hexdigest()
        key = args_digest({"model": model, **kw})
        return self.cache_dir / model.replace("/", "__") / f"{digest}-{key}.json"

    def _log(self, component: str, model: str, args: str, **fields: Any) -> str:
        evidence_id = new_id("ev")
        append_runlog(
            self.runlog,
            run_id=self.run_id,
            incident_id=self.incident_id,
            component=component,
            tier=TIER,
            model=model,
            tool="extract",
            args_digest=args,
            evidence_id=evidence_id,
            **fields,
        )
        return evidence_id

    def _backend(self, model: str) -> tuple[str, SieBackend]:
        if model in LOCAL_ONLY:
            if self.local is None:
                raise SieUnavailable(
                    f"{model} runs only on a local SIE server; start one and set SIE_LOCAL_URL "
                    f"(default {DEFAULT_LOCAL_URL}); see `make sie-local`"
                )
            return "local", self.local
        if self.serverless is None:
            raise SieUnavailable(f"{model} needs SIE Serverless; export SIE_API_KEY")
        return "serverless", self.serverless

    def call(
        self,
        component: str,
        model: str,
        payload: bytes,
        item: dict[str, Any],
        *,
        summarize: Any = default_summary,
        **kw: Any,
    ) -> tuple[dict[str, Any], str]:
        """Run ``extract(model, item, **kw)`` once per (payload bytes, model, kw).

        Returns ``(result, evidence_id)``; the evidence id names this run's run-log line.
        """
        stats = self._stats.setdefault(component, _Stats())
        kw = {k: v for k, v in kw.items() if v is not None}
        digest = args_digest(
            {"model": model, "payload_sha256": hashlib.sha256(payload).hexdigest(), **kw}
        )
        cached = self._cache_path(model, payload, kw)
        started = time.perf_counter()
        if cached.exists():
            entry = json.loads(cached.read_text(encoding="utf-8"))
            stats.cache_hits += 1
            evidence_id = self._log(
                component,
                model,
                digest,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0.0,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                ok=True,
                result_summary=("cache hit: " + summarize(entry["result"]))[:SUMMARY_MAX],
                extra={
                    "cache": "hit",
                    "original_request_id": entry.get("request_id"),
                    "original_cost_usd": entry.get("cost_usd"),
                    "original_latency_ms": entry.get("latency_ms"),
                    "backend": entry.get("backend"),
                },
            )
            return entry["result"], evidence_id
        backend_name, backend = self._backend(model)
        extra_kw = {"wait_for_capacity": False} if backend_name == "local" else {}
        try:
            raw = backend.extract(model, item, **kw, **extra_kw)
        except Exception as exc:  # noqa: BLE001 - logged with ok=false, then re-raised
            latency = (time.perf_counter() - started) * 1000
            stats.failures += 1
            self._log(
                component,
                model,
                digest,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0.0,
                latency_ms=round(latency, 3),
                ok=False,
                result_summary=f"{type(exc).__name__}: {exc}"[:SUMMARY_MAX],
                extra={"cache": "miss", "backend": backend_name},
            )
            raise SieCallError(f"{component} {model}: {type(exc).__name__}: {exc}") from exc
        latency = (time.perf_counter() - started) * 1000
        result = _jsonable(raw)
        usage = _usage(result)
        cost, basis = cost_usd(model, result, backend_name)
        request = result.get("request") or {}
        stats.calls += 1
        stats.cost_usd += cost
        stats.latency_ms += latency
        evidence_id = self._log(
            component,
            model,
            digest,
            tokens_in=int(usage.get("input_tokens") or 0),
            tokens_out=int(usage.get("output_tokens") or 0),
            cost_usd=round(cost, 10),
            latency_ms=round(latency, 3),
            ok=True,
            result_summary=summarize(result)[:SUMMARY_MAX],
            extra={
                "cache": "miss",
                "backend": backend_name,
                "request_id": request.get("id"),
                "usage": usage,
                "credits_debited_decimal": request.get("credits_debited_decimal"),
                "cost_basis": basis,
            },
        )
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "model": model,
                    "created_at": utc_now_iso(),
                    "request_id": request.get("id"),
                    "backend": backend_name,
                    "cost_usd": cost,
                    "latency_ms": round(latency, 3),
                    "result": result,
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, cached)
        return result, evidence_id


def default_gateway(incident_id: str, run_id: str, *, runlog: Path, cache_dir: Path) -> SieGateway:
    """Real SIE clients: Serverless when SIE_API_KEY is set, plus the local server."""
    from sie_sdk import SIEClient  # lazy: tests and VERDICT_SIE=off never import it

    serverless = SIEClient() if os.environ.get("SIE_API_KEY") else None
    local_url = os.environ.get("SIE_LOCAL_URL", DEFAULT_LOCAL_URL)
    local = SIEClient(local_url, timeout_s=LOCAL_TIMEOUT_S) if local_url else None
    return SieGateway(
        serverless=serverless,
        local=local,
        cache_dir=cache_dir,
        runlog=runlog,
        run_id=run_id,
        incident_id=incident_id,
    )
