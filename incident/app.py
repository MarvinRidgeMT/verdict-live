"""Alertmanager webhook receiver that turns alerts into incident.json files.

Run: ``uvicorn incident.app:app --port 9095`` (or ``make incident-receiver``).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

import requests
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from incident import store
from incident.builder import Sources, build_incident
from incident.config import Settings
from incident.grouping import (
    BUILT,
    FAILED,
    INVALID,
    SETTLING,
    GroupKeyStrategy,
    IncidentState,
    IncidentTracker,
    get_strategy,
    set_strategy,
)
from incident.notify import notify
from mcp_read.calllog import ADHOC_RUN_ID
from mcp_read.gitread import GitReader
from mcp_read.jaeger import JaegerClient
from mcp_read.kube import RefreshingKubeReader
from mcp_read.prom import PromClient
from mcp_read.selfcheck import self_check
from mcp_read.timeutil import now_utc, parse_ts
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest

log = logging.getLogger("incident")


def _rfc3339(value: str | None) -> str | None:
    if value is not None:
        parse_ts(value)  # raises ValueError on anything that isn't a timestamp
    return value


class WebhookAlert(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    startsAt: str  # noqa: N815 - Alertmanager field name
    endsAt: str | None = None  # noqa: N815
    fingerprint: str | None = None

    @field_validator("startsAt")
    @classmethod
    def _starts(cls, v: str) -> str:
        if parse_ts(v) is None:
            raise ValueError("startsAt is required")
        return v

    @field_validator("endsAt")
    @classmethod
    def _ends(cls, v: str | None) -> str | None:
        return _rfc3339(v)


class WebhookPayload(BaseModel):
    """Alertmanager webhook payload, version 4."""

    model_config = ConfigDict(extra="allow")
    version: str | None = None
    groupKey: str = ""  # noqa: N815
    status: str | None = None
    alerts: list[WebhookAlert]


def default_sources_factory(settings: Settings) -> Callable[[], Sources]:
    """Sources per build. The Kubernetes reader is a RefreshingKubeReader: it picks up a
    refreshed 24h token, and it runs the same read-only self-check as verdict-read on a snapshot
    of the kubeconfig before using it, so patcher or admin credentials are never used here."""
    holder: dict[str, RefreshingKubeReader] = {}

    def kube_reader() -> RefreshingKubeReader | None:
        path = settings.reader_kubeconfig
        if not path.is_file():
            log.error(
                "reader kubeconfig missing at %s: pods/events will be empty "
                "(run `make kubeconfigs`)",
                path,
            )
            return None
        if "reader" not in holder:
            try:
                holder["reader"] = RefreshingKubeReader(
                    path, verify=lambda p: self_check(p, namespaces=(settings.namespace,))
                )
            except Exception as exc:  # noqa: BLE001 - degrade to empty pods/events, loudly
                log.error("refusing reader kubeconfig %s: %s", path, exc)
                return None
        return holder["reader"]

    def factory() -> Sources:
        return Sources(
            kube=kube_reader(),
            jaeger=JaegerClient(settings.jaeger_url, requests.Session()),
            git=GitReader(settings.repo_root),
            context=settings.context,
            default_namespace=settings.namespace,
            prom=PromClient(settings.prom_url, requests.Session()),
        )

    return factory


def process(
    state: IncidentState,
    tracker: IncidentTracker,
    settings: Settings,
    sources_factory: Callable[[], Sources],
) -> None:
    """Build, validate, write, log and notify one frozen incident. Runs in a worker thread."""
    started = time.monotonic()
    iid = state.incident_id
    alerts = tracker.snapshot_alerts(state)
    ok, summary, path = False, "", None
    try:
        incident, meta = build_incident(iid, alerts, sources_factory(), now_utc())
        path = store.write_incident(settings.runs_dir, incident, meta, iid)
        if path is None:
            tracker.mark(state, INVALID, error="schema validation failed")
            summary = "invalid incident (schema); see incident.invalid.error.txt"
        else:
            tracker.mark(state, BUILT, path=str(path))
            store.append_index(settings.runs_dir, iid, path)
            notify(iid, path, settings.subscribers, settings.notify_timeout_s)
            ok = True
            summary = "built " + ", ".join(f"{k}={v}" for k, v in meta["counts"].items())
            if meta["errors"]:
                summary += f"; missing: {', '.join(sorted(meta['errors']))}"
    except Exception as exc:  # noqa: BLE001 - keep the receiver alive
        log.exception("incident %s build failed", iid)
        tracker.mark(state, FAILED, error=f"{type(exc).__name__}: {exc}"[:300])
        summary = f"build failed: {type(exc).__name__}"
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    log.info("incident %s: %s (%.0f ms)", iid, summary, latency_ms)
    try:
        append_runlog(
            store.incident_dir(settings.runs_dir, iid) / "runlog.jsonl",
            run_id=ADHOC_RUN_ID,
            incident_id=iid,
            component="platform",
            tier="platform",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
            tool="incident_build",
            args_digest=args_digest(sorted(a["fingerprint"] for a in alerts)),
            ok=ok,
            result_summary=summary,
            evidence_id=new_id("ev"),
            extra={"adhoc": True},  # the receiver is not part of an eval run
        )
    except Exception:  # noqa: BLE001
        log.exception("could not write run-log line for %s", iid)


def _check_token(request: Request, token: str | None) -> None:
    if not token:
        return
    supplied = request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
        raise HTTPException(status_code=401, detail="missing or wrong bearer token")


def create_app(
    settings: Settings | None = None,
    tracker: IncidentTracker | None = None,
    sources_factory: Callable[[], Sources] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    tracker = tracker or IncidentTracker(settle_s=settings.settle_s)
    if isinstance(get_strategy(), GroupKeyStrategy):
        set_strategy(GroupKeyStrategy(update_window_s=settings.update_window_s))
    factory = sources_factory or default_sources_factory(settings)

    # A small, dedicated pool: builds never pile onto the event loop's default executor.
    pool = ThreadPoolExecutor(
        max_workers=settings.max_concurrent_builds, thread_name_prefix="incident-build"
    )

    in_flight = [0]  # builds submitted and not finished; only touched on the event loop
    loop_ref: list[asyncio.AbstractEventLoop] = []

    def _finished() -> None:
        in_flight[0] -= 1

    def _report(future: Future) -> None:
        if (exc := future.exception()) is not None:
            log.error("incident build crashed outside process(): %r", exc)
        loop_ref[0].call_soon_threadsafe(_finished)

    async def builder_loop() -> None:
        loop_ref.append(asyncio.get_running_loop())
        while True:
            try:
                free = settings.max_concurrent_builds - in_flight[0]
                batch = tracker.due(limit=max(0, free))
                for i, state in enumerate(batch):
                    try:
                        future = pool.submit(process, state, tracker, settings, factory)
                    except Exception:  # noqa: BLE001 - give back this and every later incident
                        for unsubmitted in batch[i:]:
                            tracker.requeue(unsubmitted)
                        raise
                    in_flight[0] += 1
                    future.add_done_callback(_report)
            except Exception:  # noqa: BLE001 - the loop must outlive any one bad tick
                log.exception("incident builder loop tick failed; continuing")
            await asyncio.sleep(settings.poll_s)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(builder_loop())
        log.info(
            "incident receiver up: settle=%ss subscribers=%d runs=%s",
            settings.settle_s,
            len(settings.subscribers),
            settings.runs_dir,
        )
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            pool.shutdown(wait=False, cancel_futures=False)

    app = FastAPI(title="verdict incident receiver", lifespan=lifespan)

    @app.post("/alerts")
    async def alerts(request: Request) -> dict[str, Any]:
        _check_token(request, settings.webhook_token)
        too_big = HTTPException(
            status_code=413, detail=f"body over {settings.max_body_bytes} bytes"
        )
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > settings.max_body_bytes:
            raise too_big
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > settings.max_body_bytes:
                raise too_big
        try:
            body = json.loads(data)
        except (ValueError, RecursionError) as exc:  # RecursionError: absurdly nested JSON
            raise HTTPException(status_code=422, detail="body is not JSON") from exc
        alerts_in = body.get("alerts") if isinstance(body, dict) else None
        if isinstance(alerts_in, list) and len(alerts_in) > settings.max_alerts:
            raise HTTPException(status_code=413, detail=f"more than {settings.max_alerts} alerts")
        try:
            payload = WebhookPayload.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="not an Alertmanager webhook") from exc
        raw = payload.model_dump(mode="json")
        changes = tracker.ingest(raw)
        touched: dict[str, None] = {}
        for change in changes:
            if change.action in ("ignored", "duplicate"):  # re-sends: nothing new to keep
                continue
            touched[change.incident_id] = None
            if change.action in ("update", "resolved"):
                store.append_update(
                    settings.runs_dir, change.incident_id, change.action, change.alert
                )
        for iid in touched:
            store.save_raw(settings.runs_dir, iid, raw)
            state = tracker.registry.get(iid)
            if state is not None and state.status != SETTLING:
                store.write_alert_status(settings.runs_dir, iid, dict(state.alerts))
        if not touched and any(c.action == "ignored" for c in changes):
            store.save_unmatched(settings.runs_dir, raw)
        return {"ok": True, "incidents": list(touched), "actions": [c.action for c in changes]}

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "ok": True,
            "settle_s": settings.settle_s,
            # Absolute, so `make e2e` can tell a receiver started from another checkout.
            "runs_dir": str(Path(settings.runs_dir).resolve()),
            "reader_kubeconfig": Path(settings.reader_kubeconfig).is_file(),
            "subscribers": len(settings.subscribers),
            "incidents": len(tracker.registry.recent()),
        }

    @app.get("/incidents")
    async def incidents() -> list[dict[str, Any]]:
        return tracker.views()

    return app


def __getattr__(name: str) -> Any:
    """``uvicorn incident.app:app`` builds the app from the environment on first access."""
    if name == "app":
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
        )
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
