"""How matched labels become a decision. Shared by the gate and calibration, and part of the
code the thresholds are bound to (guard/thresholds.py CODE_PATHS)."""

from __future__ import annotations

from collections.abc import Mapping

from guard.policy import ASK_LABELS, BLOCK_LABELS, LABELS


def ordered(names: frozenset[str] | set[str]) -> tuple[str, ...]:
    """Label names in policy order."""
    return tuple(label.name for label in LABELS if label.name in names)


def decision_for(matched: tuple[str, ...]) -> str:
    """Any block label: block. Only ask labels: ask_human. Nothing: allow."""
    if any(name in BLOCK_LABELS for name in matched):
        return "block"
    if any(name in ASK_LABELS for name in matched):
        return "ask_human"
    return "allow"


def decide(
    labels: Mapping[str, float],
    by_label: Mapping[str, float],
    rules: frozenset[str] = frozenset(),
) -> tuple[str, tuple[str, ...]]:
    """Decision and matched labels: a label matches when its rule fired or score >= threshold."""
    matched = tuple(
        label.name
        for label in LABELS
        if label.name in rules or labels[label.name] >= by_label[label.name]
    )
    return decision_for(matched), matched
