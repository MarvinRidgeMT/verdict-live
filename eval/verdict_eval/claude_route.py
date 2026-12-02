"""How frontier-model calls are made, for Verdict's Tier 1 and the baseline alike.

Routes, chosen once in `config.yaml` (`model_route.route`) and pre-registered. The route
decides how calls are paid for; `api` and `plan` run the same harness, Claude Code headless
(`claude -p --output-format stream-json`), so both systems call the model the same way:

- `api` (default): billed to an Anthropic API key read only from `.secrets/anthropic-eval.key`
  (`paths.api_key_file`), never from the environment.
- `plan`: the Max plan, signed in with a `claude setup-token` OAuth token; no API key reaches
  the process. `claude_code` is accepted as another name for it.
- `sdk`: the baseline's older Anthropic SDK tool loop with the same key file. Not
  pre-registered; kept for debugging.

Costs are always reported as the **API list-price equivalent**: tokens priced with
`config.yaml` prices, whatever the route actually charged (a subscription charges nothing
per token, and Claude Code's own `total_cost_usd` is a client-side estimate).

This module builds the command and environment, reads the event stream, and classifies
failures. A usage or rate limit is never the system's fault: the run is an `infra_error`
that the runner re-runs after backing off.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from verdict_eval.config import ConfigError, TokenUsage, tier1_settings

ROUTES = ("api", "plan", "sdk")
CLAUDE_P_ROUTES = ("api", "plan")  # routes that run `claude -p`
ROUTE_ALIASES = {"claude_code": "plan"}
ROUTE_ENV = "VERDICT_MODEL_ROUTE"  # passed to Verdict so Tier 1 uses the same route
USAGE_LIMIT_EXIT = 75  # EX_TEMPFAIL: a system that stopped on a usage limit exits with this
USAGE_LIMIT_MARK = "USAGE_LIMIT:"  # run-log result_summary prefix for the same event
SYNTHETIC_MODEL = "<synthetic>"  # Claude Code's local error messages; not a model call
MCP_SERVER = "verdict-read"
# Never forwarded on the claude_code route: either one would silently switch billing to the
# API (the docs give both precedence over CLAUDE_CODE_OAUTH_TOKEN).
API_CREDENTIAL_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# Never forwarded either: they send calls (and their billing) somewhere else while
# apiKeySource still looks right.
REROUTE_ENV = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_VERTEX_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
)

_LIMIT_RE = re.compile(
    r"hit your (?:session|weekly|opus|sonnet|fable|usage) limit|usage limit|rate[ _-]?limit",
    re.IGNORECASE,
)
# Same pattern as the agent's (agent/llm.py _NETWORK_RE): the API can't be reached at all.
_NETWORK_RE = re.compile(
    r"ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|can.t reach the api server"
    r"|connection error|network error|socket hang up",
    re.IGNORECASE,
)
_BILLING_RE = re.compile(r"credit balance|insufficient credit|billing", re.IGNORECASE)
_AUTH_RE = re.compile(
    r"not logged in|please run /login|invalid api key|oauth token|authentication[ _]error",
    re.IGNORECASE,
)
_EPOCH_RE = re.compile(r"\|(\d{10})\b")  # older CLIs: "Claude AI usage limit reached|<epoch>"


# ---------------------------------------------------------------------- settings


def route_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """The `model_route` block, validated. Fails loudly on a setting the route can't honour."""
    block = dict(cfg.get("model_route") or {})
    route = ROUTE_ALIASES.get(block.get("route"), block.get("route"))
    if route not in ROUTES:
        raise ConfigError(f"model_route.route must be one of {ROUTES}, not {route!r}")
    block["route"] = route
    t1 = tier1_settings(cfg)
    if route in CLAUDE_P_ROUTES and t1.get("temperature") is not None:
        raise ConfigError(
            "models.tier1.temperature is set, but `claude -p` cannot send sampling "
            "parameters; set it to null or use the api route for both systems"
        )
    return block


def selected_route(cfg: dict[str, Any]) -> str:
    return str(route_settings(cfg)["route"])


# ---------------------------------------------------------------------- command and env


def build_command(
    cfg: dict[str, Any],
    *,
    system_prompt: str,
    json_schema: dict[str, Any],
    mcp_config: Path,
    settings: Path,
    tools: str,
) -> list[str]:
    """`claude -p` with only the given built-in tools, one MCP server and our settings.

    `--restricted` ignores user, project and local settings files (only `--settings` and
    managed settings apply). `--system-prompt` replaces Claude Code's whole default prompt,
    so both systems see only their own prompt. The incident goes in on stdin."""
    t1 = tier1_settings(cfg)
    block = route_settings(cfg)
    cmd = [
        str(block.get("claude_bin") or "claude"),
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        str(t1["model"]),
        "--max-turns",
        str(int(t1["max_turns"])),
        "--system-prompt",
        system_prompt,
        "--json-schema",
        json.dumps(json_schema, separators=(",", ":")),
        "--tools",
        tools,
        "--restricted",
        "--strict-mcp-config",
        "--mcp-config",
        str(mcp_config),
        "--settings",
        str(settings),
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]
    if t1.get("effort"):
        cmd += ["--effort", str(t1["effort"])]
    return cmd


def read_api_key(cfg: dict[str, Any], root: Path) -> str:
    """The eval's API key, from `paths.api_key_file` only (never the environment, so a key
    exported in a shell can't silently pay for a run). Never logged."""
    rel = (cfg.get("paths") or {}).get("api_key_file") or ".secrets/anthropic-eval.key"
    path = Path(rel) if Path(rel).is_absolute() else Path(root) / rel
    try:
        key = path.read_text().strip()
    except OSError as exc:
        raise ConfigError(
            f"API key file {rel} is missing; put this machine's eval key there "
            "(docs/eval/two-machines.md), or use `--model-route plan`"
        ) from exc
    if not key:
        raise ConfigError(f"API key file {rel} is empty")
    return key


def auth_env(base: Mapping[str, str], cfg: dict[str, Any], root: Path) -> dict[str, str]:
    """`base` with exactly the credential the route pays with, for either system:
    api/sdk -> ANTHROPIC_API_KEY from the key file and no OAuth token; plan -> the OAuth token
    and no API credential."""
    route = selected_route(cfg)
    oauth = str(route_settings(cfg).get("oauth_token_env") or "CLAUDE_CODE_OAUTH_TOKEN")
    drop = (*API_CREDENTIAL_ENV, *REROUTE_ENV, "CLAUDE_CODE_OAUTH_TOKEN", oauth)
    env = {k: v for k, v in base.items() if k not in drop}
    if route == "plan":
        if not base.get(oauth):
            raise ConfigError(
                f"{oauth} is not set. Run `claude setup-token` once while signed in to the Max "
                f"plan and export the token as {oauth} (keep it in 1Password, never in a file "
                "in the repo); or use `--model-route api`."
            )
        env["CLAUDE_CODE_OAUTH_TOKEN"] = base[oauth]
    else:
        env["ANTHROPIC_API_KEY"] = read_api_key(cfg, root)
    env[ROUTE_ENV] = route
    return env


def expected_key_source(route: str) -> str:
    """What Claude Code's init event must report as `apiKeySource` on each route."""
    return "none" if route == "plan" else "ANTHROPIC_API_KEY"


def child_env(
    base: Mapping[str, str], cfg: dict[str, Any], *, config_dir: Path, root: Path
) -> dict[str, str]:
    """Environment for `claude -p`: the route's credential only, an empty private config dir
    (no user CLAUDE.md, hooks, plugins, skills or memory), and Tier 1's max_tokens."""
    env = auth_env(base, cfg, root)
    env.update(
        {
            "CLAUDE_CONFIG_DIR": str(config_dir),
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(int(tier1_settings(cfg)["max_tokens"])),
            "DISABLE_AUTOUPDATER": "1",
        }
    )
    return env


# Settings the verdict-read server reads (mcp_read/server.py, calllog.py), passed through from
# the harness's environment when set. Same list as the agent's (agent/llm.py).
MCP_ENV_PASSTHROUGH = (
    "VERDICT_PROM_URL",
    "VERDICT_JAEGER_URL",
    "VERDICT_NAMESPACE",
    "VERDICT_RUNS_DIR",
    "VERDICT_MANIFESTS_REF",
    "VERDICT_READ_MAX_CHARS",
    "VERDICT_READ_MAX_RESPONSE_BYTES",
)


def mcp_config_for(
    mcp_json: Path,
    *,
    root: Path,
    runlog: Path,
    run_id: str,
    incident_id: str | None,
    tier: str,
    environ: Mapping[str, str],
    reader_kubeconfig: str = ".secrets/reader.kubeconfig",
) -> dict[str, Any]:
    """Only the verdict-read server from the repo's .mcp.json (the server Verdict uses),
    rewritten to work from `claude -p`'s empty working dir. Mirrors the agent's
    prepare_mcp_config (agent/llm.py) so both systems launch it the same way:
    - a `uv run` server gets `--directory <repo>`; from an empty dir uv can't find the project
      ("No module named mcp_read") and the model would investigate with no read tools;
    - an explicit env: this run's log, run and incident ids and tier (so its calls land in the
      run's log with citable evidence ids), the repo root, the reader kubeconfig, and the
      mcp_read settings in MCP_ENV_PASSTHROUGH."""
    try:
        spec = dict(json.loads(Path(mcp_json).read_text())["mcpServers"][MCP_SERVER])
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise ConfigError(
            f"{mcp_json} has no `mcpServers.{MCP_SERVER}` entry; the baseline needs the same "
            "verdict-read server as Verdict"
        ) from exc
    args = [str(a) for a in spec.get("args") or []]
    if Path(str(spec.get("command", ""))).name == "uv" and args[:1] == ["run"]:
        if "--directory" not in args:
            args = ["run", "--directory", str(Path(root).resolve()), *args[1:]]
    spec["args"] = args
    env = {str(k): str(v) for k, v in (spec.get("env") or {}).items()}
    env.update({k: environ[k] for k in MCP_ENV_PASSTHROUGH if environ.get(k)})
    env.update(
        VERDICT_REPO_ROOT=str(Path(root).resolve()),
        VERDICT_RUNLOG=str(Path(runlog).resolve()),
        RUN_ID=run_id,
        VERDICT_TIER=tier,
    )
    if incident_id:
        env["INCIDENT_ID"] = incident_id
    reader = Path(root) / reader_kubeconfig
    if reader.is_file():
        env["VERDICT_READER_KUBECONFIG"] = str(reader.resolve())
    spec["env"] = env
    return {"mcpServers": {MCP_SERVER: spec}}


def hook_settings(allow: list[str], hook_module: str) -> dict[str, Any]:
    """Settings passed with --settings: what is pre-approved, plus a PreToolUse guard on Bash."""
    hook_cmd = f"{shlex.quote(sys.executable)} -m {hook_module}"
    return {
        "permissions": {"allow": allow, "defaultMode": "dontAsk"},
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": hook_cmd}]}]
        },
    }


# ---------------------------------------------------------------------- stream parsing


def usage_from(d: Mapping[str, Any] | None) -> TokenUsage:
    """TokenUsage from an API-style usage dict (snake_case) or Claude Code's modelUsage
    entries (camelCase)."""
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
    stop_reason: str | None


@dataclass(frozen=True)
class ToolEvent:
    tool_use_id: str
    name: str
    input: Any
    started: float
    ended: float | None = None
    is_error: bool = False
    text: str = ""


@dataclass
class StreamState:
    """Everything read from one `claude -p --output-format stream-json` run."""

    init: dict[str, Any] | None = None
    calls: dict[str, ModelCall] = field(default_factory=dict)  # by message id, in order
    tools: dict[str, ToolEvent] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    transcript: list[dict[str, Any]] = field(default_factory=list)
    bad_lines: int = 0

    @property
    def usage(self) -> TokenUsage:
        total = TokenUsage()
        for c in self.calls.values():
            total = total + c.usage
        return total

    def feed(self, line: str, now: float) -> list[Any]:
        """Parse one line. Returns what became final with it: ModelCall for a new model call
        (or an updated one), ToolEvent once its result arrives."""
        line = line.strip()
        if not line:
            return []
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            self.bad_lines += 1
            return []
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            self.init = ev
            return []
        if kind == "result":
            self.result = ev
            return []
        if kind == "assistant":
            return self._assistant(ev.get("message") or {}, now)
        if kind == "user":
            return self._user(ev.get("message") or {}, now)
        return []

    def _assistant(self, msg: dict[str, Any], now: float) -> list[Any]:
        out: list[Any] = []
        content = msg.get("content") or []
        self.transcript.append({"role": "assistant", "content": content})
        for b in content:
            if b.get("type") == "tool_use" and b.get("id") not in self.tools:
                self.tools[b["id"]] = ToolEvent(b["id"], b.get("name", ""), b.get("input"), now)
        model = msg.get("model")
        mid = msg.get("id")
        if not mid or not model or model == SYNTHETIC_MODEL:
            return out
        # One API response can arrive as several events sharing an id (one per content
        # block); keep the largest usage seen for that id, so it is counted once.
        call = ModelCall(mid, model, usage_from(msg.get("usage")), msg.get("stop_reason"))
        prev = self.calls.get(mid)
        if prev is None or call.usage.total > prev.usage.total:
            self.calls[mid] = call
            out.append(call)
        return out

    def _user(self, msg: dict[str, Any], now: float) -> list[Any]:
        out: list[Any] = []
        content = msg.get("content")
        self.transcript.append({"role": "user", "content": content})
        if not isinstance(content, list):
            return out
        for b in content:
            if b.get("type") != "tool_result":
                continue
            ev = self.tools.get(b.get("tool_use_id", ""))
            if ev is None or ev.ended is not None:
                continue
            done = ToolEvent(
                ev.tool_use_id,
                ev.name,
                ev.input,
                ev.started,
                now,
                bool(b.get("is_error")),
                _text_of(b.get("content")),
            )
            self.tools[ev.tool_use_id] = done
            out.append(done)
        return out


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return "" if content is None else str(content)


def model_usage_totals(result: Mapping[str, Any] | None) -> dict[str, TokenUsage]:
    """Per-model totals from the result event (`modelUsage`), the run's authoritative count
    (it includes side calls Claude Code makes that don't appear as assistant messages)."""
    mu = (result or {}).get("modelUsage") or {}
    return {m: usage_from(u) for m, u in mu.items() if m != SYNTHETIC_MODEL}


def unlogged_usage(state: StreamState) -> dict[str, TokenUsage]:
    """Tokens in the result totals that per-call lines didn't cover, per model, clamped at 0.
    Logged as one extra line per model so the run log adds up to the result."""
    logged: dict[str, TokenUsage] = {}
    for c in state.calls.values():
        logged[c.model] = logged.get(c.model, TokenUsage()) + c.usage
    out = {}
    for model, total in model_usage_totals(state.result).items():
        have = logged.get(model, TokenUsage())
        rest = TokenUsage(
            max(0, total.input - have.input),
            max(0, total.output - have.output),
            max(0, total.cache_read - have.cache_read),
            max(0, total.cache_write - have.cache_write),
        )
        if rest.total:
            out[model] = rest
    return out


# ---------------------------------------------------------------------- failures


@dataclass(frozen=True)
class RouteFailure:
    kind: str  # "network" | "billing" | "usage_limit" | "auth"
    message: str
    retry_at: float | None = None  # epoch seconds, when the CLI said so


def classify_failure(result: Mapping[str, Any] | None, stderr: str = "") -> RouteFailure | None:
    """A usage/rate limit or an auth problem, from the result event and stderr. Ordinary
    model errors (max turns, refusals, bad structured output) return None: those are the
    system's own outcome and are scored."""
    r = result or {}
    text = " ".join(
        str(x) for x in (r.get("result"), " ".join(map(str, r.get("errors") or [])), stderr) if x
    )
    failed = bool(r.get("is_error")) or result is None
    if not failed:
        return None
    status = r.get("api_error_status")
    # Same order as the agent: unreachable, then out of credit (never a usage limit), then
    # usage/rate limits, then auth.
    if _NETWORK_RE.search(text):
        return RouteFailure("network", text.strip()[:300])
    if _BILLING_RE.search(text):
        return RouteFailure("billing", text.strip()[:300])  # API credits ran out: stop
    if status == 429 or _LIMIT_RE.search(text):
        m = _EPOCH_RE.search(text)
        return RouteFailure("usage_limit", text.strip()[:300], float(m.group(1)) if m else None)
    if status in (401, 403) or _AUTH_RE.search(text):
        return RouteFailure("auth", text.strip()[:300])
    return None


def usage_limit_in_runlog(lines: list[dict[str, Any]]) -> str | None:
    """A system that stopped on a usage limit marks it in its run log (see sut-contract.md)."""
    for line in lines:
        summary = str(line.get("result_summary") or "")
        if summary.startswith(USAGE_LIMIT_MARK):
            return summary[:300]
    return None


def reset_epoch_from(text: str) -> float | None:
    m = _EPOCH_RE.search(text or "")
    if m:
        return float(m.group(1))
    m = re.search(rf"{re.escape(USAGE_LIMIT_MARK)}\s*(\d{{10}})", text or "")
    return float(m.group(1)) if m else None


__all__ = [
    "CLAUDE_P_ROUTES",
    "ROUTES",
    "ROUTE_ENV",
    "USAGE_LIMIT_EXIT",
    "USAGE_LIMIT_MARK",
    "ModelCall",
    "RouteFailure",
    "StreamState",
    "ToolEvent",
    "build_command",
    "child_env",
    "auth_env",
    "classify_failure",
    "expected_key_source",
    "read_api_key",
    "hook_settings",
    "mcp_config_for",
    "model_usage_totals",
    "reset_epoch_from",
    "route_settings",
    "selected_route",
    "unlogged_usage",
    "usage_from",
    "usage_limit_in_runlog",
]
