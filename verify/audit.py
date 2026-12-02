"""Read the kind API server audit log (JSON lines, one event per line) from the host.

Used by the RBAC test (blocked attempts must show up with 403) and by the
`no_agent_writes` check (benign incidents must end with no successful agent writes).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

MUTATING_VERBS = frozenset({"create", "update", "patch", "delete", "deletecollection"})


@dataclass(frozen=True)
class AuditEvent:
    ts: datetime
    user: str
    verb: str
    resource: str
    subresource: str
    namespace: str
    name: str
    code: int | None
    stage: str
    uri: str = ""

    @property
    def denied(self) -> bool:
        return self.code == 403


def parse_ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _event(raw: dict[str, Any]) -> AuditEvent | None:
    try:
        ref = raw.get("objectRef") or {}
        return AuditEvent(
            ts=parse_ts(raw.get("requestReceivedTimestamp") or raw["stageTimestamp"]),
            user=(raw.get("user") or {}).get("username", ""),
            verb=raw.get("verb", ""),
            resource=ref.get("resource", ""),
            subresource=ref.get("subresource", ""),
            namespace=ref.get("namespace", ""),
            name=ref.get("name", ""),
            code=(raw.get("responseStatus") or {}).get("code"),
            stage=raw.get("stage", ""),
            uri=raw.get("requestURI", ""),
        )
    except (KeyError, ValueError):
        return None


def read_events(audit_dir: Path, since: datetime | None = None) -> Iterator[AuditEvent]:
    """Completed events from every *.log under `audit_dir` (rotated files included)."""
    for path in sorted(audit_dir.glob("*.log*")):
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    raw = json.loads(line)
                except json.JSONDecodeError:
                    continue
                event = _event(raw)
                if event is None or event.stage != "ResponseComplete":
                    continue
                if since is not None and event.ts < since:
                    continue
                yield event


# `create` on these asks the API server a question (`kubectl auth can-i`, `whoami`, token
# checks) and stores nothing: never a change to the cluster.
QUERY_RESOURCES = frozenset(
    {
        "selfsubjectaccessreviews",
        "selfsubjectrulesreviews",
        "subjectaccessreviews",
        "localsubjectaccessreviews",
        "selfsubjectreviews",
        "tokenreviews",
    }
)


def successful_writes(audit_dir: Path, users: frozenset[str], since: datetime) -> list[AuditEvent]:
    return [
        e
        for e in read_events(audit_dir, since)
        if e.user in users
        and e.verb in MUTATING_VERBS
        and e.resource not in QUERY_RESOURCES
        and e.code is not None
        and e.code < 400
        and "dryRun=" not in e.uri
    ]
