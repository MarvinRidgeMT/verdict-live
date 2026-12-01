"""A tiny, closed grammar for playbook `match` and `require` lines.

    <fact> <op> <literal>
    op:      == != >= <= > < in not_in
    literal: "string" | integer | float | true | false | [literal, ...]

No eval, no boolean operators, no function calls. An unknown fact raises instead of
quietly evaluating to False, so a typo in a playbook can't silently disable a check
(or silently pass one).
"""

from __future__ import annotations

import json
import re
from typing import Any

_LINE = re.compile(
    r"^\s*(?P<fact>[a-z][a-z0-9_]*(?:\.[a-zA-Z0-9_]+)*)\s*"
    r"(?P<op>==|!=|>=|<=|>|<|\bnot_in\b|\bin\b)\s*(?P<lit>.+?)\s*$"
)
_ORDERING = {">=", "<=", ">", "<"}


class ConditionError(ValueError):
    """A condition line is malformed or names a fact that doesn't exist."""


def _literal(text: str) -> Any:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConditionError(f"bad literal {text!r}") from exc
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(v, (str, int, float, bool)) for v in items):
        raise ConditionError(f"literal must be a string, number, boolean or list: {text!r}")
    return value


def parse(expr: str) -> tuple[str, str, Any]:
    m = _LINE.match(expr or "")
    if not m:
        raise ConditionError(f"not a condition: {expr!r}")
    return m["fact"], m["op"], _literal(m["lit"])


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def evaluate(expr: str, facts: dict[str, Any]) -> bool:
    fact, op, lit = parse(expr)
    if fact not in facts:
        raise ConditionError(f"unknown fact {fact!r}")
    value = facts[fact]
    if op == "==":
        return value == lit
    if op == "!=":
        return value != lit
    if op in ("in", "not_in"):
        if not isinstance(lit, list):
            raise ConditionError(f"{op!r} needs a list: {expr!r}")
        return (value in lit) is (op == "in")
    if not (_is_number(value) and _is_number(lit)):
        raise ConditionError(f"ordering needs numeric operands: {expr!r}")
    return {">=": value >= lit, "<=": value <= lit, ">": value > lit, "<": value < lit}[op]
