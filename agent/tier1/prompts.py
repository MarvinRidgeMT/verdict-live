"""Load the Tier 1 system prompts (agent/tier1/prompts/*.md) and build the per-call prompts."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"


@cache
def system_prompt(name: str) -> str:
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def section(title: str, body: str) -> str:
    return f"## {title}\n{body.strip()}\n"


def incident_summary(incident: dict[str, Any], alerting: frozenset[str]) -> str:
    window = incident.get("window") or {}
    names = sorted(
        {
            f"{a.get('name')} [{a.get('severity')}]"
            for a in incident.get("alerts", [])
            if a.get("status") == "firing"
        }
    )
    return (
        f"Window: {window.get('start')} to {window.get('end')}\n"
        f"Alerting services: {', '.join(sorted(alerting)) or '(none labelled)'}\n"
        f"Firing alerts: {', '.join(names) or '(see evidence)'}"
    )


def join(*parts: str) -> str:
    return "\n".join(p for p in parts if p)


def as_json(value: Any) -> str:
    return json.dumps(value, indent=1, sort_keys=True)
