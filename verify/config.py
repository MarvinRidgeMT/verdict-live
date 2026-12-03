"""Paths, endpoints and defaults for verify. One place so the CLI, the API and tests agree.

Endpoints default to the kind port mappings from P1 (frontend 8080, Prometheus 9090,
Alertmanager 9093) and can be overridden with environment variables.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from verdict_common.cluster import DEFAULT_CLUSTER, cluster_name, host_port, kube_context

REPO_ROOT = Path(__file__).resolve().parents[1]

# The admin context verify reads the cluster with. Never configurable: verify must not
# touch any other context, and must not read through the agent's account. It is this
# checkout's cluster slot: kind-verdict unless VERDICT_CLUSTER / .env.cluster names another.
ADMIN_CONTEXT = kube_context()
APP_NAMESPACE = "boutique"
SHADOW_NAMESPACE = "verdict-shadow"

DEFAULT_WINDOW_S = 120
DEFAULT_TIMEOUT_S = 600
DEFAULT_POLL_S = 10

# Kinds a fix may touch (apply-and-check refuses anything else).
ALLOWED_FIX_KINDS = frozenset({"Deployment", "ConfigMap", "Service", "NetworkPolicy"})

# Commit trailer that ties a commit to an incident. Undo refuses commits without it.
INCIDENT_TRAILER = "Verdict-Incident"
# Annotation make sync stamps on every object (P1); ignored when comparing state.
COMMIT_ANNOTATION = "verdict/commit"
FIELD_MANAGER = "verdict-sync"

# Incident ids are inc-<12 hex> (contracts/incident.schema.json, runlog.schema.json).
INCIDENT_ID_PATTERN = re.compile(r"^inc-[0-9a-f]{12}$")

IDENTITIES = {
    "reader": "reader.kubeconfig",
    "patcher": "patcher.kubeconfig",
    "baseline": "baseline.kubeconfig",
    "shadow": "shadow.kubeconfig",
}
SERVICE_ACCOUNT_USERS = {
    "reader": "system:serviceaccount:boutique:verdict-reader",
    "patcher": "system:serviceaccount:boutique:verdict-patcher",
    "baseline": "system:serviceaccount:boutique:baseline-patcher",
    "shadow": "system:serviceaccount:verdict-shadow:verdict-shadow",
}
AGENT_USERS = frozenset({SERVICE_ACCOUNT_USERS["patcher"], SERVICE_ACCOUNT_USERS["baseline"]})


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else default


def prometheus_url() -> str:
    default = f"http://localhost:{host_port('prometheus')}"
    return os.environ.get("VERDICT_PROM_URL", default).rstrip("/")


def alertmanager_url() -> str:
    default = f"http://localhost:{host_port('alertmanager')}"
    return os.environ.get("VERDICT_ALERTMANAGER_URL", default).rstrip("/")


def frontend_url() -> str:
    default = f"http://localhost:{host_port('frontend')}"
    return os.environ.get("VERDICT_FRONTEND_URL", default).rstrip("/")


def runs_dir() -> Path:
    return _env_path("VERDICT_RUNS_DIR", REPO_ROOT / "runs")


def run_dir(incident_id: str) -> Path:
    return runs_dir() / incident_id


def secrets_dir() -> Path:
    return _env_path("VERDICT_SECRETS_DIR", REPO_ROOT / ".secrets")


def kubeconfig_for(identity: str) -> Path:
    if identity not in IDENTITIES:
        raise ValueError(f"unknown identity {identity!r}; expected one of {sorted(IDENTITIES)}")
    return secrets_dir() / IDENTITIES[identity]


def audit_dir() -> Path:
    """Where the kind API server writes its audit log on the host (P1's extraMount).

    The default slot keeps REPO_ROOT/platform/audit. An extra cluster slot's log is in the
    main checkout's platform/audit/<cluster>/ (scripts/lib.sh AUDIT_DIR), never shared."""
    name = cluster_name()
    if name == DEFAULT_CLUSTER:
        return _env_path("VERDICT_AUDIT_DIR", REPO_ROOT / "platform" / "audit")
    return _env_path("VERDICT_AUDIT_DIR", _main_checkout() / "platform" / "audit" / name)


def _main_checkout() -> Path:
    """The main checkout of this repo (the parent of the shared .git dir)."""
    import subprocess

    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(REPO_ROOT),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return REPO_ROOT
    return Path(out).parent if out else REPO_ROOT


def manifests_repo() -> Path:
    """Git checkout whose platform/manifests is the source of truth for this run.

    P2 runs every incident on a throwaway branch `run/<run_id>` in `.worktrees/run`;
    fixes are committed there, never on a working branch.
    """
    explicit = os.environ.get("VERDICT_MANIFESTS_REPO")
    if explicit:
        return Path(explicit).expanduser().resolve()
    run_worktree = REPO_ROOT / ".worktrees" / "run"
    return run_worktree if (run_worktree / ".git").exists() else REPO_ROOT


def check_incident_id(incident_id: str) -> None:
    """Refuse anything but an opaque incident id, before any read, commit or apply."""
    if not isinstance(incident_id, str) or not INCIDENT_ID_PATTERN.fullmatch(incident_id):
        raise ValueError(
            f"incident id {incident_id!r} is not an opaque incident id like inc-0123456789ab"
        )
