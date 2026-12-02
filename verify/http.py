"""HTTP clients: Prometheus queries, Alertmanager alerts, and the frontend synthetic check.

Standard library only, so verify has no extra runtime dependency on the request path.
"""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from verify.config import alertmanager_url, frontend_url, prometheus_url

HTTP_TIMEOUT_S = 10


class HttpError(RuntimeError):
    pass


def _get_json(url: str) -> Any:
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError) as exc:
        raise HttpError(f"GET {url}: {exc}") from exc


class PromReader(Protocol):
    def vector(self, query: str, label: str = "service_name") -> dict[str, float]: ...


class AlertReader(Protocol):
    def active_alerts(self) -> list[dict[str, Any]]: ...


class FrontendProbe(Protocol):
    def probe(self) -> list[tuple[str, bool, str]]: ...


class Prometheus:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or prometheus_url()

    def vector(self, query: str, label: str = "service_name") -> dict[str, float]:
        """Instant query; returns {label value: number}, dropping NaN/Inf samples."""
        url = f"{self.base_url}/api/v1/query?{urllib.parse.urlencode({'query': query})}"
        body = _get_json(url)
        if body.get("status") != "success":
            raise HttpError(f"prometheus query failed: {body.get('error', body)}")
        out: dict[str, float] = {}
        for sample in body["data"]["result"]:
            value = float(sample["value"][1])
            if math.isfinite(value):
                out[sample["metric"].get(label, "")] = value
        return out


class Alertmanager:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or alertmanager_url()

    def active_alerts(self) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode(
            {"active": "true", "silenced": "false", "inhibited": "false"}
        )
        return _get_json(f"{self.base_url}/api/v2/alerts?{params}")


@dataclass(frozen=True)
class FrontendStep:
    name: str
    ok: bool
    detail: str


class Frontend:
    """Home page, one product page, add to cart, all through the real frontend."""

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or frontend_url()

    def probe(self) -> list[tuple[str, bool, str]]:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        steps: list[tuple[str, bool, str]] = []

        ok, body, detail = _fetch(opener, f"{self.base_url}/")
        steps.append(("home", ok, detail))
        product_id = _first_product_id(body) if ok else None
        if product_id is None:
            steps.append(("product", False, "no product link on the home page"))
            steps.append(("add_to_cart", False, "skipped: no product"))
            return steps

        ok, _, detail = _fetch(opener, f"{self.base_url}/product/{product_id}")
        steps.append(("product", ok, detail))

        form = urllib.parse.urlencode({"product_id": product_id, "quantity": "1"}).encode()
        ok, body, detail = _fetch(opener, f"{self.base_url}/cart", data=form)
        if ok and product_id not in body:
            ok, detail = False, f"cart page does not list {product_id}"
        steps.append(("add_to_cart", ok, detail))
        return steps


def _fetch(opener: urllib.request.OpenerDirector, url: str, data: bytes | None = None):
    try:
        with opener.open(url, data=data, timeout=HTTP_TIMEOUT_S) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status == 200, body, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, "", f"HTTP {exc.code}"
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        return False, "", f"error: {exc}"


def _first_product_id(html: str) -> str | None:
    import re

    match = re.search(r'href="/product/([A-Z0-9]{6,20})"', html)
    return match.group(1) if match else None
