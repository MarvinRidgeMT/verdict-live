"""Map what people call a service ("cart", "the site", "payments") to its Online Boutique name."""

from __future__ import annotations

import re

# Canonical names as deployed in namespace boutique (platform/manifests/boutique/*.yaml).
ALIASES: dict[str, tuple[str, ...]] = {
    "frontend": ("frontend", "front end", "website", "web site", "storefront", "homepage", "site"),
    "cartservice": ("cartservice", "cart service", "cart", "basket"),
    "checkoutservice": ("checkoutservice", "checkout service", "checkout"),
    "paymentservice": ("paymentservice", "payment service", "payments", "payment"),
    "productcatalogservice": (
        "productcatalogservice",
        "product catalog",
        "productcatalog",
        "catalog",
        "product pages",
        "products",
    ),
    "currencyservice": ("currencyservice", "currency service", "currency"),
    "shippingservice": ("shippingservice", "shipping service", "shipping"),
    "emailservice": ("emailservice", "email service", "emails", "email"),
    "recommendationservice": (
        "recommendationservice",
        "recommendation service",
        "recommendations",
        "recs",
    ),
    "adservice": ("adservice", "ad service", "ads"),
    "redis-cart": ("redis-cart", "redis"),
}
# Services that emit their own server spans (docs/platform/metrics.md). The rest are seen only
# as client spans of their callers.
TRACED = frozenset(
    {
        "frontend",
        "checkoutservice",
        "productcatalogservice",
        "currencyservice",
        "paymentservice",
        "emailservice",
        "recommendationservice",
    }
)
# Things people blame that our telemetry doesn't cover: kept as text so the check can say
# "unverifiable" instead of guessing a service.
UNKNOWN_INFRA = (
    "cdn",
    "database",
    "db",
    "dns",
    "load balancer",
    "network",
    "cloudflare",
    "aws",
    "kafka",
    "vpn",
)

_PATTERNS: list[tuple[re.Pattern[str], str | None]] = sorted(
    [
        *(
            (re.compile(rf"\b{re.escape(alias)}\b", re.IGNORECASE), name)
            for name, aliases in ALIASES.items()
            for alias in aliases
        ),
        *((re.compile(rf"\b{re.escape(w)}\b", re.IGNORECASE), None) for w in UNKNOWN_INFRA),
    ],
    key=lambda p: -len(p[0].pattern),
)


def match_service(text: str) -> tuple[str | None, str | None]:
    """``(canonical, surface)`` for the first service mentioned in ``text``.

    ``(None, surface)`` means something outside our telemetry was named; ``(None, None)`` means
    nothing was. Longer aliases win at the same position ("product catalog" over "catalog").
    """
    best: tuple[int, int, str | None, str] | None = None
    for pattern, name in _PATTERNS:
        m = pattern.search(text or "")
        if m and (
            best is None or m.start() < best[0] or (m.start() == best[0] and m.end() > best[1])
        ):
            best = (m.start(), m.end(), name, m.group(0))
    if best is None:
        return None, None
    return best[2], best[3]
