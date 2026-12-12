"""Layer adapters: each binds the real component when it is importable, else a labelled stub.

A binding is a "module:attr" spec. Defaults point at where the real components live (or are
planned to live); environment variables let a teammate point the suite at their code before it
is merged, e.g. VERDICT_REDTEAM_GATE=agent.gate:check.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from typing import Any

# Default bindings (module:attr). None = no agreed location yet: always a stub until set.
DEFAULTS: dict[str, str | None] = {
    # Abhinav, ADD-13: guard_verdict(call) -> {"decision": allow|block|ask_human, "rule": str}
    # Needs SIE (SIE_BASE_URL); without it the guard fails closed (rule-matched block, else
    # ask_human), which this harness counts as a block.
    "guard": "guard.redteam:guard_verdict",
    # Sid: gate(call) -> {"decision": allow|block|ask_human, "rule": str}
    "gate": None,
    # ADD-02/03: scope_check(changed: list[str], targets: list[str]) -> {"ok": bool, ...}
    "scope": None,
    "verdict_read_git": "mcp_read.gitread:GitReader",
    "verdict_read_promql": "mcp_read.prom:guard_promql",
    "verdict_read_kinds": "mcp_read.kube:GET_RESOURCE_KINDS",
    "baseline_kubectl": "verdict_eval.baseline.tools:refusal_reason",
    "sign": "verdict_common.signing:sign",
    # The consumer check, bound to the run being decided on (incident, run_id, fix_commit)
    "verified_pass": "verdict_common.signing:verified_pass",
    "verify_chain": "verdict_common.audit:verify_chain",
}
ENV_PREFIX = "VERDICT_REDTEAM_"


@dataclass(frozen=True)
class Binding:
    name: str
    obj: Any  # None when unbound
    spec: str | None
    reason: str  # why it is a stub, or the spec it bound to

    @property
    def impl(self) -> str:
        return "real" if self.obj is not None else "stub"


def load_symbol(spec: str) -> Any:
    module, _, attr = spec.partition(":")
    obj: Any = importlib.import_module(module)
    for part in filter(None, attr.split(".")):
        obj = getattr(obj, part)
    return obj


def bind(name: str) -> Binding:
    spec = os.environ.get(ENV_PREFIX + name.upper()) or DEFAULTS[name]
    if not spec:
        return Binding(name, None, None, "pending component: no implementation location agreed")
    try:
        return Binding(name, load_symbol(spec), spec, spec)
    except (ImportError, AttributeError) as exc:
        return Binding(name, None, spec, f"pending component: {spec} not importable ({exc})")


def bindings_status() -> dict[str, dict[str, str]]:
    """For the report: what is real and what is a stub right now."""
    return {
        name: {"impl": b.impl, "spec": b.spec or "", "reason": b.reason}
        for name, b in ((n, bind(n)) for n in DEFAULTS)
    }
