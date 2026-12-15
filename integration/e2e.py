"""End-to-end smoke test (Part C): inject a train variant and follow it to a verified fix.

    make e2e [FAULT=<train variant id>] [EVIDENCE=real|mock|auto] [AGENT=real|mock|auto]

Steps: receiver, [cluster lock] status, inject, incident, evidence, agent, apply, verify,
score, clear, status_after [unlock]. Status runs under the lock: on the shared cluster
another session's fault may be live until it releases the lock. Each step has a timeout; a
failure skips what depends on it, and clear always runs once something was injected. Every
artifact is checked against its contract as soon as it is produced, so a failure names the
component and the field.

The agent's folder runs/<run_id>/ never sees the fault id; the operator record
(fault id, step logs, score, report) goes to results/e2e/<run_id>/.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from integration import facts as facts_mod
from integration.config import (
    REPO_ROOT,
    ComponentUnavailable,
    load_config,
    module_available,
    render,
    repo_path,
    resolve_mode,
)
from integration.contracts import read_runlog, runlog_violations, violations
from integration.crossref import cause_violations, evidence_id_violations, load_cause_labels
from integration.report import render_report
from integration.steps import (
    FAIL,
    OK,
    StepResult,
    kill_group,
    run_command,
    short_path,
    skipped,
)
from verdict_common.cluster import (
    ClusterContextError,
    ClusterLockTimeout,
    cluster_lock,
    lock_path,
)
from verdict_common.ids import is_valid_id, new_id
from verdict_common.runlog import utc_now_iso

HELD_ENV = "VERDICT_CLUSTER_LOCK_HELD"
RECEIVER_API_TIMEOUT_S = 3
RECEIVER_WINDOW_MARGIN_S = 20.0
APPLY_ENV = "VERDICT_VERIFY_APPLY_CMD"
# What evidence, the agent and the receiver may see of the harness's environment, by exact
# name. Everything else (notably FAULT and MAKEFLAGS, which `make e2e FAULT=...` exports, and
# teammates' VERDICT_REVEAL_HELDOUT / VERDICT_SECRETS_DIR) stays operator-side. No
# ANTHROPIC_*: model calls go through `claude -p` on the Max plan, and an API key in the env
# would silently take precedence over that login.
COMPONENT_ENV_KEYS = frozenset(
    {
        # claude CLI login (claude -p): config dir and a `claude setup-token` token
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_OAUTH_TOKEN",
        # set or read by the platform (lock, verify, verdict-read, mocks)
        "VERDICT_RUN_ID",
        "VERDICT_CLUSTER",  # cluster slot (docs/platform/multi-cluster.md)
        "VERDICT_PORT_OFFSET",
        "VERDICT_CLUSTER_LOCK",
        "VERDICT_CLUSTER_LOCK_HELD",
        "VERDICT_LOCK_TIMEOUT_S",
        "VERDICT_VERIFY_APPLY_CMD",
        "VERDICT_MANIFESTS_ROOT",
        "VERDICT_REPO_ROOT",
        "VERDICT_READER_KUBECONFIG",
        "VERDICT_PROM_URL",
        "VERDICT_JAEGER_URL",
        "VERDICT_ALERTMANAGER_URL",
        "VERDICT_FRONTEND_URL",
        "VERDICT_NAMESPACE",
        "VERDICT_CLUSTER_CONTEXT",
        "VERDICT_READ_MAX_CHARS",
        "VERDICT_MEMORY_LEARN",  # learn from approval: opt-in live check only, never the eval
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "LANG",
        "TMPDIR",
        "TZ",
        "NO_COLOR",
        "VIRTUAL_ENV",
        "KUBECONFIG",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
    }
)
# Vendor and tool namespaces (Abhinav's SIE client, uv, locale), minus any name that sounds
# like ground truth.
COMPONENT_ENV_PREFIXES = ("SIE_", "SUPERLINKED_", "UV_", "LC_")
FORBIDDEN_NAME_PARTS = ("FAULT", "VARIANT", "GROUND", "TRUTH", "HELDOUT", "ORACLE", "CAUSE", "EVAL")
# The incident receiver also reads its own settings (INCIDENT_SETTLE_S, INCIDENT_WEBHOOK_TOKEN...).
RECEIVER_ENV_PREFIXES = (*COMPONENT_ENV_PREFIXES, "INCIDENT_")
CORE = ("inject", "incident", "evidence", "agent")
AFTER_AGENT = ("apply", "verify", "score")
# What results/ shows instead of the fault id while evidence or the agent may run: they run as
# the same OS user and know VERDICT_RUN_ID, so results/e2e/<run_id>/ is within their reach.
WITHHELD = "<withheld until the agent exits>"


@dataclass(frozen=True)
class E2EOptions:
    fault: str | None = None
    evidence: str = "auto"
    agent: str = "auto"
    root: Path = REPO_ROOT
    hold_lock: bool = True
    poll_s: float = 2.0
    run_id: str | None = None


@dataclass
class E2EResult:
    run_id: str
    fault: str
    run_dir: Path
    results_dir: Path
    approval_policy: str
    started: str
    modes: dict[str, str] = field(default_factory=dict)
    steps: list[StepResult] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    decision: str | None = None
    incident_dir: Path | None = None  # runs/<incident_id>/ (P4 incident, P3 apply and verify)

    def status_of(self, name: str) -> str | None:
        return next((s.status for s in self.steps if s.name == name), None)

    @property
    def passed(self) -> bool:
        """Verified fix (or a correct no_action), independent verify green, nothing failed."""
        fixed = self.status_of("apply") == OK or self.decision == "no_action"
        no_failures = all(s.status != FAIL for s in self.steps)
        return fixed and self.status_of("verify") == OK and no_failures

    @property
    def cluster_dirty(self) -> bool:
        return self.status_of("clear") == FAIL

    @property
    def first_failure(self) -> StepResult | None:
        return next((s for s in self.steps if s.status == FAIL), None)

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "fault": self.fault,
            "started": self.started,
            "approval_policy": self.approval_policy,
            "modes": self.modes,
            "passed": self.passed,
            "decision": self.decision,
            "cluster_dirty": self.cluster_dirty,
            "run_dir": str(self.run_dir),
            "incident_dir": str(self.incident_dir) if self.incident_dir else None,
            "results_dir": str(self.results_dir),
            "facts": self.facts,
            "steps": [asdict(s) for s in self.steps],
        }


class _Pipeline:
    def __init__(self, opts: E2EOptions, cfg: dict[str, Any]) -> None:
        self.opts, self.cfg, self.root = opts, cfg, opts.root
        self.e2e = cfg["e2e"]
        run_id = opts.run_id or new_id("run")
        self.result = E2EResult(
            run_id=run_id,
            fault=opts.fault or self.e2e["default_fault"],
            run_dir=repo_path(cfg, "runs_dir", self.root) / run_id,
            results_dir=repo_path(cfg, "results_dir", self.root) / run_id,
            approval_policy=self.e2e["approval_policy"],
            started=utc_now_iso(),
        )
        self.env = {**os.environ, "VERDICT_RUN_ID": run_id}
        self.templates: dict[str, list[str]] = {}
        self.incident_path: Path | None = None
        self.incident: dict[str, Any] = {}
        self.cursor = 0
        self.injected = False
        self.withhold_fault = True
        self.notes: dict[str, str] = {}
        self.seen_ids: set[str] = set()
        self.spec = self._variant_spec()

    # ---------------------------------------------------------------- bookkeeping
    def label(self, comp: str) -> str:
        c = self.cfg["components"][comp]
        mode = self.result.modes.get(comp, "real")
        tag = "" if mode == "real" else f" [{mode}]"
        return f"{c.get('label', comp)} ({c['owner']}){tag}"

    def add(self, step: StepResult) -> StepResult:
        self.result.steps.append(step)
        self.write()
        return step

    def write(self) -> None:
        self.result.results_dir.mkdir(parents=True, exist_ok=True)
        path = self.result.results_dir / "e2e.json"
        text = json.dumps(self.result.to_json(), indent=2) + "\n"
        if self.withhold_fault:
            text = text.replace(self.result.fault, WITHHELD)
        path.write_text(text, encoding="utf-8")

    def log(self, name: str) -> Path:
        return self.result.results_dir / "logs" / f"{name}.log"

    def timeout(self, name: str) -> float:
        return float(self.e2e["timeouts"][name])

    def _variant_spec(self) -> dict[str, Any]:
        path = repo_path(self.cfg, "train_specs", self.root) / f"{self.result.fault}.yaml"
        return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}

    def run_comp(self, name: str, comp: str, timeout_name: str, **values: Any) -> StepResult:
        """Resolve and run a cluster-side component (no mock), as step `name`."""
        try:
            template = self.templates.get(comp) or resolve_mode(self.cfg, comp, "real")[1]
        except ComponentUnavailable as exc:
            return StepResult(name, self.label(comp), FAIL, 0.0, str(exc))
        argv = render(template, run_id=self.result.run_id, **values)
        return run_command(
            name,
            self.label(comp),
            argv,
            self.timeout(timeout_name),
            self.log(name),
            env=self.env,
            cwd=self.root,
        )

    def component_env(self, prefixes: tuple[str, ...] = COMPONENT_ENV_PREFIXES) -> dict[str, str]:
        """Allowlisted env for evidence, the agent and the receiver: never FAULT, MAKEFLAGS or
        anything else that could carry the fault id."""
        fault = self.result.fault
        return {
            k: v
            for k, v in self.env.items()
            if fault not in v
            and (
                k in COMPONENT_ENV_KEYS
                or (k.startswith(prefixes) and not any(part in k for part in FORBIDDEN_NAME_PARTS))
            )
        }

    def exit_decisions(self, comp: str) -> dict[int, str]:
        """Non-zero exit codes that are a normal finish, each with the decision it implies."""
        table = self.cfg["components"][comp].get("exit_decisions") or {}
        return {int(code): decision for code, decision in table.items()}

    def sut_env(self, comp: str) -> tuple[dict[str, str], str | None]:
        """Env for evidence or the agent, as P5's eval sets it (eval/verdict_eval/sut.py), so
        the agent sees one interface here and in the eval. Returns (env, error)."""
        env = self.component_env()
        rd, e2e = self.result.run_dir, self.e2e
        env.update(
            {
                "RUN_ID": self.result.run_id,
                "VERDICT_RUN_ID": self.result.run_id,
                "INCIDENT_ID": self.incident["incident_id"],
                "VERDICT_RUN_DIR": str(rd),
                "VERDICT_RUNLOG": str(rd / "runlog.jsonl"),
                "VERDICT_MCP_CONFIG": str(self.root / e2e["mcp_config"]),
                "VERDICT_APPROVAL_POLICY": self.result.approval_policy,
                "VERDICT_SIE": "on",
                "VERDICT_BUDGET_WALL_S": f"{self.timeout('agent'):g}",
                "VERDICT_BUDGET_USD": str(e2e["agent_budget_usd"]),
            }
        )
        admin = env.get("KUBECONFIG") or str(Path.home() / ".kube" / "config")
        scoped = self.root / e2e["kubeconfigs"][comp]
        if scoped.exists():
            env["KUBECONFIG"] = str(scoped)
        elif self.result.modes[comp] != "mock":
            return env, (
                f"{self.label(comp)}: {e2e['kubeconfigs'][comp]} is missing; run "
                f"`make kubeconfigs` (Anish, P3) so it acts through its own account, not admin"
            )
        else:
            self.notes[comp] = f"admin kubeconfig: {e2e['kubeconfigs'][comp]} missing"
        if comp == "agent" and APPLY_ENV in env and env.get("KUBECONFIG") != admin:
            # P3's verify reads as admin (--context kind-verdict, absent from the scoped file)
            # and writes as the patcher itself.
            env[APPLY_ENV] = f"env KUBECONFIG={shlex.quote(admin)} {env[APPLY_ENV]}"
        return env, None

    # ---------------------------------------------------------------- steps
    def preflight(self) -> bool:
        try:
            for comp, mode in (("evidence", self.opts.evidence), ("agent", self.opts.agent)):
                self.result.modes[comp], self.templates[comp] = resolve_mode(self.cfg, comp, mode)
        except (ComponentUnavailable, ValueError) as exc:
            self.add(StepResult("preflight", "integration (Anish, P11)", FAIL, 0.0, str(exc)))
            return False
        self._export_apply_cmd()
        return True

    def _export_apply_cmd(self) -> None:
        """Hand the agent the same apply-and-check command this pipeline would use."""
        try:
            _, template = resolve_mode(self.cfg, "verify_apply", "real", env=self.env)
        except ComponentUnavailable:
            return
        command = shlex.join(template).replace("{python}", sys.executable)
        self.env.setdefault(APPLY_ENV, command)

    def _wait_quiet(self) -> str | None:
        """Before injecting, wait until no boutique alert is pending or firing: a cleared
        fault's alerts keep firing for minutes, and an incident built from them would be the
        previous run's (Sid, machine C). Returns a failure detail, or None when quiet or when
        Prometheus can't be reached (no cluster in fixture tests)."""
        from verify.http import HttpError, Prometheus  # noqa: PLC0415

        budget = float(os.environ.get("VERDICT_E2E_QUIET_S", "360"))
        deadline, prom, names = time.monotonic() + budget, Prometheus(), {}
        while True:
            try:
                names = prom.vector('ALERTS{namespace="boutique"}', label="alertname")
            except (HttpError, KeyError, ValueError):
                return None
            if not names or time.monotonic() >= deadline:
                break
            time.sleep(10)
        if names:
            return f"boutique alerts still pending or firing after {budget:.0f}s: " + ", ".join(
                sorted(names)
            )
        return None

    def _receiver_views(self) -> list[dict[str, Any]] | None:
        url = self.e2e.get("incidents_url")
        if not url:
            return None
        try:
            with urllib.request.urlopen(url, timeout=RECEIVER_API_TIMEOUT_S) as resp:
                views = json.loads(resp.read())
        except (OSError, ValueError):
            return None
        return [v for v in views if isinstance(v, dict)] if isinstance(views, list) else None

    def _wait_receiver_window(self) -> None:
        """Wait until the receiver's last incident is older than its update window. P4 adds a
        new alert to an incident frozen less than INCIDENT_UPDATE_WINDOW_S (600 s) ago when the
        Alertmanager group matches, so a run started sooner after the previous one on the same
        service gets no incident of its own (machine A, Dec 2: run-0df497d25542)."""
        from datetime import UTC, datetime  # noqa: PLC0415

        from mcp_read.timeutil import parse_ts  # noqa: PLC0415

        window = float(os.environ.get("INCIDENT_UPDATE_WINDOW_S", "600")) + RECEIVER_WINDOW_MARGIN_S
        views = self._receiver_views()
        stamps = [parse_ts(v.get("frozen_at") or v.get("first_seen")) for v in views or []]
        latest = max((t for t in stamps if t is not None), default=None)
        if latest is None:
            return
        wait = window - (datetime.now(UTC) - latest).total_seconds()
        if wait > 0:
            print(f"waiting {wait:.0f}s for the incident receiver's update window", flush=True)
            time.sleep(wait)

    def status(self, name: str) -> StepResult:
        step = self.run_comp(name, "status", "status")
        if name == "status" and step.status == OK:
            busy = self._wait_quiet()
            if busy:
                return _failed(step, f"{step.component}: {busy}")
            self._wait_receiver_window()
        text = self.log(name).read_text(errors="replace") if self.log(name).exists() else ""
        red = [" ".join(ln.split()[1:]) for ln in text.splitlines() if ln.split()[:1] == ["FAIL"]]
        if step.status != OK and red:  # P1's table: name the red rows, not make's last line
            return _failed(step, f"{step.component}: red: {'; '.join(red)}")
        if step.status == OK and "TODO" in text:
            return StepResult(
                name,
                step.component,
                FAIL,
                step.seconds,
                f"{step.component}: make status is not implemented yet (prints "
                f"TODO); log: {short_path(step.log)}",
                step.log,
            )
        return step

    def receiver(self) -> StepResult:
        check = self.run_comp("receiver", "receiver_check", "receiver_check")
        if check.status == OK:
            return StepResult("receiver", check.component, OK, check.seconds, "already running")
        try:
            _, template = resolve_mode(self.cfg, "receiver_start", "real")
        except ComponentUnavailable as exc:
            return StepResult(
                "receiver",
                self.label("receiver_start"),
                FAIL,
                check.seconds,
                f"receiver not running ({check.detail}); cannot start it: {exc}",
            )
        log = self.result.results_dir.parent / "receiver.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as fh:
            proc = subprocess.Popen(
                render(template),
                stdout=fh,
                stderr=subprocess.STDOUT,
                cwd=self.root,
                # The receiver outlives this run, and same-user processes can read its env.
                # VERDICT_RUNS_DIR: P4 writes runs/incidents.jsonl there; make it the runs/
                # this run reads (the checkout may be .integration/<date>).
                env={
                    **self.component_env(RECEIVER_ENV_PREFIXES),
                    "VERDICT_RUNS_DIR": str(repo_path(self.cfg, "runs_dir", self.root)),
                },
                start_new_session=True,
            )
        start = time.monotonic()
        deadline = start + self.timeout("receiver_start")
        while time.monotonic() < deadline:
            time.sleep(self.opts.poll_s)
            if self.run_comp("receiver", "receiver_check", "receiver_check").status == OK:
                return StepResult(
                    "receiver",
                    self.label("receiver_start"),
                    OK,
                    0.0,
                    f"started (pid {proc.pid}, log {log})",
                    str(log),
                )
            if proc.poll() is not None:
                detail = f"exited with code {proc.returncode} before its health check passed"
                break
        else:
            # Left running, it would keep the port and the next run would reuse a dead receiver.
            kill_group(proc)
            detail = "health check never passed; stopped it"
        return StepResult(
            "receiver",
            self.label("receiver_start"),
            FAIL,
            time.monotonic() - start,
            f"started pid {proc.pid}, {detail}; log: {short_path(log)}",
            str(log),
        )

    def inject(self) -> StepResult:
        log = repo_path(self.cfg, "incidents_log", self.root)
        self.cursor = log.stat().st_size if log.exists() else 0
        self.seen_ids = set(self._receiver_incidents() or {})
        try:
            resolve_mode(self.cfg, "inject", "real")
            self.injected = True  # the command is about to run: clear must run too
        except ComponentUnavailable:
            pass
        step = self.run_comp("inject", "inject", "inject", fault=self.result.fault)
        _redact(self.log("inject"), self.result.fault)  # argv and P2's output name the variant
        return step

    def _receiver_incidents(self) -> dict[str, str | None] | None:
        """{incident_id: path} from P4's GET /incidents, oldest first; None if unreachable.
        Alertmanager posts to one receiver per machine, often started from another checkout,
        so its runs/incidents.jsonl may not be ours; its API is."""
        url = self.e2e.get("incidents_url")
        if not url:
            return None
        try:
            with urllib.request.urlopen(url, timeout=RECEIVER_API_TIMEOUT_S) as resp:
                views = json.loads(resp.read())
            return {
                v["incident_id"]: v.get("path")
                for v in reversed(views)  # the receiver lists the newest first
                if isinstance(v, dict) and is_valid_id(v.get("incident_id", ""))
            }
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _next_incident(self, log: Path) -> tuple[str, Path] | None:
        for incident_id, path in (self._receiver_incidents() or {}).items():
            if incident_id not in self.seen_ids and path:  # path is set once it is written
                return incident_id, Path(path)
        if not log.exists() or log.stat().st_size <= self.cursor:
            return None
        with log.open(encoding="utf-8") as fh:
            fh.seek(self.cursor)
            for raw in fh:
                with contextlib.suppress(json.JSONDecodeError, KeyError, TypeError):
                    row = json.loads(raw)
                    path = Path(row["path"])
                    return row["incident_id"], path if path.is_absolute() else self.root / path
        return None

    def wait_incident(self) -> StepResult:
        label = "incident builder (Anish, P4)"
        log = repo_path(self.cfg, "incidents_log", self.root)
        tta = float(self.spec.get("time_to_alert_s") or self.e2e["default_time_to_alert_s"])
        limit = tta + float(self.e2e["incident_grace_s"])
        start = time.monotonic()
        while time.monotonic() - start < limit:
            found = self._next_incident(log)
            if found:
                return self._take_incident(label, *found, time.monotonic() - start)
            time.sleep(self.opts.poll_s)
        rel = log.relative_to(self.root) if log.is_relative_to(self.root) else log
        return StepResult(
            "incident",
            label,
            FAIL,
            limit,
            f"{label}: no incident row in {rel} after {limit:g}s "
            f"(time-to-alert {tta:g}s + {self.e2e['incident_grace_s']}s grace); "
            f"is the receiver getting Alertmanager webhooks?",
        )

    def _take_incident(self, label: str, row_id: str, path: Path, secs: float) -> StepResult:
        def fail(detail: str) -> StepResult:
            return StepResult("incident", label, FAIL, secs, f"{label}: {detail}")

        if not path.exists():
            return fail(f"row for {row_id!r} points to missing file {path}")
        doc, error = _load_json(path, label)
        if error:
            return StepResult("incident", label, FAIL, secs, error)
        problems = violations("incident", doc, str(path))
        if problems:
            return StepResult("incident", label, FAIL, secs, _first(problems))
        incident_id = doc["incident_id"]
        if not is_valid_id(row_id) or row_id != incident_id:
            return fail(
                f"incidents log row id {row_id!r} does not match incident.json "
                f"incident_id {incident_id} ({path})"
            )
        # runs/<incident_id>/ (P4's and P3's folder) from the schema-validated id, so it stays
        # inside runs/. Components get this copy, never the receiver's own path, which could
        # name anything. The agent's folder stays runs/<run_id>/ (P5's eval runner).
        incident_dir = repo_path(self.cfg, "runs_dir", self.root) / incident_id
        incident_dir.mkdir(parents=True, exist_ok=True)
        copy = incident_dir / "incident.json"
        if not copy.exists() or not copy.samefile(path):
            shutil.copy(path, copy)
        self.incident, self.incident_path = doc, copy
        self.result.incident_dir = incident_dir
        return StepResult(
            "incident", label, OK, secs, f"{incident_id} ({len(doc['alerts'])} alerts)"
        )

    def _component_step(self, comp: str, out: str, contract: str, **values: Any) -> StepResult:
        argv = render(self.templates[comp], approval_policy=self.result.approval_policy, **values)
        if any(self.result.fault in a for a in argv):
            return StepResult(
                comp, self.label(comp), FAIL, 0.0, "refusing to run: its argv names the fault id"
            )
        env, error = self.sut_env(comp)
        if error:
            return StepResult(comp, self.label(comp), FAIL, 0.0, error)
        self.result.run_dir.mkdir(parents=True, exist_ok=True)
        step = run_command(
            comp,
            self.label(comp),
            argv,
            self.timeout(comp),
            self.log(comp),
            env=env,
            cwd=self.root,
            ok_codes=frozenset({0, *self.exit_decisions(comp)}),
        )
        if step.status != OK:
            return step
        path = self.result.run_dir / out
        if not path.exists():
            return _failed(step, f"{step.component} exited 0 but wrote no {path}")
        doc, error = _load_json(path, step.component)
        if error:
            return _failed(step, error)
        problems = violations(contract, doc, str(path))
        problems += (
            runlog_violations(self.result.run_dir / "runlog.jsonl")
            if (self.result.run_dir / "runlog.jsonl").exists()
            else []
        )
        return _failed(step, _first(problems)) if problems else step

    def evidence(self) -> StepResult:
        self.result.run_dir.mkdir(parents=True, exist_ok=True)
        step = self._component_step(
            "evidence",
            "evidence.json",
            "evidence",
            incident=self.incident_path,
            run_dir=self.result.run_dir,
        )
        if step.status == OK:
            count = len(json.loads((self.result.run_dir / "evidence.json").read_text())["facts"])
            step = StepResult(
                step.name, step.component, OK, step.seconds, f"{count} facts", step.log
            )
        return step

    def agent(self) -> StepResult:
        rd = self.result.run_dir
        step = self._component_step(
            "agent",
            "verdict.json",
            "verdict",
            incident=self.incident_path,
            evidence=rd / "evidence.json",
            run_dir=rd,
        )
        if step.status != OK:
            return step
        verdict = json.loads((rd / "verdict.json").read_text())  # parsed and validated above
        self.result.decision = verdict["decision"]
        expected = self.exit_decisions("agent").get(step.code)
        if expected and verdict["decision"] != expected:
            return _failed(
                step,
                f"{step.component}: exit {step.code} means {expected}, but verdict.json field "
                f"'decision' is {verdict['decision']!r}",
            )
        problems = evidence_id_violations(verdict, read_runlog(rd / "runlog.jsonl"))
        labels = load_cause_labels(repo_path(self.cfg, "causes", self.root))
        problems += cause_violations(verdict, labels) if labels is not None else []
        if problems:
            return _failed(step, _first(problems))
        top = verdict["cause_set"][0]["cause_label"] if verdict["cause_set"] else "none"
        return StepResult(
            step.name,
            step.component,
            OK,
            step.seconds,
            f"tier {verdict['tier']}, {verdict['decision']}, cause {top}"
            + (f" ({self.notes['agent']})" if "agent" in self.notes else ""),
            step.log,
        )

    def apply(self) -> StepResult:
        rd = self.result.run_dir
        verdict = json.loads((rd / "verdict.json").read_text())
        if not verdict["fix"]:
            return skipped(
                "apply",
                self.label("verify_apply"),
                f"no fix in verdict (decision {verdict['decision']})",
            )
        comp = self.cfg["components"]["agent"]
        mode = "real" if self.result.modes["agent"] == "override" else self.result.modes["agent"]
        out = self.result.incident_dir / "apply.json"  # P3 writes runs/<incident_id>/apply.json
        if comp[mode].get("agent_applies"):
            if not out.exists():
                return StepResult(
                    "apply",
                    self.label("agent"),
                    FAIL,
                    0.0,
                    f"{self.label('agent')} has a fix but wrote no {out}: did "
                    f"verify apply-and-check run? see {self.log('agent')}",
                )
            step = StepResult("apply", self.label("verify_apply"), OK, 0.0, "", None)
        else:
            patch = rd / "fix.patch"
            patch.write_text(verdict["fix"]["patch"], encoding="utf-8")
            step = self.run_comp(
                "apply",
                "verify_apply",
                "apply",
                verdict=rd / "verdict.json",
                run_dir=rd,
                out=out,
                patch=patch,
                contract=self.contract(),
                incident_id=self.incident["incident_id"],
                window_s=self.e2e["verify_window_s"],
                timeout_s=self.e2e["verify_timeout_s"],
            )
            # verify exits non-zero when it reverts or refuses; apply.json says why.
            if step.status != OK and not out.exists():
                return step
        return self._check_apply(step, out)

    def contract(self) -> str:
        """Verify contract for this variant: spec verify_contract, else its family (P3 names
        contracts by family), else the configured default."""
        spec = self.spec
        return (
            spec.get("verify_contract") or spec.get("family") or self.e2e["default_verify_contract"]
        )

    def _check_apply(self, step: StepResult, out: Path) -> StepResult:
        """P3's apply.json: outcome verified is the only success."""
        if not out.exists():
            return _failed(step, f"{step.component} wrote no {out}")
        doc, error = _load_json(out, step.component)
        if error:
            return _failed(step, error)
        problems = violations("apply", doc, str(out))
        if problems:
            return _failed(step, _first(problems))
        if doc["outcome"] != "verified":
            check = doc["verify"] or {}
            why = check.get("failed_checks") or doc["refusals"] or doc["apply_errors"]
            return _failed(
                step,
                f"fix outcome {doc['outcome']} (contract {doc['contract']}, "
                f"reverted={doc['reverted']}): {', '.join(why) or check.get('reason') or '?'}",
            )
        if step.status != OK:
            # apply.json says verified, but the process failed or was killed: never a success.
            return _failed(step, f"{step.detail} (apply.json says verified; not trusted)")
        return StepResult(
            "apply",
            step.component,
            OK,
            step.seconds,
            f"commit {(doc['commit'] or '')[:7]}, {doc['contract']} verified",
            step.log,
        )

    def verify(self) -> StepResult:
        contract = self.contract()
        out = self.result.incident_dir / "verify.json"
        step = self.run_comp(
            "verify",
            "verify_run",
            "verify",
            contract=contract,
            incident_id=self.incident["incident_id"],
            window_s=self.e2e["verify_window_s"],
            timeout_s=self.e2e["verify_timeout_s"],
            out=out,
        )
        # P3's verify exits non-zero when the contract fails; verify.json says which checks.
        if step.status != OK and not out.exists():
            return step
        if not out.exists():
            return _failed(step, f"{step.component} wrote no {out}")
        doc, error = _load_json(out, step.component)
        if error:
            return _failed(step, error)
        problems = violations("verify", doc, str(out))
        if problems:
            return _failed(step, _first(problems))
        failed = [c["name"] for c in doc["checks"] if not c["pass"]]
        if not doc["pass"]:
            return _failed(step, f"{contract} failed: {', '.join(failed) or 'pass=false'}")
        if step.status != OK:  # verify.json says pass, but the process failed: not trusted
            return _failed(step, f"{step.detail} (verify.json says pass; not trusted)")
        return StepResult(
            "verify",
            step.component,
            OK,
            step.seconds,
            f"{contract}: {len(doc['checks'])} checks passed",
            step.log,
        )

    def score(self) -> StepResult:
        comp = self.cfg["components"]["score"]
        module = comp["real"].get("module")
        if module and not module_available(module):
            return skipped(
                "score",
                self.label("score"),
                f"scorer not available yet ({comp['owner']}: {module})",
            )
        return self.run_comp(
            "score",
            "score",
            "score",
            run_dir=self.result.run_dir,
            fault=self.result.fault,
            out=self.result.results_dir / "score.json",
        )

    def clear(self) -> StepResult:
        if not self.injected:
            return skipped("clear", self.label("clear"), "nothing was injected")
        return self.run_comp("clear", "clear", "clear", fault=self.result.fault)

    # ---------------------------------------------------------------- orchestration
    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the cluster lock (it verifies the kind-verdict context itself) and give
        children the env it sets while held: VERDICT_CLUSTER_LOCK_HELD, pinned KUBECONFIG."""
        if not self.opts.hold_lock:
            yield
            return
        with cluster_lock(f"make e2e {self.result.run_id}"):
            saved = {k: self.env.get(k) for k in (HELD_ENV, "KUBECONFIG")}
            self.env[HELD_ENV] = os.environ.get(HELD_ENV) or held_marker()
            if os.environ.get("KUBECONFIG"):
                self.env["KUBECONFIG"] = os.environ["KUBECONFIG"]
            try:
                yield
            finally:
                for key, value in saved.items():
                    if value is None:
                        self.env.pop(key, None)
                    else:
                        self.env[key] = value

    def skip_from(self, names: tuple[str, ...], reason: str) -> None:
        comp = {
            "inject": "inject",
            "incident": "receiver_check",
            "evidence": "evidence",
            "agent": "agent",
            "apply": "verify_apply",
            "verify": "verify_run",
            "score": "score",
            "clear": "clear",
            "status": "status",
            "status_after": "status",
            "receiver": "receiver_check",
        }
        for name in names:
            self.add(skipped(name, self.label(comp[name]), reason))

    def core_and_after(self) -> None:
        steps = {
            "inject": self.inject,
            "incident": self.wait_incident,
            "evidence": self.evidence,
            "agent": self.agent,
        }
        try:
            for i, name in enumerate(CORE):
                if self.add(self.guarded(name, steps[name])).status != OK:
                    self.skip_from(CORE[i + 1 :] + AFTER_AGENT, f"{name} failed")
                    return
        finally:
            self.withhold_fault = False  # evidence and the agent have exited (or never ran)
            self.write()
        self.add(self.guarded("apply", self.apply))
        self.add(self.guarded("verify", self.verify))
        self.add(self.guarded("score", self.score))

    STEP_COMPONENT = {
        "inject": "inject",
        "incident": "receiver_check",
        "evidence": "evidence",
        "agent": "agent",
        "apply": "verify_apply",
        "verify": "verify_run",
        "score": "score",
        "clear": "clear",
    }

    def guarded(self, name: str, fn: Any) -> StepResult:
        """Run a step; an unexpected exception fails that step (named), never the pipeline."""
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - reported as this step's failure
            label = self.label(self.STEP_COMPONENT.get(name, name))
            return StepResult(
                name, label, FAIL, 0.0, f"{label}: {type(exc).__name__} in step {name}: {exc}"
            )

    def run(self) -> E2EResult:
        self.write()
        if not self.preflight():
            return self.finish()
        if self.add(self.receiver()).status != OK:
            self.skip_from(
                ("status", *CORE, *AFTER_AGENT, "clear", "status_after"), "no incident receiver"
            )
            return self.finish()
        # Both status checks run under the cluster lock: on a shared cluster another session's
        # fault may be live until it releases the lock, so a check outside it proves nothing.
        try:
            with self.lock():
                if self.add(self.status("status")).status != OK:
                    self.skip_from(
                        (*CORE, *AFTER_AGENT, "clear", "status_after"), "cluster not green"
                    )
                    return self.finish()
                try:
                    self.core_and_after()
                finally:
                    self.add(self.guarded("clear", self.clear))
                self.add(self.status("status_after"))
        except (ClusterLockTimeout, ClusterContextError) as exc:
            self.add(StepResult("lock", "cluster lock (Anish, P0)", FAIL, 0.0, str(exc)))
            ran = {step.name for step in self.result.steps}
            pending = ("status", *CORE, *AFTER_AGENT, "clear", "status_after")
            self.skip_from(tuple(n for n in pending if n not in ran), "no cluster lock")
        return self.finish()

    def finish(self) -> E2EResult:
        self.withhold_fault = False  # no component is running any more
        try:
            self.result.facts = facts_mod.collect(self.result, self.cfg, self.root)
        except Exception as exc:  # noqa: BLE001 - the report must always be written
            self.result.facts = {"error": f"could not summarise artifacts: {exc}"}
        self.write()
        report = render_report(self.result)
        (self.result.results_dir / "report.txt").write_text(report + "\n", encoding="utf-8")
        return self.result


def held_marker() -> str:
    """Value for VERDICT_CLUSTER_LOCK_HELD: exactly lock_path() (an abspath, deliberately not
    symlink-resolved), which is what verdict_common.cluster compares against."""
    return lock_path()


def _load_json(path: Path, component: str) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{component}: cannot read {short_path(path)}: {exc}"
    except json.JSONDecodeError as exc:
        return None, f"{component}: {short_path(path)} is not valid JSON: {exc}"


def _first(problems: list[str]) -> str:
    more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
    return problems[0] + more


def _redact(path: Path, secret: str) -> None:
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        path.write_text(text.replace(secret, "<fault>"), encoding="utf-8")


def _failed(step: StepResult, detail: str) -> StepResult:
    log = f"; log: {short_path(step.log)}" if step.log else ""
    return StepResult(step.name, step.component, FAIL, step.seconds, detail + log, step.log)


def run_e2e(opts: E2EOptions, cfg: dict[str, Any] | None = None) -> E2EResult:
    return _Pipeline(opts, cfg or load_config()).run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m integration.e2e",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--fault", help="train variant id (default: config e2e.default_fault)")
    parser.add_argument("--evidence", default="auto", choices=["real", "mock", "auto"])
    parser.add_argument("--agent", default="auto", choices=["real", "mock", "auto"])
    args = parser.parse_args(argv)
    result = run_e2e(E2EOptions(fault=args.fault or None, evidence=args.evidence, agent=args.agent))
    print(render_report(result))
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
