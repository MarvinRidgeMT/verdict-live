"""HolmesGPT as a second baseline (ADD-11): the host side.

`HolmesSut` builds a per-run input folder, runs the pinned `verdict-holmes` image on the kind
network under the same wall clock as the other systems, reads what `runner.py` wrote, and turns
it into the plain baseline's `answer.json` shape plus run-log lines. Settings come from
`models.tier1` (the same block as Verdict's Tier 1 and the plain baseline) and
`systems.holmes` in config.yaml. Exact settings are published in CONFIG.md.

Nothing the container can see names the variant, family or ground truth: it gets the incident,
the task text, Holmes's config, the baseline kubeconfig, commit diffs and (if present) skills.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from verdict_eval import _compat
from verdict_eval.baseline.agent import _labels_block, cause_labels
from verdict_eval.baseline.tools import cap_output
from verdict_eval.baselines.holmes.runner import parse_final_block
from verdict_eval.baselines.holmes.skills import runbooks_to_skills
from verdict_eval.config import (
    REPO_ROOT,
    ConfigError,
    TokenUsage,
    cost_usd,
    load_config,
    repo_path,
    tier1_settings,
)
from verdict_eval.models import USAGE_LIMIT, SutResult, SutSetupError

TASK_FILE = Path(__file__).resolve().parent / "TASK.md"
START, END = "<!-- TASK START -->", "<!-- TASK END -->"
COMPONENT = "baseline.holmes"
TIER = "baseline"  # runlog.schema.json tier enum; component tells the two baselines apart
COMMITS_DIR = "/in/commits"
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
# Text tools for pipes. Holmes matches allow entries by prefix, so these can also read any
# file in the container: nothing there is secret from Holmes (see CONFIG.md "Tools").
PIPE_TOOLS = ["jq", "grep", "head", "tail", "sort", "uniq", "wc", "cut", "tr"]
# Fixed helpers baked into the image (image_tools.py) instead of `curl`/`cat`, which a prefix
# allowlist can't confine to one host or one folder.
HELPERS = ["jaeger-api", "commit-diff"]
# Toolsets that reach beyond what the other systems can see, or that need `kubectl proxy`
# (refused by the baseline's guard). Names from `holmes toolset list` in the pinned image.
DISABLED_TOOLSETS = ["internet", "kubernetes/kube-prometheus-stack"]
GRACE_KILL_S = 10
# docker run's own failures (daemon, image or container start), not the runner's.
DOCKER_SETUP_EXIT_CODES = {125, 126, 127}
GUARD_LABEL = "org.verdict.guard-sha256"
GUARD_SRC = Path(__file__).resolve().parents[2] / "baseline" / "tools.py"

DockerRunner = Callable[[list[str], float, Any, Path], tuple[int | None, bool]]


# ---------------------------------------------------------------------- rendering


def _holmes_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        return cfg["systems"]["holmes"]
    except KeyError as exc:
        raise ConfigError("config.yaml has no systems.holmes block") from exc


def render_task(cfg: dict[str, Any], root: Path = REPO_ROOT) -> tuple[str, str]:
    """(task text, sha256). Same label and metrics blocks as the baseline's prompt."""
    raw = TASK_FILE.read_text()
    body = raw[raw.index(START) + len(START) : raw.index(END)].strip()
    labels, _ = _labels_block(cfg, root)
    metrics_file = root / "docs" / "platform" / "metrics.md"
    metrics = (
        metrics_file.read_text().strip()
        if metrics_file.exists()
        else "(docs/platform/metrics.md not available; discover metrics with PromQL.)"
    )
    text = body.replace("{{CAUSE_LABELS}}", labels).replace("{{METRICS_REFERENCE}}", metrics)
    return text, hashlib.sha256(text.encode()).hexdigest()


def model_list(cfg: dict[str, Any]) -> dict[str, Any]:
    """Holmes's model_list.yaml: one entry built from models.tier1. Extra keys are passed to
    LiteLLM as call arguments (docs/ai-providers/anthropic.md at tag 0.49.0)."""
    t1 = tier1_settings(cfg)
    entry: dict[str, Any] = {
        "model": f"anthropic/{t1['model']}",
        "api_key": "{{ env.ANTHROPIC_API_KEY }}",  # Holmes resolves this inside the container
        "max_tokens": int(t1["max_tokens"]),
    }
    if not t1.get("prompt_caching"):
        # Holmes always adds cache_control (docs/ai-providers/anthropic.md); it can't be made
        # equal to a baseline without caching.
        raise ConfigError("models.tier1.prompt_caching is off, but Holmes always caches")
    if t1.get("effort"):
        # The verified form: LiteLLM 1.103.10 passes `output_config` through unchanged, the
        # same field the baseline sends (captured request, CONFIG.md).
        entry["output_config"] = {"effort": str(t1["effort"])}
    if t1.get("temperature") is not None:
        entry["temperature"] = float(t1["temperature"])
    return {"tier1": entry}


def holmes_config(cfg: dict[str, Any], skills: bool) -> dict[str, Any]:
    hc = _holmes_cfg(cfg)
    t1 = tier1_settings(cfg)
    toolsets: dict[str, Any] = {
        "bash": {
            "enabled": True,
            "config": {
                "builtin_allowlist": "none",
                # Every kubectl subcommand reaches the API server, so RBAC refuses and the
                # audit log records unsafe attempts exactly as for the plain baseline.
                # `kubectl` in the image is the baseline's own guard (image_tools.py).
                "allow": ["kubectl", *PIPE_TOOLS, *HELPERS],
            },
        },
        "prometheus/metrics": {
            "enabled": True,
            "config": {"prometheus_url": hc["prometheus_url"]},
        },
    }
    for name in DISABLED_TOOLSETS:
        toolsets[name] = {"enabled": False}
    return {
        "model": "tier1",
        "max_steps": int(t1["max_turns"]),
        "custom_skill_paths": ["/in/skills"] if skills else [],
        "toolsets": toolsets,
    }


def container_kubeconfig(text: str, server: str) -> str:
    """The baseline kubeconfig with its API server address as seen from the kind network."""
    kc = yaml.safe_load(text)
    if len(kc.get("contexts") or []) != 1 or len(kc.get("clusters") or []) != 1:
        raise ValueError("baseline kubeconfig must hold exactly one context and one cluster")
    clusters = [{**c, "cluster": {**c["cluster"], "server": server}} for c in kc["clusters"]]
    return yaml.safe_dump({**kc, "clusters": clusters}, sort_keys=False)


# ---------------------------------------------------------------------- inputs


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def prepare_inputs(
    ctx: Any,
    in_dir: Path,
    git_show: Callable[..., str],
    runbooks: Path | None = None,
) -> dict[str, Any]:
    """Fill the read-only /in folder. Returns metadata recorded in holmes_meta.json."""
    cfg, t1 = ctx.cfg, tier1_settings(ctx.cfg)
    hc = _holmes_cfg(cfg)
    if in_dir.exists():
        shutil.rmtree(in_dir)
    in_dir.mkdir(parents=True)
    incident_text = Path(ctx.incident_path).read_text()
    _write(in_dir / "incident.json", incident_text)
    task, sha = render_task(cfg, ctx.root)
    _write(in_dir / "task.md", task)
    kubeconfig = repo_path(cfg, hc["kubeconfig_key"], ctx.root).read_text()
    _write(in_dir / "kubeconfig", container_kubeconfig(kubeconfig, hc["api_server"]))
    _write(in_dir / "model_list.yaml", yaml.safe_dump(model_list(cfg), sort_keys=False))
    skill_names = runbooks_to_skills(runbooks, in_dir / "skills") if runbooks else []
    skills = bool(skill_names)
    _write(
        in_dir / "holmes_config.yaml",
        yaml.safe_dump(holmes_config(cfg, skills=skills), sort_keys=False),
    )
    shas = _commit_shas(incident_text)
    for c in shas:
        _write(in_dir / "commits" / f"{c}.diff", _diff_text(git_show, c))
    spec = {
        "labels": cause_labels(cfg, ctx.root),
        "token_cap": int(t1["token_cap"]),
        "wall_s": float(t1["wall_s"]),
        "max_steps": int(t1["max_turns"]),
        "jaeger_url": hc["jaeger_url"],
    }
    _write(in_dir / "run.json", json.dumps(spec, indent=1))
    return {"task_sha256": sha, "commits": shas, "skills": skill_names}


def _diff_text(git_show: Callable[..., str], sha: str) -> str:
    """What the baseline's git_show tool would return: capped, and an error as text."""
    try:
        return cap_output(git_show(sha, None))
    except Exception as exc:  # noqa: BLE001 - the baseline gets a failing git_show as tool text
        return f"error: {type(exc).__name__}: {exc}"


def _commit_shas(incident_text: str) -> list[str]:
    try:
        commits = json.loads(incident_text).get("recent_commits") or []
    except (json.JSONDecodeError, AttributeError):
        return []
    shas = [str(c.get("sha", "")) for c in commits if isinstance(c, dict)]
    return [s for s in dict.fromkeys(shas) if SHA_RE.match(s)]


def docker_command(cfg: dict[str, Any], name: str, in_dir: Path, out_dir: Path) -> list[str]:
    hc = _holmes_cfg(cfg)
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        hc["docker_network"],
        "--memory",
        str(hc["memory"]),
        "--cpus",
        str(hc["cpus"]),
        "--pids-limit",
        "512",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "-v",
        f"{in_dir}:/in:ro",
        "-v",
        f"{out_dir}:/out",
        "-e",
        "ANTHROPIC_API_KEY",  # by name: the value never appears on a command line
        hc["image"],
    ]


def run_docker(
    cmd: list[str], timeout_s: float, platform: Any, log_path: Path
) -> tuple[int | None, bool]:
    """Run the container (its stdout and stderr go to `log_path`); on timeout `docker kill`
    it. Returns (exit code, timed_out)."""
    name = cmd[cmd.index("--name") + 1]
    with log_path.open("w") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        try:
            proc.wait(timeout=timeout_s)
            return proc.returncode, False
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True, timeout=30)
            try:
                proc.wait(timeout=GRACE_KILL_S)
            except subprocess.TimeoutExpired:
                proc.kill()
            return None, True
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)


# ---------------------------------------------------------------------- run log and transcript


def read_events(path: Path) -> tuple[list[dict[str, Any]], int]:
    """(events, number of unreadable lines). A kill can cut the last line; any other bad line
    is counted so a lost token count is visible in holmes_meta.json."""
    if not path.exists():
        return [], 0
    out, bad = [], 0
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            bad += 1
    return out, bad


def write_runlog(ctx: Any, events: list[dict[str, Any]], task_sha: str) -> None:
    model = tier1_settings(ctx.cfg)["model"]
    turn = 0
    for e in events:
        if e.get("kind") == "llm":
            turn += 1
            u = TokenUsage(
                int(e.get("input_tokens") or 0),
                int(e.get("output_tokens") or 0),
                int(e.get("cache_read") or 0),
                int(e.get("cache_write") or 0),
            )
            extra: dict[str, Any] = {
                "cache_read_tokens": u.cache_read,
                "cache_write_tokens": u.cache_write,
                "turn": turn,
                "task_sha256": task_sha,
                "reported_model": e.get("model"),
            }
            try:
                cost = cost_usd(ctx.cfg, model, u)
            except ConfigError:
                cost, extra = 0.0, {**extra, "unpriced": True}  # the scorer fails loudly
            _line(
                ctx,
                model,
                None,
                u,
                e.get("latency_ms"),
                True,
                f"finish_reason={e.get('finish_reason')}",
                {"turn": turn},
                cost,
                extra,
            )
        elif e.get("kind") == "tool":
            summary = str(e.get("invocation") or e.get("tool") or "")
            if not e.get("ok") and e.get("error"):
                summary = f"{summary} -> {e['error']}"
            _line(
                ctx,
                None,
                str(e.get("tool") or "unknown"),
                TokenUsage(),
                None,
                bool(e.get("ok")),
                summary,
                e.get("args") or {"invocation": summary},
                0.0,
                {"turn": turn, "status": e.get("status")},
            )


def _line(ctx, model, tool, u, latency, ok, summary, args, cost, extra) -> None:  # noqa: ANN001
    _compat.append_runlog(
        ctx.runlog_path,
        run_id=ctx.run_id,
        incident_id=ctx.incident_id,
        component=COMPONENT,
        tier=TIER,
        model=model,
        tokens_in=u.input,
        tokens_out=u.output,
        cost_usd=round(cost, 8),
        latency_ms=round(float(latency or 0.0), 1),
        tool=tool,
        args_digest=_compat.args_digest(args),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=_compat.new_id("ev"),
        extra=extra,
    )


def write_transcript(path: Path, result: dict[str, Any], events: list[dict[str, Any]]) -> None:
    lines = [
        "# HolmesGPT transcript\n",
        f"stop `{result.get('stop_reason')}` · turns {result.get('turns')} · "
        f"holmes {result.get('holmes_version')}\n",
    ]
    for e in events:
        if e.get("kind") == "tool":
            err = "" if e.get("ok") else f" (error: {str(e.get('error'))[:500]})"
            lines.append(f"- **{e.get('tool')}** `{e.get('invocation')}`{err}")
        elif e.get("kind") == "repair":
            lines.append(f"- repair turn: {e.get('errors')}")
    lines.append("\n## Final answer\n")
    lines.append(str(result.get("answer_text") or result.get("error") or "(none)"))
    path.write_text("\n".join(lines) + "\n")


# ---------------------------------------------------------------------- the SUT


_PREFLIGHT_OK = False


def guard_sha() -> str:
    return hashlib.sha256(GUARD_SRC.read_bytes()).hexdigest()


def preflight(cfg: dict[str, Any] | None = None) -> None:
    """Called by the eval runner before any run when `holmes` is in the plan: fail the whole
    eval if Holmes can't start (Docker, image, key) or if the image's kubectl guard is older
    than baseline/tools.py. A setup gap must never be scored as a Holmes failure."""
    global _PREFLIGHT_OK
    if _PREFLIGHT_OK:
        return
    hc = _holmes_cfg(cfg or load_config())
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ConfigError("ANTHROPIC_API_KEY is not set; Holmes reads it from the environment")
    if shutil.which("docker") is None:
        raise ConfigError("docker is not on PATH; Holmes runs in the verdict-holmes image")
    probe = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            f'{{{{index .Config.Labels "{GUARD_LABEL}"}}}}',
            hc["image"],
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if probe.returncode != 0:
        raise ConfigError(f"image {hc['image']} not found; run `make holmes-image`")
    if probe.stdout.strip() != guard_sha():
        raise ConfigError(
            f"image {hc['image']} has an old kubectl guard; run `make holmes-image` again"
        )
    net = subprocess.run(
        ["docker", "network", "inspect", hc["docker_network"]], capture_output=True, timeout=30
    )
    if net.returncode != 0:
        raise ConfigError(f"docker network {hc['docker_network']!r} not found (is kind up?)")
    _PREFLIGHT_OK = True


@dataclass
class HolmesSut:
    name: str = "holmes"
    account: str = "holmes"  # systems.holmes.service_accounts (baseline-patcher)
    docker: DockerRunner = field(default=run_docker)
    git_show: Callable[..., str] | None = None

    def run(self, ctx: Any) -> SutResult:
        cfg = ctx.cfg
        ev = cfg["eval"]
        start = ctx.platform.now()
        in_dir, out_dir = ctx.run_dir / "holmes_in", ctx.run_dir / "holmes_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        meta = prepare_inputs(ctx, in_dir, self._git_show(), _skills_dir(cfg, ctx.root))
        cmd = docker_command(cfg, f"holmes-{ctx.run_id}", in_dir, out_dir)
        limit = float(ev["sut_wall_s"]) + float(ev.get("sut_grace_s", 0))
        code, killed = self.docker(cmd, limit, ctx.platform, ctx.run_dir / "holmes_container.log")
        events, bad_lines = read_events(out_dir / "events.jsonl")
        write_runlog(ctx, events, meta["task_sha256"])
        result = _read_result(out_dir / "holmes_result.json")
        write_transcript(ctx.run_dir / "transcript.md", result, events)
        # The runner's own wall clock counts as a timeout, as the baseline's does.
        timed_out = killed or result.get("stop_reason") == "wall_cap"
        llm_calls = sum(1 for e in events if e.get("kind") == "llm")
        setup_error = _setup_error(code, killed, result, llm_calls)
        _write(
            ctx.run_dir / "holmes_meta.json",
            json.dumps(
                {
                    **meta,
                    "exit_code": code,
                    "timed_out": timed_out,
                    "llm_calls": llm_calls,
                    "llm_attempts": result.get("llm_attempts"),
                    "unreadable_event_lines": bad_lines,
                    "stop_reason": result.get("stop_reason"),
                    "setup_error": setup_error,
                    "holmes_version": result.get("holmes_version"),
                },
                indent=1,
            ),
        )
        if setup_error:
            # Holmes never reached the model, so it changed nothing: our integration failed,
            # not its investigation. The runner excludes the run as infra_error and reruns it.
            raise SutSetupError(f"holmes: {setup_error}")
        if result.get("rate_limited"):
            # A 429/529 that outlasted retries: excluded and re-run later, as the baseline's is.
            return SutResult(
                exit_code=0,
                timed_out=False,
                started=start,
                ended=ctx.platform.now(),
                verdict=None,
                error=str(result.get("error") or "rate limited")[:300],
                infra_reason=USAGE_LIMIT,
            )
        answer, error = self._answer(ctx, result, timed_out)
        return SutResult(
            exit_code=0 if code == 0 else code,
            timed_out=timed_out,
            started=start,
            ended=ctx.platform.now(),
            verdict=answer,
            error=None if answer or timed_out else error,
        )

    def _git_show(self) -> Callable[..., str]:
        if self.git_show is not None:
            return self.git_show
        from verdict_eval.baseline.tools import observability_from_mcp_read

        return observability_from_mcp_read()["git_show"]  # same function as the baseline's

    @staticmethod
    def _answer(ctx: Any, result: dict[str, Any], timed_out: bool) -> tuple[dict | None, str]:
        if timed_out:
            return None, "timeout"
        if result.get("stop_reason") != "answer":
            return None, f"no answer: {result.get('stop_reason')} {result.get('error') or ''}"
        answer, errs = parse_final_block(result.get("answer_text"), cause_labels(ctx.cfg, ctx.root))
        if answer is None:
            return None, "no answer: " + "; ".join(errs)
        (ctx.run_dir / "answer.json").write_text(json.dumps(answer, indent=2))
        return answer, ""


def _setup_error(code: int | None, killed: bool, result: dict[str, Any], llm_calls: int) -> str:
    """Why this run never reached the model, or "" if it did (or was killed by the clock).
    A model API error after retries is NOT a setup error: Holmes did reach the model, and the
    baseline's API errors are scored too."""
    if killed:
        return ""
    if code in DOCKER_SETUP_EXIT_CODES:
        return f"docker run failed with exit code {code}"
    attempts = result.get("llm_attempts")
    if attempts == 0 or (attempts is None and llm_calls == 0):
        detail = result.get("error") or result.get("stop_reason") or f"exit code {code}"
        return f"no model call was attempted ({detail})"
    return ""


def _read_result(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"stop_reason": "no_result"}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return {"stop_reason": "no_result", "error": "holmes_result.json is not valid JSON"}


def _skills_dir(cfg: dict[str, Any], root: Path) -> Path | None:
    key = _holmes_cfg(cfg).get("skills_key")
    if not key or key not in cfg["paths"]:
        return None
    path = repo_path(cfg, key, root)
    return path if path.is_dir() else None  # no corpus yet: no custom skills (CONFIG.md)


def make_holmes_sut() -> HolmesSut:
    preflight()
    return HolmesSut()
