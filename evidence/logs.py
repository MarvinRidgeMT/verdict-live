"""Read the log text behind an incident's log_pointers.

Sources, in order (mode "auto"):
  files    <incident dir>/logs/<pod>_<container>[.previous].log   (P11 fixtures, docs/examples)
           <incident dir>/logs/<pod>__<container>[__previous].log (P6 history samples)
  kubectl  `kubectl logs` with .secrets/reader.kubeconfig (read-only account, its own context);
           without that file, on this slot's cluster (verdict_common.cluster.kube_context())
Lines are capped per container (MAX_LINES, newest kept) and the cap is reported.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evidence.config import REPO_ROOT
from verdict_common.cluster import kube_context

MAX_LINES = 2000
KUBECTL_TIMEOUT_S = 30
LOG_LIMIT_BYTES = 2_000_000


@dataclass
class LogText:
    pointer: dict[str, Any]
    lines: list[str]
    source: str  # file path or "kubectl"
    truncated: int = 0  # lines dropped by the cap


def _candidates(logs_dir: Path, ptr: dict[str, Any]) -> list[Path]:
    pod, ctr, prev = ptr["pod"], ptr["container"], bool(ptr.get("previous"))
    return [
        logs_dir / f"{pod}_{ctr}{'.previous' if prev else ''}.log",
        logs_dir / f"{pod}__{ctr}{'__previous' if prev else ''}.log",
    ]


def _kubectl_base() -> list[str]:
    """`kubectl` plus who and where: the reader kubeconfig with its own context, else this slot.

    The reader kubeconfig's only context is `verdict-reader`, so a `--context kind-...` next to
    it names a context the file doesn't have and kubectl fails. Without the file, pin the slot's
    context (kind-verdict, kind-verdict-2, ...) instead of whatever the default kubeconfig uses.
    """
    kubeconfig = os.environ.get("VERDICT_READER_KUBECONFIG") or str(
        REPO_ROOT / ".secrets" / "reader.kubeconfig"
    )
    cmd = ["kubectl", f"--request-timeout={KUBECTL_TIMEOUT_S}s"]
    if Path(kubeconfig).is_file():
        return cmd + ["--kubeconfig", kubeconfig]
    return cmd + ["--context", kube_context()]


def _kubectl(ptr: dict[str, Any]) -> str | None:
    try:
        cmd = _kubectl_base()
    except ValueError:  # VERDICT_CLUSTER is not a valid slot name
        return None
    cmd += [
        "logs",
        "-n",
        ptr["namespace"],
        ptr["pod"],
        "-c",
        ptr["container"],
        f"--since-time={ptr['since']}",
        f"--limit-bytes={LOG_LIMIT_BYTES}",
    ]
    if ptr.get("previous"):
        cmd.append("--previous")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S + 5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def read(ptr: dict[str, Any], logs_dir: Path, mode: str = "auto") -> LogText | None:
    if mode == "none":
        return None
    text, source = None, ""
    if mode in ("files", "auto"):
        for path in _candidates(logs_dir, ptr):
            if path.is_file():
                text, source = path.read_text(encoding="utf-8", errors="replace"), str(path)
                break
    if text is None and (mode == "kubectl" or (mode == "auto" and not logs_dir.exists())):
        text, source = _kubectl(ptr), "kubectl"
    if text is None:
        return None
    lines = text.splitlines()
    dropped = max(0, len(lines) - MAX_LINES)
    return LogText(ptr, lines[-MAX_LINES:], source, dropped)
