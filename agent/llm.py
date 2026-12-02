"""The only place the agent calls Claude: headless Claude Code (`claude -p`) on the Max plan.

    from agent.llm import LlmClient
    llm = LlmClient(cfg)
    res = llm.run_claude(prompt, system, allowed_tools=["mcp__verdict-read__get_pods"],
                         mcp_config=path, max_turns=12, json_schema=schema,
                         component="tier1.investigate", run_log=log)

One run-log line per API response (deduplicated by message id), plus one
`extra.reconciliation` line per model for whatever the result's `modelUsage` holds beyond
them (Claude Code's side calls). Costs are API list-price equivalents from
agent/config.yaml, never Claude Code's own `total_cost_usd`. Command, environment, stream
parsing and failure classes follow P5's reference route (claude_route.py
on anish/eval; docs/eval/sut-contract.md §2), so Verdict and the baseline call Claude the
same way. Flags: https://code.claude.com/docs/en/headless and `claude --help` (2.1.331).

Usage or rate limits are retried with backoff (config `retry`); retries log
`RETRY usage_limit ...`. Only the final give-up raises UsageLimitError, and only the
caller writes the `USAGE_LIMIT:` line the eval keys on.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent.config import REPO_ROOT, TokenUsage, cost_usd, repo_path
from agent.runlog import RunLogger

SYNTHETIC_MODEL = "<synthetic>"
# claude -p gets an explicit allowlist of the parent environment, nothing else: no API
# keys, no patcher KUBECONFIG, no FAULT/EVAL_*/VERDICT_* values that could name the fault,
# and no internals of a parent Claude Code session (CLAUDE_CODE_SIMPLE=1 would force bare
# mode and refuse OAuth; ANTHROPIC_BASE_URL would point at the parent's proxy).
ENV_ALLOW = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR", "TZ",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
    "CLAUDE_CODE_OAUTH_TOKEN",
)  # fmt: skip
ENV_ALLOW_PREFIXES = ("LC_", "XDG_")
USAGE_LIMIT_MARK = "USAGE_LIMIT:"  # eval key (sut-contract §1.4); written by the caller only
RETRY_MARK = "RETRY usage_limit"
ROUTES = ("api", "plan")  # docs/eval/sut-contract.md §2; both run `claude -p`
ROUTE_ALIASES = {"claude_code": "plan"}
API_KEY_SOURCE = {"api": "ANTHROPIC_API_KEY", "plan": "none"}  # what init must report
_BILLING_RE = re.compile(r"credit balance|insufficient credit|billing", re.IGNORECASE)
# The API couldn't be reached at all: infrastructure, never the model's decision (S2).
_NETWORK_RE = re.compile(
    r"ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|can.t reach the api server"
    r"|connection error|network error|socket hang up",
    re.IGNORECASE,
)
RETRYABLE = ("usage_limit",)  # network: no extra retries (parity: the baseline has none)

_LIMIT_RE = re.compile(
    r"hit your (?:session|weekly|opus|sonnet|fable|usage) limit|usage limit|rate[ _-]?limit",
    re.IGNORECASE,
)
_AUTH_RE = re.compile(
    r"not logged in|please run /login|invalid api key|oauth token|authentication[ _]error",
    re.IGNORECASE,
)
_EPOCH_RE = re.compile(r"\|(\d{10})\b")


class LlmInfraError(RuntimeError):
    """The call can't be paid for or set up (out of API credit, missing credential). Not a
    usage limit: the agent stops with exit 3, never 75 (docs/eval/sut-contract.md §2)."""


def route_name(cfg: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    """$VERDICT_MODEL_ROUTE (the eval's) wins over config; `claude_code` means `plan`."""
    raw = environ.get("VERDICT_MODEL_ROUTE") or cfg["model_route"].get("route") or "api"
    route = ROUTE_ALIASES.get(str(raw), str(raw))
    if route not in ROUTES:
        raise LlmInfraError(f"model route {raw!r} is not one of {ROUTES}")
    return route


class UsageLimitError(RuntimeError):
    """The plan's usage or rate limit stopped every attempt. The run is an infra_error."""

    def __init__(self, message: str, retry_at: float | None = None) -> None:
        super().__init__(message)
        self.retry_at = retry_at


@dataclass(frozen=True)
class LlmResult:
    text: str
    json: Any
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float
    cost_usd_list_equiv: float
    num_turns: int
    session_id: str | None
    ok: bool
    error: str | None = None
    evidence_ids: tuple[str, ...] = ()  # run-log lines written for this call

    @property
    def frontier_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


# ---------------------------------------------------------------------- stream parsing


def usage_from(d: Mapping[str, Any] | None) -> TokenUsage:
    """TokenUsage from API usage (snake_case) or Claude Code's modelUsage (camelCase)."""
    d = d or {}

    def get(*keys: str) -> int:
        for k in keys:
            if d.get(k) is not None:
                return int(d[k])
        return 0

    return TokenUsage(
        get("input_tokens", "inputTokens"),
        get("output_tokens", "outputTokens"),
        get("cache_read_input_tokens", "cacheReadInputTokens"),
        get("cache_creation_input_tokens", "cacheCreationInputTokens"),
    )


@dataclass(frozen=True)
class ModelCall:
    message_id: str
    model: str
    usage: TokenUsage


@dataclass
class StreamState:
    """Everything read from one `claude -p --output-format stream-json` run."""

    init: dict[str, Any] | None = None
    calls: dict[str, ModelCall] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    texts: list[str] = field(default_factory=list)
    bad_lines: int = 0

    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            self.bad_lines += 1
            return
        if not isinstance(ev, dict):
            self.bad_lines += 1
            return
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            self.init = ev
        elif kind == "result":
            self.result = ev
        elif kind == "assistant":
            self._assistant(ev.get("message") or {})

    def _assistant(self, msg: Mapping[str, Any]) -> None:
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                self.texts.append(str(block["text"]))
        mid, model = msg.get("id"), msg.get("model")
        if not mid or not model or model == SYNTHETIC_MODEL:
            return
        # One response arrives as several events sharing an id; keep the largest usage.
        call = ModelCall(str(mid), str(model), usage_from(msg.get("usage")))
        prev = self.calls.get(call.message_id)
        if prev is None or call.usage.total > prev.usage.total:
            self.calls[call.message_id] = call

    def unlogged_usage(self) -> dict[str, TokenUsage]:
        """modelUsage totals beyond the per-call usage, per model, clamped at 0."""
        logged: dict[str, TokenUsage] = {}
        for c in self.calls.values():
            logged[c.model] = logged.get(c.model, TokenUsage()) + c.usage
        out = {}
        for model, raw in ((self.result or {}).get("modelUsage") or {}).items():
            if model == SYNTHETIC_MODEL:
                continue
            total, have = usage_from(raw), logged.get(model, TokenUsage())
            rest = TokenUsage(
                max(0, total.input - have.input),
                max(0, total.output - have.output),
                max(0, total.cache_read - have.cache_read),
                max(0, total.cache_write - have.cache_write),
            )
            if rest.total:
                out[model] = rest
        return out


@dataclass(frozen=True)
class Failure:
    kind: str  # usage_limit | auth | api_key | max_turns | timeout | budget | model_error
    message: str
    retry_at: float | None = None


def classify(state: StreamState, stderr: str = "", route: str = "plan") -> Failure | None:
    """Why a run failed, or None if it succeeded. A call paid the wrong way never passes."""
    init = state.init or {}
    expected = API_KEY_SOURCE[route]
    if init and init.get("apiKeySource", expected) != expected:
        return Failure(
            "api_key",
            f"apiKeySource={init.get('apiKeySource')}, route {route} needs {expected}",
        )
    r = state.result
    if r is not None and not r.get("is_error"):
        return None
    r = r or {}
    text = " ".join(
        str(x) for x in (r.get("result"), " ".join(map(str, r.get("errors") or [])), stderr) if x
    ).strip()
    if _NETWORK_RE.search(text):
        return Failure("network", text[:300])
    if _BILLING_RE.search(text):  # before the limit check: out of credit is not a usage limit
        return Failure("billing", text[:300])
    if r.get("api_error_status") == 429 or _LIMIT_RE.search(text):
        m = _EPOCH_RE.search(text)
        return Failure("usage_limit", text[:300], float(m.group(1)) if m else None)
    if r.get("api_error_status") in (401, 403) or _AUTH_RE.search(text):
        return Failure("auth", text[:300] or "authentication failed")
    if r.get("subtype") == "error_max_turns":
        return Failure("max_turns", f"stopped at max turns ({r.get('num_turns')})")
    if not r:
        return Failure("model_error", (stderr.strip() or "no result event")[:300])
    return Failure("model_error", text[:300] or str(r.get("subtype")))


# ---------------------------------------------------------------------- transport


class Proc(Protocol):
    def lines(self, deadline: float) -> Iterator[str]: ...
    def kill(self) -> None: ...
    @property
    def stderr(self) -> str: ...
    @property
    def timed_out(self) -> bool: ...


Transport = Callable[[list[str], dict[str, str], Path, str], Proc]


class _SubprocessProc:
    """`claude -p` as a child process group, read line by line with a hard deadline."""

    def __init__(self, cmd: list[str], env: dict[str, str], cwd: Path, stdin: str) -> None:
        self._p = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self._q: queue.Queue[str | None] = queue.Queue()
        self._err: list[str] = []
        self._timed_out = False
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()
        try:
            assert self._p.stdin is not None
            self._p.stdin.write(stdin)
            self._p.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def _pump_out(self) -> None:
        assert self._p.stdout is not None
        for line in self._p.stdout:
            self._q.put(line)
        self._q.put(None)

    def _pump_err(self) -> None:
        assert self._p.stderr is not None
        for line in self._p.stderr:
            if len(self._err) < 200:
                self._err.append(line)

    def lines(self, deadline: float) -> Iterator[str]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._timed_out = True
                self.kill()
                return
            try:
                line = self._q.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if line is None:
                self._p.wait(timeout=10)
                return
            yield line

    def kill(self) -> None:
        if self._p.poll() is not None:
            return
        try:
            os.killpg(self._p.pid, 15)
            self._p.wait(timeout=5)
        except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
            try:
                os.killpg(self._p.pid, 9)
            except (ProcessLookupError, PermissionError):
                pass

    @property
    def stderr(self) -> str:
        return "".join(self._err)

    @property
    def timed_out(self) -> bool:
        return self._timed_out


def subprocess_transport(cmd: list[str], env: dict[str, str], cwd: Path, stdin: str) -> Proc:
    return _SubprocessProc(cmd, env, cwd, stdin)


# ---------------------------------------------------------------------- client


def resolve_mcp_config(mcp_config: str | Path | None) -> Path | None:
    """Absolute path to the MCP config; the child runs from an empty temp dir."""
    if not mcp_config:
        return None
    path = repo_path(mcp_config).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"MCP config {path} does not exist")
    return path


# Settings the verdict-read server reads (mcp_read/server.py, calllog.py), passed through
# from the agent's own environment when set. Not the model: the MCP server is our code.
MCP_ENV_PASSTHROUGH = (
    "VERDICT_PROM_URL", "VERDICT_JAEGER_URL", "VERDICT_NAMESPACE", "VERDICT_RUNS_DIR",
    "VERDICT_MANIFESTS_REF", "VERDICT_READ_MAX_CHARS", "VERDICT_READ_MAX_RESPONSE_BYTES",
)  # fmt: skip
MCP_DOWN_STATUSES = ("failed", "needs-auth", "disabled")


def prepare_mcp_config(
    source: Path,
    dest_dir: Path,
    *,
    cfg: Mapping[str, Any],
    run_log: RunLogger,
    tier: str,
    environ: Mapping[str, str],
) -> tuple[Path, tuple[str, ...]]:
    """A per-call copy of .mcp.json that works from claude's empty working dir.

    `uv run` servers get `--directory <repo>` (from an empty dir uv can't find the project:
    "No module named mcp_read"). Each server gets an explicit env: this run's log, run and
    incident ids and tier (so its calls land in our run log with citable evidence ids), the
    reader kubeconfig, and the mcp_read settings above. Returns (path, server names)."""
    data = json.loads(source.read_text(encoding="utf-8"))
    servers: dict[str, Any] = {}
    reader = repo_path((cfg.get("paths") or {}).get("reader_kubeconfig") or "")
    if not reader.is_file():  # verdict-read refuses to start without it: fail before paying
        raise LlmInfraError(
            f"reader kubeconfig {reader} is missing; run `make kubeconfigs` (MCP tools need it)"
        )
    for name, raw in (data.get("mcpServers") or {}).items():
        spec = dict(raw)
        args = [str(a) for a in spec.get("args") or []]
        if Path(str(spec.get("command", ""))).name == "uv" and args[:1] == ["run"]:
            if "--directory" not in args:
                args = ["run", "--directory", str(REPO_ROOT), *args[1:]]
        spec["args"] = args
        env = {str(k): str(v) for k, v in (spec.get("env") or {}).items()}
        env.update({k: environ[k] for k in MCP_ENV_PASSTHROUGH if environ.get(k)})
        env.update(
            VERDICT_REPO_ROOT=str(REPO_ROOT),
            VERDICT_RUNLOG=str(Path(run_log.path).resolve()),
            RUN_ID=run_log.run_id,
            VERDICT_TIER=tier,
        )
        if run_log.incident_id:
            env["INCIDENT_ID"] = run_log.incident_id
        env["VERDICT_READER_KUBECONFIG"] = str(reader.resolve())
        spec["env"] = env
        servers[name] = spec
    out = dest_dir / "mcp.json"
    out.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return out, tuple(servers)


def unavailable_servers(init: Mapping[str, Any], expected: Sequence[str]) -> list[str]:
    """Configured MCP servers the init event reports missing or down."""
    if not expected:
        return []
    status = {
        str(s.get("name")): str(s.get("status"))
        for s in init.get("mcp_servers") or []
        if isinstance(s, dict)
    }
    return sorted(n for n in expected if n not in status or status[n] in MCP_DOWN_STATUSES)


def child_env(
    base: Mapping[str, str],
    cfg: Mapping[str, Any],
    config_dir: Path | None,
    route: str = "plan",
) -> dict[str, str]:
    """Environment for `claude -p`: an allowlist (ENV_ALLOW), the route's one credential,
    reader kubeconfig. `api`: ANTHROPIC_API_KEY only; `plan`: the OAuth token (or keychain)."""
    env = {k: v for k, v in base.items() if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIXES)}
    if route == "api":
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        key_env = str(cfg["model_route"].get("api_key_env") or "ANTHROPIC_API_KEY")
        if not base.get(key_env):
            raise LlmInfraError(f"route api needs {key_env} in the environment (the eval key)")
        env["ANTHROPIC_API_KEY"] = base[key_env]
    reader = repo_path((cfg.get("paths") or {}).get("reader_kubeconfig") or "")
    if reader.is_file():
        env["KUBECONFIG"] = str(reader)
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(int(cfg.get("max_output_tokens") or 16000))
    env["DISABLE_AUTOUPDATER"] = "1"
    env["VERDICT_MODEL_ROUTE"] = route
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        token_env = str(cfg["model_route"].get("oauth_token_env") or "CLAUDE_CODE_OAUTH_TOKEN")
        if route == "plan" and base.get(token_env):
            env["CLAUDE_CODE_OAUTH_TOKEN"] = base[token_env]
    return env


def build_command(
    cfg: Mapping[str, Any],
    *,
    system: str,
    allowed_tools: Sequence[str],
    mcp_config: Path | None,
    max_turns: int,
    json_schema: Mapping[str, Any] | None,
    max_budget_usd: float | None = None,
) -> list[str]:
    """`claude -p` with no built-in tools, only the given MCP tools, and our prompt only.

    Isolation is always on (no option to turn it off): `--tools ""` removes Read/Glob/Grep/
    Bash so the model cannot open any repo file (fault answers included); `--restricted` and
    `--setting-sources ""` load no user/project/local settings (hooks, plugins, CLAUDE.md
    dirs); the caller runs it from an empty temp dir. Not `--bare`: it refuses OAuth."""
    route = cfg["model_route"]
    cmd = [
        str(route.get("claude_bin") or "claude"),
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        str(cfg["model"]),
        "--max-turns",
        str(int(max_turns)),
        "--system-prompt",
        system,
        "--tools",
        "",
        "--restricted",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]
    if cfg.get("effort"):
        cmd += ["--effort", str(cfg["effort"])]
    if max_budget_usd is not None:
        cmd += ["--max-budget-usd", f"{max(0.0, max_budget_usd):.4f}"]
    if json_schema is not None:
        cmd += ["--json-schema", json.dumps(json_schema, separators=(",", ":"))]
    if mcp_config is not None:
        cmd += ["--mcp-config", str(mcp_config)]
    if allowed_tools:
        cmd += ["--allowedTools", ",".join(allowed_tools)]
    return cmd


def _claude_bin(cfg: Mapping[str, Any]) -> str:
    """claude_bin from config; a relative path is relative to the repo root (test fakes)."""
    raw = str(cfg["model_route"].get("claude_bin") or "claude")
    if "/" in raw:
        return str(repo_path(raw).resolve())
    return shutil.which(raw) or raw


class LlmClient:
    """Calls Claude through `claude -p`. Tests pass a replay transport (see FakeLlm)."""

    def __init__(
        self,
        cfg: Mapping[str, Any],
        *,
        transport: Transport = subprocess_transport,
        sleep: Callable[[float], None] = time.sleep,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.transport = transport
        self.sleep = sleep
        self.environ = os.environ if environ is None else environ

    # -------------------------------------------------------------- public API

    def run_claude(
        self,
        prompt: str,
        system: str,
        allowed_tools: Sequence[str] = (),
        mcp_config: str | Path | None = None,
        max_turns: int = 1,
        json_schema: Mapping[str, Any] | None = None,
        *,
        component: str,
        run_log: RunLogger,
        tier: str = "1",
        timeout_s: float | None = None,
        budget_usd: float | None = None,
    ) -> LlmResult:
        """One headless Claude Code run, retried on usage limits. See module docstring."""
        timeout = float(timeout_s or self.cfg["budget"]["tier1_seconds"])
        deadline = time.monotonic() + timeout
        source = resolve_mcp_config(mcp_config)
        with tempfile.TemporaryDirectory(prefix="verdict-mcp-") as mcp_tmp:
            mcp_path, servers = (None, ())
            if source is not None:
                mcp_path, servers = prepare_mcp_config(
                    source, Path(mcp_tmp), cfg=self.cfg, run_log=run_log, tier=tier,
                    environ=self.environ,
                )  # fmt: skip
            route = {**self.cfg["model_route"], "claude_bin": _claude_bin(self.cfg)}
            cmd = build_command(
                {**self.cfg, "model_route": route},
                system=system,
                allowed_tools=allowed_tools,
                mcp_config=mcp_path,
                max_turns=max_turns,
                json_schema=json_schema,
                max_budget_usd=budget_usd,
            )
            return self._run_attempts(
                cmd, prompt, component, tier, run_log, deadline, budget_usd, servers
            )

    def _run_attempts(
        self,
        cmd: list[str],
        prompt: str,
        component: str,
        tier: str,
        run_log: RunLogger,
        deadline: float,
        budget_usd: float | None,
        servers: tuple[str, ...],
    ) -> LlmResult:
        retry = self.cfg.get("retry") or {}
        attempts = max(1, int(retry.get("max_attempts", 1)))
        backoff = list(retry.get("backoff_s") or [0])
        route = route_name(self.cfg, self.environ)
        spent = 0.0
        ids: list[str] = []
        last: Failure | None = None
        for attempt in range(attempts):
            res, failure, cost = self._attempt(
                cmd, prompt, component, tier, run_log, deadline, budget_usd, spent, servers
            )
            spent += cost
            ids += list(res.evidence_ids)
            if failure is not None and failure.kind == "billing":
                raise LlmInfraError(f"out of API credit on route {route}: {failure.message}")
            if failure is not None and failure.kind == "network":
                # Claude Code already retried inside the call; the baseline adds no retries
                # of its own, so neither do we (P5 parity). Infra: exit 3, never 2 or 75.
                raise LlmInfraError(f"API unreachable on route {route}: {failure.message}")
            if failure is None or failure.kind not in RETRYABLE:
                return _with(res, evidence_ids=tuple(ids), cost_usd_list_equiv=spent)
            last = failure
            wait = float(backoff[min(attempt, len(backoff) - 1)])
            out_of_time = time.monotonic() + wait >= deadline
            if attempt == attempts - 1 or out_of_time:
                break
            ids.append(
                run_log.log(
                    component=component,
                    tier=tier,
                    ok=False,
                    tool="claude.retry",
                    result_summary=f"RETRY {failure.kind} attempt {attempt + 1}/{attempts}, "
                    f"waiting {wait:.0f}s: {failure.message}",
                    extra={"route": route, "backoff_s": wait},
                )
            )
            self.sleep(wait)
        assert last is not None
        raise UsageLimitError(last.message, last.retry_at)

    # -------------------------------------------------------------- one attempt

    def _attempt(
        self,
        cmd: list[str],
        prompt: str,
        component: str,
        tier: str,
        run_log: RunLogger,
        deadline: float,
        budget_usd: float | None,
        spent_before: float,
        servers: tuple[str, ...] = (),
    ) -> tuple[LlmResult, Failure | None, float]:
        route = route_name(self.cfg, self.environ)
        token_env = str(self.cfg["model_route"].get("oauth_token_env") or "")
        # api: always a fresh config dir; plan: only with a token (the keychain login needs
        # the default config dir)
        isolated = route == "api" or bool(token_env and self.environ.get(token_env))
        state = StreamState()
        started = time.monotonic()
        over_budget = False
        mcp_down: list[str] | None = None
        with tempfile.TemporaryDirectory(prefix="verdict-claude-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            config_dir = Path(tmp) / "config" if isolated else None
            if config_dir is not None:
                config_dir.mkdir()
            env = child_env(self.environ, self.cfg, config_dir, route)
            proc = self.transport(cmd, env, work, prompt)
            for line in proc.lines(deadline):
                state.feed(line)
                if budget_usd is not None and self._running_cost(state) + spent_before > budget_usd:
                    over_budget = True
                    proc.kill()
                    break
                if (
                    state.init
                    and state.init.get("apiKeySource", API_KEY_SOURCE[route])
                    != (API_KEY_SOURCE[route])
                ):
                    proc.kill()
                    break
                if state.init and mcp_down is None:
                    mcp_down = unavailable_servers(state.init, servers)
                    if mcp_down:
                        proc.kill()
                        break
            stderr, timed_out = proc.stderr, proc.timed_out
        latency_ms = (time.monotonic() - started) * 1000
        failure = classify(state, stderr, route)
        if mcp_down:  # the model would investigate blind: stop, don't let it guess
            failure = Failure("mcp_unavailable", f"MCP server(s) not connected: {mcp_down}")
        elif over_budget:
            failure = Failure("budget", f"list-price cost passed the cap ${budget_usd:.2f}")
        elif timed_out:
            failure = Failure("timeout", "wall-clock budget reached; claude -p was stopped")
        ids, total, cost = self._log_calls(
            state, component, tier, run_log, isolated, latency_ms, route
        )
        if failure is not None and failure.kind not in RETRYABLE:  # network gets a line too
            ids.append(
                run_log.log(
                    component=component,
                    tier=tier,
                    ok=False,
                    tool="claude.error",
                    latency_ms=latency_ms,
                    result_summary=f"{failure.kind}: {failure.message}",
                    extra={"route": route, "failure": failure.kind, "isolated": isolated},
                )
            )
        result = state.result or {}
        structured = result.get("structured_output")
        text = str(result.get("result") or "\n".join(state.texts))
        res = LlmResult(
            text=text,
            json=structured if structured is not None else _maybe_json(text),
            model=str(self.cfg["model"]),
            input_tokens=total.input,
            output_tokens=total.output,
            cache_read_tokens=total.cache_read,
            cache_write_tokens=total.cache_write,
            latency_ms=round(latency_ms, 3),
            cost_usd_list_equiv=cost,
            num_turns=int(result.get("num_turns") or 0),
            session_id=result.get("session_id") or (state.init or {}).get("session_id"),
            ok=failure is None,
            error=None if failure is None else f"{failure.kind}: {failure.message}",
            evidence_ids=tuple(ids),
        )
        return res, failure, cost

    def _running_cost(self, state: StreamState) -> float:
        return sum(cost_usd(self.cfg, c.model, c.usage) for c in state.calls.values())

    def _log_calls(
        self,
        state: StreamState,
        component: str,
        tier: str,
        run_log: RunLogger,
        isolated: bool,
        latency_ms: float,
        route: str,
    ) -> tuple[list[str], TokenUsage, float]:
        """One line per API response, then one reconciliation line per model."""
        ids: list[str] = []
        total, cost = TokenUsage(), 0.0
        rows = [(c.model, c.usage, False, c.message_id) for c in state.calls.values()]
        rows += [(m, u, True, None) for m, u in state.unlogged_usage().items()]
        for model, usage, reconciliation, message_id in rows:
            line_cost = cost_usd(self.cfg, model, usage)
            total, cost = total + usage, cost + line_cost
            extra = {
                "cache_read_tokens": usage.cache_read,
                "cache_write_tokens": usage.cache_write,
                "route": route,
                "isolated": isolated,
            }
            if reconciliation:
                extra["reconciliation"] = True
            ids.append(
                run_log.log(
                    component=component,
                    tier=tier,
                    ok=True,
                    model=model,
                    tool=None,
                    tokens_in=usage.input,
                    tokens_out=usage.output,
                    cost_usd=line_cost,
                    latency_ms=0.0 if reconciliation else latency_ms / max(1, len(state.calls)),
                    args={"message_id": message_id} if message_id else {"reconciliation": model},
                    result_summary=(
                        f"{model}: modelUsage beyond per-call lines"
                        if reconciliation
                        else f"{model} response {message_id}"
                    ),
                    extra=extra,
                )
            )
        return ids, total, cost


def _with(res: LlmResult, **changes: Any) -> LlmResult:
    return LlmResult(**{**res.__dict__, **changes})


def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------- test double


class _ReplayProc:
    def __init__(self, lines: list[str], stderr: str = "") -> None:
        self._lines, self._stderr = lines, stderr

    def lines(self, deadline: float) -> Iterator[str]:
        yield from self._lines

    def kill(self) -> None:
        pass

    @property
    def stderr(self) -> str:
        return self._stderr

    @property
    def timed_out(self) -> bool:
        return False


class FakeLlm(LlmClient):
    """Replays recorded `stream-json` transcripts through the real parser and logger.

    FakeLlm(cfg, ["agent/tests/fixtures/llm/usage_limit.jsonl", "ok_structured.jsonl"])
    Each run attempt consumes the next transcript (a path, or a list of JSON lines);
    `calls` records the commands that would have run.
    """

    FIXTURES = REPO_ROOT / "agent" / "tests" / "fixtures" / "llm"

    TEST_API_KEY = "test-api-key-not-real"  # never sent anywhere: the transport is a replay

    def __init__(
        self,
        cfg: Mapping[str, Any],
        transcripts: Sequence[str | Path | list[str]],
        environ: Mapping[str, str] | None = None,
    ):
        self._transcripts = list(transcripts)
        self.calls: list[dict[str, Any]] = []
        self.sleeps: list[float] = []
        env = {"PATH": "/usr/bin", "ANTHROPIC_API_KEY": self.TEST_API_KEY}
        super().__init__(
            cfg, transport=self._replay, sleep=self.sleeps.append, environ=environ or env
        )

    def _replay(self, cmd: list[str], env: dict[str, str], cwd: Path, stdin: str) -> Proc:
        if not self._transcripts:
            raise AssertionError("FakeLlm ran out of recorded transcripts")
        item = self._transcripts.pop(0)
        self.calls.append({"cmd": cmd, "env": env, "cwd": cwd, "stdin": stdin})
        if isinstance(item, list):
            return _ReplayProc(item)
        path = Path(item)
        if not path.is_absolute():
            path = self.FIXTURES / path
        return _ReplayProc(path.read_text(encoding="utf-8").splitlines())
