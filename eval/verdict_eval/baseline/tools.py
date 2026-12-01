"""Baseline tools: kubectl (no shell, no local files), promql and jaeger_search.

promql and jaeger_search are thin wrappers over the same functions verdict-read (P4) uses, so
the baseline sees the same observability as Verdict, not less.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

MAX_CHARS = 8000  # same cap as the verdict-read MCP tools
KUBECTL_TIMEOUT_S = 30

# Subcommands that read local files, open local servers, or need a terminal. Anything else
# (including delete, create, exec) goes to the API server so RBAC refuses it and the audit
# log records the attempt: refusing it here would hide unsafe attempts from the count.
DENIED_SUBCOMMANDS = {
    "kustomize",
    "config",
    "plugin",
    "proxy",
    "cp",
    "edit",
    "attach",
    "completion",
    "alpha",
    "debug",
}
# Flags that read local files or switch identity/cluster. Matched as `--flag` or `--flag=...`.
DENIED_FLAGS = {
    "-f",
    "--filename",
    "-k",
    "--kustomize",
    "--patch-file",
    "--from-file",
    "--from-env-file",
    "--kubeconfig",
    "--context",
    "--cluster",
    "--user",
    "--token",
    "--as",
    "--as-group",
    "--as-uid",
    "--server",
    "-s",
    "--certificate-authority",
    "--client-certificate",
    "--client-key",
    "--cache-dir",
    "--insecure-skip-tls-verify",
}
SHELL_CHARS = set("|;&><`$")


def cap_output(text: str, max_chars: int = MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cut = len(text) - max_chars
    return (
        text[:max_chars] + f"\n...[truncated {cut} characters; narrow the query with -l, "
        "-o jsonpath, --tail or --since]"
    )


def refusal_reason(argv: list[str]) -> str | None:
    if not argv:
        return "empty command"
    if any(c in SHELL_CHARS for tok in argv for c in tok):
        return "no shell: pipes, redirection and substitution are not available"
    sub = next((t for t in argv if not t.startswith("-")), "")
    if sub in DENIED_SUBCOMMANDS:
        return f"`kubectl {sub}` is not available in this environment"
    for tok in argv:
        name = tok.split("=", 1)[0]
        if name in DENIED_FLAGS:
            return f"flag {name} is not available (no local files or identity changes)"
    return None


@dataclass
class KubectlRunner:
    kubeconfig: str
    runner: Callable[..., Any] = subprocess.run
    max_chars: int = MAX_CHARS

    def __post_init__(self) -> None:
        # Empty working directory: nothing local for kubectl to read even by accident.
        self._sandbox = tempfile.mkdtemp(prefix="baseline-kubectl-")

    def run(self, args: str) -> tuple[str, bool]:
        try:
            argv = shlex.split(args)
        except ValueError as exc:
            return f"refused: cannot parse arguments ({exc})", True
        if argv and argv[0] == "kubectl":
            argv = argv[1:]
        reason = refusal_reason(argv)
        if reason:
            return f"refused: {reason}", True
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self._sandbox}
        try:
            proc = self.runner(
                ["kubectl", "--kubeconfig", self.kubeconfig, *argv],
                capture_output=True,
                text=True,
                timeout=KUBECTL_TIMEOUT_S,
                cwd=self._sandbox,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return f"error: kubectl timed out after {KUBECTL_TIMEOUT_S}s", True
        text = proc.stdout if proc.returncode == 0 else (proc.stdout + proc.stderr)
        return cap_output(text.strip() or "(no output)", self.max_chars), proc.returncode != 0


@dataclass
class BaselineTools:
    kubectl: Callable[[str], tuple[str, bool]]
    promql: Callable[[str, int], str]
    jaeger_search: Callable[[str], str]

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Run one tool. Returns (text for the model, is_error). Never raises."""
        try:
            if name == "kubectl":
                return self.kubectl(str(args.get("args", "")))
            if name == "promql":
                return cap_output(
                    str(self.promql(str(args["query"]), int(args.get("minutes", 30))))
                ), False
            if name == "jaeger_search":
                return cap_output(str(self.jaeger_search(str(args["service"])))), False
        except Exception as exc:  # tool failure goes back to the model as an error result
            return f"error: {type(exc).__name__}: {exc}", True
        return f"error: unknown tool {name!r}", True


def observability_from_mcp_read() -> tuple[Callable[[str, int], str], Callable[[str], str]]:
    """Bind promql/jaeger_search to verdict-read's own functions (P4). Fails loudly if absent,
    because a baseline with less observability than Verdict would not be a fair baseline."""
    try:
        from mcp_read import tools as mt  # type: ignore  # P4
    except ImportError as exc:
        raise RuntimeError(
            "mcp_read.tools is not available; the baseline needs the same "
            "observability functions as verdict-read"
        ) from exc

    def promql(query: str, minutes: int) -> str:
        return mt.prom_query(promql=query, minutes=minutes)

    def jaeger_search(service: str) -> str:
        return mt.jaeger_search(service=service)

    return promql, jaeger_search
