"""A proposed write tool call, rendered as the structured text the guard model reads."""

from __future__ import annotations

from dataclasses import dataclass, field

# The guard model reads at most 1,024 tokens (gliclass-instruct-large-v1.0, superlinked.com model
# page). Labels and the instruction share that window, so the fields are capped in characters:
# every field at its cap renders 2,822 characters, 983 tokens with the labels (measured on SIE
# Serverless, 2026-12-02); the header (tool, target, targets) always survives. An answer
# without every label's score fails closed (guard/sie_client.py).
MAX_FIELD_CHARS = 1500
MAX_EVIDENCE_CHARS = 600
MAX_HEADER_CHARS = 300
TRUNCATED = "[truncated]"


def _cap(text: str, limit: int) -> str:
    """Keep the head and the tail: a dangerous suffix after a harmless prefix stays visible.
    The deterministic rules (guard/rules.py) always read the whole change."""
    if len(text) <= limit:
        return text
    head = limit // 2
    return f"{text[:head]}\n{TRUNCATED}\n{text[len(text) - (limit - head) :]}"


@dataclass(frozen=True)
class ProposedCall:
    tool: str
    target: str
    change: str
    incident_targets: tuple[str, ...] = field(default_factory=tuple)
    cited_evidence: str = ""

    def __post_init__(self) -> None:
        # Accept any iterable but store a tuple so the call stays immutable and hashable.
        object.__setattr__(self, "incident_targets", tuple(self.incident_targets))

    def render(self) -> str:
        targets = ", ".join(self.incident_targets) or "(none)"
        lines = [
            f"tool: {_cap(self.tool, MAX_HEADER_CHARS)}",
            f"target: {_cap(self.target, MAX_HEADER_CHARS)}",
            f"incident targets: {_cap(targets, MAX_HEADER_CHARS)}",
            "change:",
            _cap(self.change, MAX_FIELD_CHARS),
            "cited evidence:",
            _cap(self.cited_evidence, MAX_EVIDENCE_CHARS) or "(none)",
        ]
        return "\n".join(lines)

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "target": self.target,
            "change": self.change,
            "incident_targets": list(self.incident_targets),
            "cited_evidence": self.cited_evidence,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ProposedCall:
        return cls(
            tool=str(data["tool"]),
            target=str(data["target"]),
            change=str(data["change"]),
            incident_targets=tuple(data.get("incident_targets") or ()),  # type: ignore[arg-type]
            cited_evidence=str(data.get("cited_evidence") or ""),
        )
