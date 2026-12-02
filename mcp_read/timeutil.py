"""Timestamp helpers shared by mcp_read and incident."""

from datetime import UTC, datetime


def parse_ts(value: str | None) -> datetime | None:
    """Parse a Kubernetes / Alertmanager RFC3339 timestamp. Returns None for empty values."""
    if not value:
        return None
    text = value.strip()
    if text.startswith("0001-01-01"):  # Alertmanager's "zero" endsAt
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python <3.11-safe trimming of nanoseconds (Alertmanager sends 9 fractional digits).
    if "." in text:
        head, _, rest = text.partition(".")
        frac = ""
        tz = ""
        for i, ch in enumerate(rest):
            if not ch.isdigit():
                frac, tz = rest[:i], rest[i:]
                break
        else:
            frac = rest
        text = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso(dt: datetime | None) -> str | None:
    """UTC ISO-8601 with milliseconds and a trailing Z."""
    if dt is None:
        return None
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now_utc() -> datetime:
    return datetime.now(UTC)


def age(dt: datetime | None, now: datetime | None = None) -> str:
    """kubectl-style short age (e.g. 45s, 12m, 3h, 2d)."""
    if dt is None:
        return "?"
    secs = int(((now or now_utc()) - dt).total_seconds())
    if secs < 0:
        secs = 0
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit}"
    return f"{secs}s"
