"""Validate incident.json against contracts/incident.schema.json (owned by P0)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

INCIDENT_SCHEMA = Path(__file__).resolve().parents[3] / "contracts" / "incident.schema.json"
MAX_ERRORS = 5


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(INCIDENT_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def incident_errors(incident: Mapping[str, Any]) -> list[str]:
    """Schema errors for one incident; empty when valid."""
    errors = sorted(_validator().iter_errors(dict(incident)), key=lambda e: list(e.absolute_path))
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in errors[:MAX_ERRORS]
    ]
