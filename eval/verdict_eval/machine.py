"""What a machine ran the eval with (M1): the machine manifest and the pre-registration lock.

Every result set records a manifest at the start and at the end of `run`. `check-machines`
compares them across machines. The lock file (`prereg.lock.json`, committed with the
pre-registration) holds the SHA-256 of the files that fix the design, and a held-out run
refuses to start when any of them changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from verdict_common.cluster import cluster_name, kube_context
from verdict_eval.claude_route import route_settings
from verdict_eval.config import (
    DEFAULT_CONFIG,
    PACKAGE_DIR,
    REPO_ROOT,
    heldout_set,
    tier1_settings,
)

# $HELDOUT_SET (default v1) picks the pre-registration, its lock and the held-out hash file.
HELDOUT_SET = heldout_set()
LOCK_FILE = REPO_ROOT / HELDOUT_SET.lock
PREREG_FILE = REPO_ROOT / HELDOUT_SET.prereg
PROMPT_FILE = PACKAGE_DIR / "baseline" / "PROMPT.md"
HELDOUT_HASHES = REPO_ROOT / HELDOUT_SET.hash_file
KIND_NODE = f"{cluster_name()}-control-plane"  # this checkout's cluster slot
KUBE_CONTEXT = kube_context()
FIXTURE = "fixture"
TOOL_COMMANDS = {
    "kind": ["kind", "version"],
    "kubectl": ["kubectl", "version", "--client", "-o", "json"],
    "docker": ["docker", "version", "--format", "{{.Server.Version}}"],
    "claude": ["claude", "--version"],
    "uv": ["uv", "--version"],
}
# Fields that must be identical on every machine (and at start and end of a run).
MUST_MATCH = (
    "mode",
    "split",
    "git_sha",
    "git_dirty",
    "config_sha256",
    "agent_config_sha256",
    "prereg_sha256",
    "shard_sha256",
    "prompt_sha256",
    "heldout_hashes_sha256",
    "heldout_set",
    "model",
    "route",
    "heldout_check",
    "python",
    "tools",
    "node_image",
    "image_digests",
)
WARN_ONLY = ("host",)

Probe = Callable[[list[str]], str | None]


def sha256_file(path: Path | None) -> str | None:
    if path is None or not Path(path).exists():
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_probe(cmd: list[str]) -> str | None:
    """Output of a read-only command, or None if it isn't available."""
    if shutil.which(cmd[0]) is None:
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _ram_gb(probe: Probe) -> float | None:
    if sys.platform == "darwin":
        out = probe(["sysctl", "-n", "hw.memsize"])
        return round(int(out) / 2**30, 1) if out and out.isdigit() else None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) / 2**20, 1)
    except OSError:
        pass
    return None


# kind preloads these per CPU architecture (arm64 names and local IDs on a Mac), so they differ
# between an arm64 and an amd64 machine by design; the system under test lives elsewhere.
KIND_PRELOADED_NAMESPACES = frozenset({"kube-system", "local-path-storage"})


def image_digests(probe: Probe) -> dict[str, list[str]] | None:
    """Image -> sorted image IDs (digests) of every running container outside kind's own
    namespaces. Keyed by image, not pod, since pod names differ between machines."""
    # One line per pod: "<namespace>|<image>\t<imageID>|<image>\t<imageID>|..."
    template = (
        '{range .items[*]}{.metadata.namespace}{"|"}{range .status.containerStatuses[*]}'
        '{.image}{"\\t"}{.imageID}{"|"}{end}{"\\n"}{end}'
    )
    out = probe(
        ["kubectl", "--context", KUBE_CONTEXT, "get", "pods", "-A", "-o", f"jsonpath={template}"]
    )
    if out is None:
        return None
    digests: dict[str, set[str]] = {}
    for line in out.splitlines():
        namespace, *containers = line.split("|")
        if namespace in KIND_PRELOADED_NAMESPACES:
            continue
        for entry in containers:
            image, _, image_id = entry.partition("\t")
            if image and image_id:  # a container still pulling has no image ID yet
                digests.setdefault(image, set()).add(image_id)
    return {k: sorted(v) for k, v in sorted(digests.items())}


def heldout_check(split: str, root: Path) -> str:
    """`faults verify-heldout` on this machine (held-out split only). Never raises: the end
    manifest is written while a run may be unwinding from another error."""
    if split != "heldout":
        return "n/a (train split)"
    try:
        out = subprocess.run(
            [sys.executable, "-m", "faults", "verify-heldout"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"failed ({type(exc).__name__})"
    return "ok" if out.returncode == 0 else f"failed (exit {out.returncode})"


def collect_manifest(
    cfg: dict[str, Any],
    *,
    split: str,
    config_path: Path = DEFAULT_CONFIG,
    shard_path: Path | None = None,
    live: bool = True,
    root: Path = REPO_ROOT,
    probe: Probe = run_probe,
) -> dict[str, Any]:
    """Everything that must match between machines, plus the host (warn only). Fixture runs
    record `fixture` for the cluster and tool fields: there is no cluster to describe."""
    git = probe(["git", "-C", str(root), "rev-parse", "HEAD"])
    dirty = probe(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"])
    manifest: dict[str, Any] = {
        "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "live" if live else FIXTURE,
        "split": split,
        "heldout_set": HELDOUT_SET.name,
        "git_sha": git,
        "git_dirty": bool(dirty),
        "config_sha256": sha256_file(config_path),
        "agent_config_sha256": sha256_file(root / "agent" / "config.yaml"),
        "prereg_sha256": sha256_file(PREREG_FILE),
        "shard_sha256": sha256_file(shard_path),
        "prompt_sha256": sha256_file(PROMPT_FILE),
        "heldout_hashes_sha256": sha256_file(root / HELDOUT_SET.hash_file),
        "model": tier1_settings(cfg)["model"],
        "route": route_settings(cfg)["route"],
        "python": platform.python_version(),
        "host": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "cpu": os.cpu_count(),
            "ram_gb": _ram_gb(probe),
        },
    }
    if not live:
        manifest.update(
            heldout_check=FIXTURE, tools=FIXTURE, node_image=FIXTURE, image_digests=FIXTURE
        )
        return manifest
    manifest.update(
        heldout_check=heldout_check(split, root),
        tools={name: probe(cmd) for name, cmd in TOOL_COMMANDS.items()},
        node_image=probe(["docker", "inspect", "-f", "{{.Config.Image}}", KIND_NODE]),
        image_digests=image_digests(probe),
    )
    return manifest


def write_manifest(results_dir: Path, which: str, manifest: dict[str, Any]) -> Path:
    """machine/<which>.json. A second "start" (a --resume) is kept as resume-<time>.json, so
    the first start is never overwritten and every segment is compared."""
    folder = Path(results_dir) / "machine"
    out = folder / f"{which}.json"
    if which == "start" and out.exists():
        stamp = str(manifest.get("recorded_at") or "").replace(":", "")
        out = folder / f"resume-{stamp or 'unknown'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return out


# ---------------------------------------------------------------------- pre-registration lock


def lock_hashes(config_path: Path, shard_path: Path | None, root: Path = REPO_ROOT) -> dict:
    """The files that fix the design: config, agent config, pre-registration, shard plan,
    the baseline's prompt and the held-out hash list."""
    return {
        "config_sha256": sha256_file(config_path),
        "agent_config_sha256": sha256_file(root / "agent" / "config.yaml"),
        "prereg_sha256": sha256_file(PREREG_FILE),
        "shard_sha256": sha256_file(shard_path),
        "prompt_sha256": sha256_file(PROMPT_FILE),
        "heldout_hashes_sha256": sha256_file(root / HELDOUT_SET.hash_file),
    }


def write_lock(config_path: Path, shard_path: Path | None, lock: Path = LOCK_FILE) -> dict:
    data = {
        **lock_hashes(config_path, shard_path),
        "shard_plan": None if shard_path is None else str(shard_path),
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    lock.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return data


def check_lock(
    config_path: Path, shard_path: Path | None, lock: Path = LOCK_FILE, root: Path = REPO_ROOT
) -> list[str]:
    """Why the files that fix the design differ from the pre-registered hashes (empty = ok)."""
    if not lock.exists():
        return [
            f"{lock.name} is missing: run `python -m verdict_eval prereg-lock` at the "
            "pre-registration commit"
        ]
    want = json.loads(lock.read_text())
    have = lock_hashes(config_path, shard_path, root)
    return [
        f"{key} is {have[key]}, pre-registered {want.get(key)}"
        for key in have
        if want.get(key) != have[key]
    ]


__all__ = [
    "LOCK_FILE",
    "MUST_MATCH",
    "WARN_ONLY",
    "check_lock",
    "collect_manifest",
    "image_digests",
    "sha256_file",
    "write_lock",
    "write_manifest",
]
