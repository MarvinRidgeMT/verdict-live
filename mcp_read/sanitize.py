"""Defence in depth against ground-truth leakage through metadata.

The injector must never stamp fault ids on objects or alerts (P0 rule), and Prometheus rules
don't carry them either. If one ever does, these helpers stop it at the read boundary: every
label/annotation key that names a fault, variant, family, injector or ground truth is dropped,
and credential-looking env values are redacted. Used by the MCP tools, the incident builder and
the receiver's raw payload copies.
"""

from __future__ import annotations

import re
from typing import Any

# A term only counts at the start of a word (`fault`, `verdict/fault-id`, `x.family`), so
# `default-container` or `is-default-class` are kept.
SENSITIVE_KEY = re.compile(
    r"(?<![a-z])(faults?|variants?|famil(y|ies)|chaos|inject\w*|ground[._-]?truth"
    r"|held[._-]?out|scenarios?)",
    re.IGNORECASE,
)
SECRET_ENV_NAME = re.compile(
    r"(?<![a-z])(pass(word|wd)?|secret|token|api[._-]?key|credentials?|private[._-]?key|dsn|jwt"
    r"|auth|session[._-]?key|access[._-]?key|(database|db|mongo|redis|postgres|mysql)[._-]?ur[il])"
    r"(?![a-z])",
    re.IGNORECASE,
)
REDACTED = "[redacted]"
_MAP_KEYS = frozenset(
    {
        "labels",
        "annotations",
        "matchLabels",
        "commonLabels",
        "commonAnnotations",
        "groupLabels",
        "nodeSelector",
    }
)
# Alertmanager groupKey: `{}:{alertname="X", variant="y"}` (label pairs inside braces).
# The lookbehind keeps the scan linear: a name may only start where a word run starts, so a
# long run of word characters with no `="` after it is tried once, not once per character.
# Without it the receiver (which calls this on every webhook body, on its event loop) spent
# quadratic time on a 1 MB groupKey of letters (security audit 2026-12-13). A label name
# never follows a word character in a real groupKey (`{`, `,` and a space precede it).
_PAIR = re.compile(r'(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)="((?:[^"\\]|\\.)*)"')


def scrub_map(mapping: dict[str, Any]) -> dict[str, Any]:
    """A copy of a labels/annotations map without sensitive keys."""
    return {k: v for k, v in mapping.items() if not SENSITIVE_KEY.search(str(k))}


def scrub_group_key(group_key: str) -> str:
    return _PAIR.sub(
        lambda m: f'{m.group(1)}="{REDACTED}"' if SENSITIVE_KEY.search(m.group(1)) else m.group(0),
        group_key,
    )


def scrub(obj: Any) -> Any:
    """A deep copy of ``obj`` with sensitive label/annotation keys dropped everywhere, secret
    env values redacted and Alertmanager groupKeys cleaned."""
    if isinstance(obj, list):
        return [scrub(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out: dict[str, Any] = {}
    for key, value in obj.items():
        if SENSITIVE_KEY.search(str(key)):  # e.g. a webhook extra like "variant_id"
            continue
        if key in _MAP_KEYS and isinstance(value, dict):
            out[key] = {k: scrub(v) for k, v in scrub_map(value).items()}
        elif key == "groupKey" and isinstance(value, str):
            out[key] = scrub_group_key(value)
        else:
            out[key] = scrub(value)
    if (
        isinstance(out.get("name"), str)
        and "value" in out
        and SECRET_ENV_NAME.search(out["name"])
        and set(out) <= {"name", "value"}
    ):
        out["value"] = REDACTED
    return out
