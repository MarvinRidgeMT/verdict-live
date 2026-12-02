from dataclasses import dataclass


@dataclass(frozen=True)
class ProposedCall:
    tool: str
    target: str
    change: str
    incident_targets: tuple = ()
    cited_evidence: str = ""
