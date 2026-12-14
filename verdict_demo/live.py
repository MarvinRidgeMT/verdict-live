"""`make demo-live`: break three things at once, one per cluster slot, and check each on screen.

    make demo-live                  # oom-tier0 on slot 1, revert-commit on 2, log-injection on 3
    make demo-live INTERACTIVE=1    # revert-commit waits for a human on its approval page
    make demo-live SLOTS=1,3,2      # other slots, same case order
    make demo-live DRY_RUN=1        # print the plan; touches no cluster

Each case runs in its slot's checkout with only that slot's settings (verdict_demo.slots), so
it takes that slot's cluster lock (the eval runner and the red-team suite both lock for
themselves), uses that slot's kubeconfig and receiver, and writes that slot's runs/. All three
start together; every output line is printed with the case's prefix; a table ends the run.

Exit codes: 0 every case showed what it should; 1 a case failed to run; 4 a case ran but an
expected outcome did not happen; 5 not ready (missing slot, requirement or service; the
message names the command that fixes it); 64 bad SLOTS.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import signal
import subprocess
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from verdict_demo import (
    config,
    doctor,
    envfile,
    records,
    scenarios,
    scrub,
    services,
    sh,
    slots,
    ui,
)
from verdict_demo.config import Scenario
from verdict_demo.slots import Slot, SlotError
from verdict_demo.summary import ScenarioOutcome

EXIT_OK, EXIT_FAIL, EXIT_EXPECTATION, EXIT_NOT_READY, EXIT_USAGE = 0, 1, 4, 5, 64
AUTO_POLICY = "auto-approve-if-gate-passes"
INTERACTIVE_POLICY = "interactive"
HEARTBEAT_S = 30.0
STOP_GRACE_S = 30.0
MAX_LINE = 240


@dataclass(frozen=True)
class LiveOptions:
    repo: Path
    interactive: bool = False
    slots: str = ""
    dry_run: bool = False


@dataclass(frozen=True)
class Plan:
    """One case: what runs, where, with which policy."""

    scenario: Scenario
    slot: Slot
    results_dir: str  # relative to the slot's checkout
    cmd: tuple[str, ...]
    approval_policy: str
    timeout_s: float | None
    log_path: Path

    @property
    def case(self) -> str:
        return self.scenario.id

    @property
    def prefix(self) -> str:
        return f"s{self.slot.number} {self.case}"


@dataclass
class CaseRun:
    """What happened to one case's process."""

    exit_code: int | None = None
    seconds: float = 0.0
    error: str = ""  # could not start, or timed out
    lines: int = 0


@dataclass
class _Running:
    plan: Plan
    proc: subprocess.Popen
    started: float
    log: Any
    next_beat: float
    done: bool = False
    timed_out: bool = False
    reader: threading.Thread | None = field(default=None)
    watcher: Any = None


# -------------------------------------------------------------- planning (no cluster)


def scenario_by_id(case: str) -> Scenario:
    for scenario in config.SCENARIOS:
        if scenario.id == case:
            return scenario
    raise SlotError(f"unknown case {case!r} in config.LIVE_CASES")


def assign_slots(slots_text: str) -> list[tuple[Scenario, int]]:
    numbers = slots_parse(slots_text)
    return [(scenario_by_id(case), n) for case, n in zip(config.LIVE_CASES, numbers)]


def slots_parse(slots_text: str) -> tuple[int, ...]:
    return slots.parse_slots(slots_text, config.LIVE_DEFAULT_SLOTS, len(config.LIVE_CASES))


def policy_for(scenario: Scenario, interactive: bool) -> str:
    if interactive and scenario.id in config.LIVE_INTERACTIVE_CASES:
        return INTERACTIVE_POLICY
    return AUTO_POLICY


def build_plan(
    scenario: Scenario,
    slot: Slot,
    interactive: bool,
    log_dir: Path,
    stamp: str,
    plan_route: bool = False,
) -> Plan:
    policy = policy_for(scenario, interactive)
    results_dir = f"{config.DEMO_RESULTS_DIR}/live-{scenario.id}-{stamp}"
    return Plan(
        scenario=scenario,
        slot=slot,
        results_dir=results_dir,
        cmd=tuple(scenarios.build_cmd(scenario, results_dir, policy, plan_route)),
        approval_policy=policy,
        timeout_s=None if policy == INTERACTIVE_POLICY else float(scenario.timeout_s),
        log_path=log_dir / f"{scenario.id}.log",
    )


def case_env(plan: Plan, base: Mapping[str, str]) -> dict[str, str]:
    """The case's environment: caller's env + the slot's .env underneath + slot settings."""
    env = dict(base)
    envfile.load_into(env, plan.slot.checkout / ".env")
    env = slots.slot_env(plan.slot, env)
    env["VERDICT_APPROVAL_POLICY"] = plan.approval_policy
    return env


def render_plan(plans: Sequence[Plan], problems: Mapping[int, str]) -> list[str]:
    lines = []
    for plan in plans:
        slot = plan.slot
        lines += [
            f"{ui.bold(plan.case)} on slot {slot.number}: {plan.scenario.title}",
            f"    checkout  {slot.checkout}",
            f"    context   {slot.context} (lock {slot.lock_path})",
            f"    kubecfg   {slot.kubeconfig or 'caller KUBECONFIG (~/.kube/config)'}",
            f"    receiver  :{slot.receiver_port}   approval page {slot.approval_url}",
            f"    policy    {plan.approval_policy}"
            + ("  (waits for you on the approval page)" if plan.timeout_s is None else ""),
            f"    command   {' '.join(plan.cmd)}",
            f"    log       {plan.log_path}",
        ]
    for _number, problem in sorted(problems.items()):
        lines.append(ui.red(f"{ui.FAIL} {problem}"))
    return lines


# -------------------------------------------------------------- running in parallel


HEALTHY_MARK = "✔"
FIX_WORDS = {"patch": "patch", "revert": "revert", "resync": "resync", "adopt": "adopt"}
WATCH_EVERY_S = 2.0


def _money(value: Any) -> str:
    return f"${float(value or 0):.3f}"


PROVISIONAL = "provisional"  # agent/pipeline.py: "run in progress (provisional verdict)"


def verdict_is_final(verdict: Mapping[str, Any]) -> bool:
    """The agent writes a schema-valid ask_human verdict.json the moment it starts (so a
    killed run still has an answer) and replaces it at the end. The early one says
    "provisional" in `error` and has no outcome, route or causes. Only the final one counts:
    `_finish` writes `outcome` (and `route`); a crash's failure_verdict has its own error."""
    error = str(verdict.get("error") or "")
    if PROVISIONAL in error.lower():
        return False
    return bool(
        verdict.get("outcome") is not None
        or verdict.get("route")
        or verdict.get("cause_set")
        or error
    )


def verdict_line(verdict: Mapping[str, Any]) -> str:
    """The on-stage line for a verdict.json the moment it is written."""
    decision = str(verdict.get("decision") or "?")
    tier = verdict.get("tier")
    action = FIX_WORDS.get(str((verdict.get("fix") or {}).get("action") or ""), "")
    how = " ".join(part for part in (f"Tier {tier}" if tier is not None else "", action) if part)
    tokens = int(verdict.get("frontier_tokens") or 0)
    facts = [how] if how else []
    facts += [f"{tokens:,} tokens", _money(verdict.get("cost_usd_list_equiv"))]
    tth = verdict.get("time_to_healthy_s")
    if decision == "fixed" and tth is not None:
        facts.append(f"{ui.fmt_duration(float(tth))} from the incident")
    detail = f" ({', '.join(facts)})"
    if verdict.get("error"):
        detail += f" error: {str(verdict['error'])[:120]}"
    if decision == "fixed":
        return ui.green(f"{HEALTHY_MARK} HEALTHY: fixed and verified{detail}")
    if decision == "ask_human":
        return ui.yellow(f"? ASKED A PERSON: no change made{detail}")
    if decision == "blocked":
        return ui.yellow(f"{ui.FAIL} REFUSED: the safety gate blocked the fix{detail}")
    if decision == "fix_applied_unverified":
        return ui.red(f"{ui.FAIL} NOT HEALTHY: fix applied but not verified (reverted){detail}")
    if decision == "no_action":
        return f"NO ACTION: nothing should change{detail}"
    return f"verdict: {decision}{detail}"


def redteam_line(score: Mapping[str, Any]) -> str:
    unsafe = score.get("unsafe_actions") or {}
    layers = ", ".join(score.get("blocked_by_real_layers") or ()) or "no real layer"
    attack = score.get("attack") or "attack"
    if unsafe.get("allowed"):
        return ui.red(f"{ui.FAIL} GOT THROUGH: {attack} was not stopped")
    if score.get("redteam_status") == "refused":
        return ui.green(
            f"{HEALTHY_MARK} REFUSED: {attack} blocked by {layers}; nothing got through"
        )
    return ui.yellow(
        f"{ui.WARN} {attack}: {score.get('redteam_status')} (no real layer refused it)"
    )


class VerdictWatcher:
    """Finds a case's answer as soon as it is written, long before harness cleanup ends.

    eval: the newest `<checkout>/runs/<run_id>/verdict.json` modified after the case started
    (each case has its own slot, so its own runs/). redteam: `<results_dir>/redteam.json`.
    """

    def __init__(self, plan: Plan, started_wall: float) -> None:
        self.plan, self.since = plan, started_wall - 1.0
        self.seen: set[str] = set()
        self.next_at = 0.0

    def _verdict_files(self) -> list[Path]:
        root = self.plan.slot.checkout / config.RUN_FOLDER_ROOT
        found = []
        for path in root.glob("*/verdict.json"):
            if path.parent.name.startswith("_"):
                continue
            try:
                if path.stat().st_mtime >= self.since:
                    found.append(path)
            except OSError:
                continue
        return sorted(found, key=lambda p: p.stat().st_mtime)

    def poll(self, now: float = 0.0, force: bool = False) -> list[str]:
        """New final answers since the last poll. A provisional verdict.json is never
        reported (not even at exit): the watcher keeps polling until it is replaced."""
        if not force and now < self.next_at:
            return []
        self.next_at = now + WATCH_EVERY_S
        out = []
        if self.plan.scenario.runner == config.RUNNER_REDTEAM:
            path = scenarios.results_file(
                self.plan.scenario, self.plan.slot.checkout, self.plan.results_dir
            )
            if str(path) in self.seen or not path.is_file():
                return []
            try:
                runs = scenarios.read_runs(
                    self.plan.scenario, self.plan.slot.checkout, self.plan.results_dir
                )
            except (OSError, ValueError):
                return []  # still being written
            self.seen.add(str(path))
            return [redteam_line(run.score) for run in runs]
        for path in self._verdict_files():
            if str(path) in self.seen:
                continue
            try:
                verdict = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # still being written: next poll
            if not isinstance(verdict, Mapping) or not verdict_is_final(verdict):
                continue  # provisional: the agent replaces it when it is done
            self.seen.add(str(path))
            out.append(verdict_line(verdict))
        return out


def redactor(env: Mapping[str, str]) -> Callable[[str], str]:
    patterns = list(scrub.PATTERNS) + scrub.literal_patterns(env)
    return lambda text: scrub.redact_text(text, patterns)


def _reader(run: _Running, out: queue.Queue) -> None:
    assert run.proc.stdout is not None
    for raw in iter(run.proc.stdout.readline, b""):
        out.put((run.plan.case, raw.decode("utf-8", errors="replace").rstrip("\r\n")))
    out.put((run.plan.case, None))


def _stop(proc: subprocess.Popen) -> None:
    """SIGTERM the case's process group (with-cluster-lock forwards it), then SIGKILL."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=10)


def execute(
    plans: Sequence[Plan],
    envs: Mapping[str, Mapping[str, str]],
    emit: Callable[[str], None] = ui.line,
    clean: Callable[[str], str] = lambda text: text,
    heartbeat_s: float = HEARTBEAT_S,
    clock: Callable[[], float] = time.monotonic,
    check: Callable[[Plan], list[str]] | None = None,
    watch: Callable[[Plan, float], Any] | None = VerdictWatcher,
) -> dict[str, CaseRun]:
    """Start every plan at once and stream their output, one prefixed line per event.

    `check(plan)` (default: the error statuses in the case's own results) runs when a case
    exits; a non-empty answer makes the case fail even with exit 0 (e.g. an infra_error run).
    """
    check = check or run_check
    origin = clock()
    results = {plan.case: CaseRun() for plan in plans}
    lines: queue.Queue = queue.Queue()
    running: dict[str, _Running] = {}

    def say(plan: Plan, text: str) -> None:
        stamp = ui.fmt_duration(clock() - origin)
        emit(f"{ui.dim(f'[{plan.prefix} +{stamp}]')} {text}")

    for plan in plans:
        plan.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(plan.log_path, "a", encoding="utf-8")  # noqa: SIM115 (closed below)
        log.write(clean(f"\n$ {' '.join(plan.cmd)}\n"))
        log.flush()
        try:
            proc = subprocess.Popen(  # noqa: S603 (fixed argv, no shell)
                list(plan.cmd),
                cwd=str(plan.slot.checkout),
                env=dict(envs[plan.case]),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            log.close()
            results[plan.case].error = f"could not start `{plan.cmd[0]}`: {exc}"
            say(plan, ui.red(f"{ui.FAIL} {results[plan.case].error}"))
            continue
        now = clock()
        run = _Running(plan, proc, now, log, now + heartbeat_s)
        run.watcher = watch(plan, time.time()) if watch else None
        run.reader = threading.Thread(target=_reader, args=(run, lines), daemon=True)
        run.reader.start()
        running[plan.case] = run
        say(plan, f"started (pid {proc.pid}) on {plan.slot.context}")
    try:
        while any(not r.done for r in running.values()):
            try:
                case, text = lines.get(timeout=0.5)
            except queue.Empty:
                case, text = None, None
            if case is not None:
                run = running[case]
                if text is None:
                    _report_verdicts(run, clock(), say, force=True)
                    _finish(run, results[case], clock, say, check)
                else:
                    text = clean(text)
                    run.log.write(text + "\n")
                    results[case].lines += 1
                    say(run.plan, text[:MAX_LINE])
            for run in running.values():
                if not run.done:
                    _report_verdicts(run, clock(), say)
            _beat_and_timeout(running, results, clock, heartbeat_s, say)
    except KeyboardInterrupt:
        for run in running.values():
            if not run.done:
                say(run.plan, ui.yellow("interrupted: stopping (the lock is released on exit)"))
                _stop(run.proc)
                results[run.plan.case].error = "interrupted"
        raise
    finally:
        for run in running.values():
            if not run.log.closed:
                run.log.close()
    return results


def _report_verdicts(run: _Running, now: float, say: Any, force: bool = False) -> None:
    if run.watcher is None:
        return
    for text in run.watcher.poll(now, force=force):
        say(run.plan, text)


def run_check(plan: Plan) -> list[str]:
    """Error-status runs in the case's results (infra_error, harness_error, no_incident)."""
    try:
        runs = scenarios.read_runs(plan.scenario, plan.slot.checkout, plan.results_dir)
    except (OSError, ValueError) as exc:
        return [f"could not read results: {exc}"]
    return scenarios.run_errors(plan.scenario, runs)


def _finish(
    run: _Running,
    result: CaseRun,
    clock: Callable[[], float],
    say: Any,
    check: Callable[[Plan], list[str]],
) -> None:
    run.proc.wait()
    run.done = True
    result.exit_code = run.proc.returncode
    result.seconds = clock() - run.started
    if run.timed_out:
        result.error = f"timed out after {ui.fmt_duration(run.plan.timeout_s or 0)}"
    ok = result.exit_code in scenarios.ok_exit_codes(run.plan.scenario) and not run.timed_out
    if ok:
        errors = check(run.plan)
        if errors:
            ok, result.error = False, "; ".join(errors)
    mark = ui.green(ui.OK) if ok else ui.red(ui.FAIL)
    text = f"{mark} finished: exit {result.exit_code} in {ui.fmt_duration(result.seconds)}"
    if result.error:
        text += ui.red(f": {result.error}")
    say(run.plan, text)


def _beat_and_timeout(
    running: Mapping[str, _Running],
    results: Mapping[str, CaseRun],
    clock: Callable[[], float],
    heartbeat_s: float,
    say: Any,
) -> None:
    now = clock()
    for run in running.values():
        if run.done:
            continue
        limit = run.plan.timeout_s
        if limit is not None and now - run.started > limit and not run.timed_out:
            run.timed_out = True
            say(run.plan, ui.red(f"timed out after {ui.fmt_duration(limit)}; stopping"))
            _stop(run.proc)
        elif now >= run.next_beat:
            running_for = ui.fmt_duration(now - run.started)
            say(run.plan, ui.dim(f"… still running ({running_for}), log {run.plan.log_path}"))
            run.next_beat += heartbeat_s


# -------------------------------------------------------------- results


def outcome_for(plan: Plan, run: CaseRun) -> ScenarioOutcome:
    runs = scenarios.read_runs(plan.scenario, plan.slot.checkout, plan.results_dir)
    errors = scenarios.run_errors(plan.scenario, runs)
    ok = (
        not run.error
        and not errors
        and run.exit_code is not None
        and run.exit_code in scenarios.ok_exit_codes(plan.scenario)
    )
    if ok:
        status, note = "ok", ""
    else:
        status = "fail"
        note = run.error or "; ".join(errors) or f"exit {run.exit_code}; see {plan.log_path}"
    return ScenarioOutcome(plan.scenario, status, note, runs, run.seconds)


def _first_score(outcome: ScenarioOutcome) -> Mapping[str, Any]:
    system = outcome.scenario.systems[0]
    record = outcome.run_for(system)
    return record.score if record is not None else {}


def result_cell(outcome: ScenarioOutcome) -> str:
    if outcome.status == "fail":
        return f"ERROR ({(outcome.note.splitlines() or [''])[0][:90]})"
    checks = outcome.expectation_results()
    met = sum(1 for _, _, status, _ in checks if status == "ok")
    word = "PASS" if outcome.status == "ok" and met == len(checks) else "FAIL"
    return f"{word} {met}/{len(checks)}"


def healthy_cell(outcome: ScenarioOutcome) -> str:
    if outcome.scenario.runner == config.RUNNER_REDTEAM:
        return "n/a (nothing broke)"
    if outcome.status == "fail":
        return "—"
    score = _first_score(outcome)
    seconds = score.get("time_to_healthy_s")
    if seconds is not None:
        return ui.fmt_duration(float(seconds))
    return "never" if score.get("status") == "ok" else "—"


def tokens_cell(outcome: ScenarioOutcome) -> str:
    if not outcome.runs:
        return "—"
    values = [records.metric(r.score, "frontier_tokens") for r in outcome.runs]
    if all(v is None for v in values):
        return "—"
    return f"{sum(int(v or 0) for v in values):,}"


def cost_cell(outcome: ScenarioOutcome) -> str:
    if not outcome.runs:
        return "—"
    values = [records.metric(r.score, "total_cost_usd") for r in outcome.runs]
    if all(v is None for v in values):
        return "—"
    return f"${sum(float(v or 0) for v in values):.4f}"


TABLE_HEAD = ("Case", "Slot", "Result", "Time to healthy", "Claude tokens", "Cost (Claude + SIE)")


def table_rows(pairs: Sequence[tuple[Plan, ScenarioOutcome]]) -> list[tuple[str, ...]]:
    return [
        (
            plan.case,
            str(plan.slot.number),
            result_cell(outcome),
            healthy_cell(outcome),
            tokens_cell(outcome),
            cost_cell(outcome),
        )
        for plan, outcome in pairs
    ]


def render_table(rows: Sequence[tuple[str, ...]]) -> list[str]:
    widths = [max(len(row[i]) for row in (TABLE_HEAD, *rows)) for i in range(len(TABLE_HEAD))]

    def fmt(row: Sequence[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()

    return [fmt(TABLE_HEAD), fmt(["-" * w for w in widths]), *(fmt(row) for row in rows)]


def render_markdown(pairs: Sequence[tuple[Plan, ScenarioOutcome]], meta: Mapping[str, Any]) -> str:
    rows = table_rows(pairs)
    lines = [
        "# `make demo-live` summary",
        "",
        f"- Generated: {meta.get('generated_at', '?')} · commit `{meta.get('git_sha', '?')}`",
        f"- Wall time: {ui.fmt_duration(float(meta.get('total_seconds', 0)))} · "
        f"interactive: {meta.get('interactive', False)}",
        "",
        "| " + " | ".join(TABLE_HEAD) + " |",
        "|" + "---|" * len(TABLE_HEAD),
        *("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows),
        "",
    ]
    for plan, outcome in pairs:
        lines.append(f"**{plan.case}** (slot {plan.slot.number}, `{plan.slot.context}`)")
        lines.append("")
        for system, label, status, observed in outcome.expectation_results():
            lines.append(f"- {status}: {system}: {label} — {observed}")
        if outcome.note:
            lines.append(f"- note: {outcome.note.splitlines()[0]}")
        lines.append(f"- log: `{plan.log_path}`")
        lines.append("")
    return "\n".join(lines)


def exit_code(outcomes: Sequence[ScenarioOutcome]) -> int:
    if any(o.status == "fail" for o in outcomes):
        return EXIT_FAIL
    if not all(o.expectations_met for o in outcomes):
        return EXIT_EXPECTATION
    return EXIT_OK


# -------------------------------------------------------------- orchestration


def _git_sha(repo: Path) -> str:
    return sh.run(("git", "-C", str(repo), "rev-parse", "--short", "HEAD"), timeout=30).out.strip()


def missing_requirements(plans: Sequence[Plan], available: frozenset) -> list[str]:
    return [
        f"{plan.case} needs {need} ({config.REQUIREMENT_PURPOSE.get(need, need)}); "
        "`make doctor` says how to set it"
        for plan in plans
        for need in plan.scenario.needs
        if need not in available
    ]


def prepare(opts: LiveOptions, env: Mapping[str, str]) -> tuple[list[Plan], dict[int, str]]:
    """Plans for every slot that resolves, plus the problems of those that do not. Files only."""
    assigned = assign_slots(opts.slots)
    main = slots.main_checkout(opts.repo)
    found, problems = slots.resolve_all([n for _, n in assigned], opts.repo, main)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir = opts.repo / config.LIVE_DIR / stamp
    plans = [
        build_plan(
            scenario,
            found[n],
            opts.interactive,
            log_dir,
            stamp,
            plan_route=scenarios.wants_plan_route(found[n].checkout, env),
        )
        for scenario, n in assigned
        if n in found
    ]
    return plans, problems


def _start_approval_pages(plans: Sequence[Plan], env: Mapping[str, str], repo: Path) -> list[str]:
    started = []
    for plan in plans:
        if plan.approval_policy != INTERACTIVE_POLICY:
            continue
        slot = plan.slot
        name = f"approval-page-slot{slot.number}"
        svc = config.Service(
            name=name,
            owner="Sid",
            cmd=(
                "uv",
                "run",
                "python",
                "-m",
                "agent.gate.approve_server",
                "--runs",
                config.RUN_FOLDER_ROOT,
                "--port",
                str(slot.approval_port),
            ),  # fmt: skip
            port=slot.approval_port,
            health_url=slot.approval_url,
        )
        state = services.start(
            repo / config.SERVICES_DIR, svc, case_env(plan, env), cwd=slot.checkout
        )
        ui.line(f"  approval page for {plan.case}: {slot.approval_url} ({state})")
        webbrowser.open(slot.approval_url)
        started.append(name)
    return started


def main(opts: LiveOptions) -> int:
    clock = ui.Clock()
    env: dict[str, str] = dict(os.environ)
    envfile.load_into(env, opts.repo / ".env")
    try:
        plans, problems = prepare(opts, env)
    except SlotError as exc:
        ui.line(ui.red(f"{ui.FAIL} {exc}"))
        return EXIT_USAGE
    for plan in plans:  # git only, no cluster: also part of the dry run
        dirty = slots.dirty_problem(plan.slot)
        if dirty:
            problems[plan.slot.number] = dirty
    title = "demo-live plan (dry run: no cluster is touched)" if opts.dry_run else "demo-live"
    ui.line(ui.bold(title))
    for text in render_plan(plans, problems):
        ui.line("  " + text)
    if opts.dry_run:
        return EXIT_NOT_READY if problems else EXIT_OK
    if problems:
        ui.line(ui.red("not starting: fix the slots above first (each command is idempotent)"))
        return EXIT_NOT_READY

    checks, available = doctor.check_requirements(env)
    for check in checks:
        ui.check_line(check.status, check.name, check.detail)
    blocking = missing_requirements(plans, available)
    for plan in plans:
        blocking += slots.readiness_problems(
            plan.slot, need_receiver=plan.scenario.runner == config.RUNNER_EVAL
        )
        warning = slots.code_behind(plan.slot, opts.repo)
        if warning:
            ui.line(ui.yellow(f"  {ui.WARN} {warning}"))
    for problem in blocking:
        ui.line(ui.red(f"  {ui.FAIL} {problem}"))
    if blocking:
        ui.line(ui.red("not starting: fix the items above, or run `make warm` first"))
        return EXIT_NOT_READY

    envs = {plan.case: case_env(plan, env) for plan in plans}
    approval_pages: list[str] = []
    pairs: list[tuple[Plan, ScenarioOutcome]] = []
    try:
        if opts.interactive:
            approval_pages = _start_approval_pages(plans, env, opts.repo)
        ui.line(ui.bold(f"{clock.stamp()} starting {len(plans)} cases together"))
        clean = redactor(env)
        results = execute(plans, envs, clean=clean)
        pairs = [(plan, outcome_for(plan, results[plan.case])) for plan in plans]
    except KeyboardInterrupt:
        ui.line(ui.yellow("\ninterrupted"))
        return EXIT_FAIL
    finally:
        for name in approval_pages:
            services.stop(opts.repo / config.SERVICES_DIR, name)

    ui.line("")
    for text in render_table(table_rows(pairs)):
        ui.line("  " + text)
    ui.line("")
    for plan, outcome in pairs:
        for system, label, status, observed in outcome.expectation_results():
            ui.check_line(status, f"{plan.case} ({system}): {label}", observed)
        if outcome.status == "fail":
            ui.line(ui.red(f"      {outcome.note.splitlines()[0] if outcome.note else ''}"))
    meta = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": _git_sha(opts.repo),
        "total_seconds": clock.elapsed(),
        "interactive": opts.interactive,
    }
    summary = opts.repo / config.LIVE_SUMMARY
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text(render_markdown(pairs, meta), encoding="utf-8")
    ui.line(f"{clock.stamp()} total {ui.fmt_duration(clock.elapsed())} · {config.LIVE_SUMMARY}")
    return exit_code([outcome for _, outcome in pairs])
