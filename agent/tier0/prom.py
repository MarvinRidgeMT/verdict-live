"""Minimal Prometheus instant-query client for Tier 0 diagnose steps (read-only, logged).

API: GET /api/v1/query?query=... -> {"status":"success","data":{"resultType":"vector",
"result":[{"metric":{...},"value":[ts,"<float>"]}]}}
https://prometheus.io/docs/prometheus/latest/querying/api/#instant-queries
"""

from __future__ import annotations

import math
import os
import time
from typing import Any

import requests

from agent.runlog import RunLogger
from verdict_common.cluster import host_port, slot_url

# kind NodePort 30090 on the host: 9090 plus the cluster slot's port offset.
DEFAULT_URL = f"http://127.0.0.1:{host_port('prometheus')}"


class PromError(RuntimeError):
    pass


class PromClient:
    def __init__(
        self,
        run_log: RunLogger,
        base_url: str | None = None,
        *,
        timeout_s: float = 8.0,
        http: Any = requests,
    ) -> None:
        # agent/config.yaml names the default slot's port; slot_url() moves it to this slot.
        configured = slot_url(base_url) if base_url else None
        url = configured or os.environ.get("VERDICT_PROM_URL") or DEFAULT_URL
        self.base_url = url.rstrip("/")
        self.run_log, self.timeout_s, self.http = run_log, timeout_s, http

    def instant(self, promql: str) -> tuple[list[float], str]:
        """Finite sample values of an instant query, and the run-log evidence id."""
        t0 = time.monotonic()
        try:
            resp = self.http.get(
                f"{self.base_url}/api/v1/query", params={"query": promql}, timeout=self.timeout_s
            )
            resp.raise_for_status()
            body = resp.json()
            if not isinstance(body, dict) or body.get("status") != "success":
                raise PromError("prometheus did not return success")
            values = [float(r["value"][1]) for r in body["data"]["result"]]
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            PromError,
        ) as exc:
            self.run_log.log(
                component="tier0.diagnose",
                tier="0",
                ok=False,
                tool="prom_instant",
                args={"query": promql},
                latency_ms=_ms(t0),
                result_summary=f"prometheus error: {type(exc).__name__}",
            )
            raise PromError(str(exc)) from exc
        finite = [v for v in values if math.isfinite(v)]
        ev = self.run_log.log(
            component="tier0.diagnose",
            tier="0",
            ok=True,
            tool="prom_instant",
            args={"query": promql},
            latency_ms=_ms(t0),
            result_summary=f"{len(finite)} series, max {max(finite, default=None)}",
            extra={"query": promql, "values": finite[:20]},
        )
        return finite, ev


def _ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000, 1)
