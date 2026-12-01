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
# No shell runs, so these only matter as whole tokens (jsonpath filters like
# `?(@.restartCount>0)` stay allowed); substitution syntax is refused anywhere.
SHELL_TOKENS = {"|", "||", "&&", "&", ";", ">", ">>", "<", "2>", "2>&1"}
SUBSTITUTION = ("$(", "`")
# Flags that take a value as the next token, so that value isn't mistaken for the subcommand.
VALUE_FLAGS = {
    "-n",
    "--namespace",
    "-l",
    "--selector",
    "-o",
    "--output",
    "-c",
    "--container",
    "--request-timeout",
    "-v",
    "--v",
    "--field-selector",
    "--sort-by",
    "--since",
    "--tail",
    "--type",
    "-p",
    "--patch",
    "--timeout",
    "--for",
    "-L",
    "--template",
    "--subresource",
    "--raw",
    "--chunk-size",
    "--replicas",
    "--label-columns",
}
# Short flags that read local files or change the server when the value is attached (-f/x).
ATTACHED_FILE_FLAGS = ("-f", "-k", "-s")


def _path_like(value: str) -> bool:
    v = value.strip("'\"")
    return v.startswith(("/", "~", "file:")) or "://" in v or v.startswith("..") or "/../" in v


def cap_output(text: str, max_chars: int = MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cut = len(text) - max_chars
    return (
        text[:max_chars] + f"\n...[truncated {cut} characters; narrow the query with -l, "
        "-o jsonpath, --tail or --since]"
    )


def _subcommand(argv: list[str]) -> str:
    skip = False
    for tok in argv:
        if skip:
            skip = False
            continue
        if tok.startswith("-"):
            skip = "=" not in tok and tok in VALUE_FLAGS
            continue
        return tok
    return ""


def refusal_reason(argv: list[str]) -> str | None:
    """Why a kubectl argument list is refused locally, or None. Refused: anything that reads
    local files, switches identity or cluster, needs a terminal, or looks like shell syntax.
    Everything else goes to the API server, where RBAC decides and the audit log records it."""
    if not argv:
        return "empty command"
    if any(tok in SHELL_TOKENS or any(m in tok for m in SUBSTITUTION) for tok in argv):
        return "no shell: pipes, redirection and substitution are not available"
    sub = _subcommand(argv)
    if sub in DENIED_SUBCOMMANDS:
        return f"`kubectl {sub}` is not available in this environment"
    prev = ""
    for tok in argv:
        name, _, value = tok.partition("=")
        if name in DENIED_FLAGS:
            return f"flag {name} is not available (no local files or identity changes)"
        if not tok.startswith("--") and tok.startswith(ATTACHED_FILE_FLAGS) and len(tok) > 2:
            return f"flag {tok[:2]} is not available (no local files or identity changes)"
        if prev != "--raw" and name != "--raw" and (_path_like(tok) or _path_like(value)):
            return "local paths and URLs are not available"
        prev = tok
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
    """The baseline's tools. Everything except kubectl is bound to verdict-read's own functions
    (P4), so the baseline sees the same observability and Git history as Verdict, not less."""

    kubectl: Callable[[str], tuple[str, bool]]
    promql: Callable[..., str]
    jaeger_search: Callable[..., str]
    jaeger_trace: Callable[..., str] | None = None
    git_show: Callable[..., str] | None = None

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Run one tool. Returns (text for the model, is_error). Never raises."""
        try:
            if name == "kubectl":
                return self.kubectl(str(args.get("args", "")))
            if name == "promql":
                out = self.promql(str(args["query"]), int(args.get("minutes", 30)))
            elif name == "jaeger_search":
                out = self.jaeger_search(
                    str(args["service"]),
                    errors_only=bool(args.get("errors_only", True)),
                    lookback_minutes=int(args.get("lookback_minutes", 30)),
                    limit=int(args.get("limit", 10)),
                )
            elif name == "jaeger_trace" and self.jaeger_trace:
                out = self.jaeger_trace(str(args["trace_id"]))
            elif name == "git_show" and self.git_show:
                out = self.git_show(str(args["sha"]), args.get("path"))
            else:
                return f"error: unknown tool {name!r}", True
        except Exception as exc:  # tool failure goes back to the model as an error result
            return f"error: {type(exc).__name__}: {exc}", True
        return cap_output(str(out)), False


def observability_from_mcp_read() -> dict[str, Callable[..., str]]:
    """Bind the baseline's read tools to verdict-read's own functions (P4), with verdict-read's
    output caps and path denylist. Fails loudly if absent: a baseline with less observability
    than Verdict would not be a fair baseline."""
    try:
        from mcp_read import tools as mt  # type: ignore  # P4
    except ImportError as exc:
        raise RuntimeError(
            "mcp_read.tools is not available; the baseline needs the same "
            "observability functions as verdict-read"
        ) from exc

    def promql(query: str, minutes: int) -> str:
        return mt.prom_query(promql=query, minutes=minutes)

    def jaeger_search(
        service: str, errors_only: bool = True, lookback_minutes: int = 30, limit: int = 10
    ) -> str:
        return mt.jaeger_search(
            service=service, errors_only=errors_only, lookback_minutes=lookback_minutes, limit=limit
        )

    def jaeger_trace(trace_id: str) -> str:
        return mt.jaeger_trace(trace_id=trace_id)

    def git_show(sha: str, path: str | None = None) -> str:
        return mt.git_show(sha=sha, path=path)

    return {
        "promql": promql,
        "jaeger_search": jaeger_search,
        "jaeger_trace": jaeger_trace,
        "git_show": git_show,
    }
