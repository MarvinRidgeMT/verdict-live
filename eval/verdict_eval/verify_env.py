"""Give Verdict's apply-and-check and resync the admin kubeconfig, as `make e2e` does.

The eval starts Verdict with KUBECONFIG = the patcher's kubeconfig (it acts as its own RBAC
account). Verdict's fix step runs P3's `verify` (apply-and-check, resync), which reads the
cluster as admin (`kubectl --context kind-verdict[-N]`) and writes as the patcher. That admin
context isn't in the patcher's file, so in the Dec 3 held-out eval every Verdict fix the gate
allowed failed in the plumbing: `apply_failed` at the pre-fix snapshot, or a resync whose
verify said `verify_setup` ("context ... does not exist"). `integration/e2e.py` (sut_env)
has always wrapped the apply command in `env KUBECONFIG=<admin>`; the eval runner didn't.

This sets both overrides agent/apply.py reads (`VERDICT_VERIFY_APPLY_CMD`,
`VERDICT_VERIFY_RESYNC_CMD`) to the standard commands prefixed with the admin kubeconfig.
Verdict's own code and decisions are unchanged.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from pathlib import Path

APPLY_CMD_ENV = "VERDICT_VERIFY_APPLY_CMD"
RESYNC_CMD_ENV = "VERDICT_VERIFY_RESYNC_CMD"


def admin_kubeconfig(environ: Mapping[str, str] | None = None) -> str:
    """The runner's own kubeconfig: the slot's admin file (or the cluster lock's pinned copy
    of it), else ~/.kube/config, as integration/e2e.py chooses it."""
    environ = os.environ if environ is None else environ
    return environ.get("KUBECONFIG") or str(Path.home() / ".kube" / "config")


def verify_templates() -> tuple[list[str], list[str]]:
    from agent.apply import RESYNC_TEMPLATE  # noqa: PLC0415
    from integration.config import load_config, resolve_mode  # noqa: PLC0415

    _, apply_t = resolve_mode(load_config(), "verify_apply", "real", env={})
    # agent/apply.py adds `--contract {contract}` to its default resync command; an override
    # must carry it itself (an empty contract means "drift check only" to verify resync).
    return list(apply_t), [*RESYNC_TEMPLATE, "--contract", "{contract}"]


def with_admin_verify(env: dict[str, str], admin: str) -> dict[str, str]:
    apply_t, resync_t = verify_templates()
    prefix = ["env", f"KUBECONFIG={admin}"]
    return {
        **env,
        APPLY_CMD_ENV: shlex.join(prefix + apply_t),
        RESYNC_CMD_ENV: shlex.join(prefix + resync_t),
    }
