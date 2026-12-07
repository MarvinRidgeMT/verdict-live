"""`make demo`: doctor → cluster → services → status → scenarios → summary, unattended.

Exit codes: 0 all ran and every scenario showed what it should; 1 a step failed;
3 finished but some scenarios were skipped (missing API keys); 4 finished but a scenario's
expected outcome did not happen (reported honestly in the summary).
"""

from __future__ import annotations

import datetime as dt
import os
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from verdict_demo import config, doctor, envfile, records, services, sh, ui
from verdict_demo.config import Scenario
from verdict_demo.makeutil import StepError, make, run_logged
from verdict_demo.summary import ScenarioOutcome, StepTiming, write

EXIT_OK, EXIT_FAIL, EXIT_PARTIAL, EXIT_EXPECTATION = 0, 1, 3, 4
STEPS_TOTAL = 7
CLUSTER_UP_TIMEOUT_S = 45 * 60
STATUS_TIMEOUT_S = 5 * 60
AUTO_POLICY = "auto-approve-if-gate-passes"
INTERACTIVE_POLICY = "interactive"  # CONTRACT (Sid): pauses at each approval


@dataclass(frozen=True)
class Options:
    repo: Path
    fresh: bool = False
    interactive: bool = False
    only: tuple[str, ...] = ()
    verbose: bool = False

    @property
    def approval_policy(self) -> str:
        return INTERACTIVE_POLICY if self.interactive else AUTO_POLICY


class Demo:
    def __init__(self, opts: Options) -> None:
        self.opts = opts
        self.repo = opts.repo
        self.clock = ui.Clock()
        self.timings: list[StepTiming] = []
        self.outcomes: list[ScenarioOutcome] = []
        self.env: dict[str, str] = dict(os.environ)
        envfile.load_into(self.env, self.repo / ".env")
        self.env["VERDICT_APPROVAL_POLICY"] = opts.approval_policy
        self.log_dir = self.repo / config.DEMO_WORK_DIR / "logs"
        self.services_dir = self.repo / config.SERVICES_DIR
        self.available: frozenset = frozenset()
        self.aborted_at: str | None = None

    # -------------------------------------------------------------- step plumbing

    def step(self, number: str, name: str, body: Callable[[], tuple[str, str]]) -> str:
        ui.line(f"{self.clock.stamp()} {ui.bold(f'Step {number}/{STEPS_TOTAL}')} · {name}")
        started = time.monotonic()
        try:
            status, note = body()
        except StepError as exc:
            status, note = "fail", str(exc)
        seconds = time.monotonic() - started
        self.timings.append(
            StepTiming(number, name, status, seconds, note.splitlines()[0] if note else "")
        )
        ui.check_line(
            status, f"{name} ({ui.fmt_duration(seconds)})", note if status != "fail" else ""
        )
        if status == "fail":
            ui.line(ui.red("      " + note.replace("\n", "\n      ")))
        return status

    # -------------------------------------------------------------- steps 1-4

    def do_doctor(self) -> tuple[str, str]:
        report = doctor.run_checks(self.repo, self.env)
        doctor.print_report(report)
        self.available = report.available
        if report.failed:
            raise StepError("doctor found blocking problems (see above)")
        return ("warn" if report.warned else "ok"), ""

    def cluster_exists(self) -> bool:
        result = sh.run(("kind", "get", "clusters"), timeout=30)
        return result.ok and config.KIND_CLUSTER in result.out.split()

    def do_cluster_up(self) -> tuple[str, str]:
        if self.cluster_exists() and not self.opts.fresh:
            try:
                make("status", self.repo, self.log_dir, self.env, STATUS_TIMEOUT_S)
                return "skip", "cluster exists and status is green (FRESH=1 rebuilds it)"
            except StepError:
                ui.line(ui.dim("      cluster exists but status is not green; running cluster-up"))
        if self.opts.fresh and self.cluster_exists():
            make("cluster-down", self.repo, self.log_dir, self.env, 10 * 60, ("YES=1",))
        make(
            "cluster-up",
            self.repo,
            self.log_dir,
            self.env,
            CLUSTER_UP_TIMEOUT_S,
            verbose=self.opts.verbose,
        )
        return "ok", ""

    def do_services(self) -> tuple[str, str]:
        make("kubeconfigs", self.repo, self.log_dir, self.env, 5 * 60)
        notes = []
        for svc in config.SERVICES:
            if not svc.enabled or not svc.cmd:
                notes.append(f"{svc.name}: not configured yet ({svc.owner})")
                continue
            try:
                state = services.start(self.services_dir, svc, self.env)
            except RuntimeError as exc:
                raise StepError(str(exc)) from exc
            ui.line(ui.dim(f"      {svc.name}: {state}"))
        return ("warn" if notes else "ok"), "; ".join(notes)

    def do_status(self) -> tuple[str, str]:
        make("status", self.repo, self.log_dir, self.env, STATUS_TIMEOUT_S)
        return "ok", ""

    # -------------------------------------------------------------- step 5

    def selected_scenarios(self) -> list[Scenario]:
        if not self.opts.only:
            return [scenario for scenario in config.SCENARIOS if scenario.default]
        known = {s.id for s in config.SCENARIOS}
        unknown = sorted(set(self.opts.only) - known)
        if unknown:
            raise StepError(f"unknown scenario(s) {unknown}; known: {sorted(known)}")
        return [s for s in config.SCENARIOS if s.id in self.opts.only]

    def scenario_results_dir(self, scenario: Scenario) -> str:
        """A fresh results dir per scenario run: the runner refuses to reuse one."""
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        return f"{config.DEMO_RESULTS_DIR}/{scenario.id}-{stamp}"

    def scenario_cmd(self, scenario: Scenario, results_dir: str) -> list[str]:
        values = {
            "systems": ",".join(scenario.systems),
            "variant": scenario.variant,
            "results_dir": results_dir,
            "approval_policy": self.opts.approval_policy,
        }
        cmd = [part.format(**values) for part in config.EVAL_RUN_CMD]
        # The runner's default route needs this machine's eval API key file. Without it, fall
        # back to the Max-plan route when a `claude setup-token` token is exported.
        key_file = self.repo / ".secrets" / "anthropic-eval.key"
        if not key_file.is_file() and self.env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            cmd += ["--model-route", "plan"]
        return cmd

    def open_approval_page(self) -> None:
        urls = [s.ui_url for s in config.SERVICES if s.ui_url]
        for url in urls:
            ui.line(ui.dim(f"      opening approval page {url}"))
            webbrowser.open(url)
        if not urls:
            ui.line(
                ui.yellow(
                    "      INTERACTIVE=1 but no approval page URL is configured "
                    "(verdict_demo/config.py, Sid)"
                )
            )

    def run_scenario(self, scenario: Scenario) -> ScenarioOutcome:
        started = time.monotonic()
        missing = [need for need in scenario.needs if need not in self.available]
        if missing:
            return ScenarioOutcome(scenario, "skip", f"needs {', '.join(missing)}", (), 0.0)
        if scenario.variant in ("", "TBD"):
            return ScenarioOutcome(
                scenario,
                "fail",
                "variant id not set in verdict_demo/config.py (agree it with Sid and P2)",
                (),
                0.0,
            )
        results_dir = self.scenario_results_dir(scenario)
        results_file = self.repo / results_dir / config.EVAL_RESULTS_FILE
        before = records.count_lines(results_file)
        if self.opts.interactive:
            self.open_approval_page()
        try:
            run_logged(
                self.scenario_cmd(scenario, results_dir),
                self.log_dir / f"scenario-{scenario.id}.log",
                self.env,
                self.repo,
                None if self.opts.interactive else scenario.timeout_s,
                self.opts.verbose,
            )
            status, note = "ok", ""
        except StepError as exc:
            status, note = "fail", str(exc)
        run_root = self.repo / config.RUN_FOLDER_ROOT
        runs = tuple(
            records.load_run(line, run_root)
            for line in records.read_jsonl(results_file, skip=before)
        )
        return ScenarioOutcome(scenario, status, note, runs, time.monotonic() - started)

    def print_scenario(self, outcome: ScenarioOutcome) -> None:
        for run in outcome.runs:
            score = run.score
            ui.line(
                f"      {ui.bold(run.system):<10} cause={score.get('top_cause', '—')} "
                f"fixed&verified={score.get('fixed_and_verified', '—')} "
                f"tokens={records.metric(score, 'frontier_tokens')} "
                f"cost=${records.metric(score, 'total_cost_usd') or 0:.4f} "
                f"run={run.folder}"
            )
        for system, label, status, observed in outcome.expectation_results():
            ui.check_line(status, f"{system}: {label}", observed)

    def do_scenarios(self) -> tuple[str, str]:
        scenarios = self.selected_scenarios()
        for index, scenario in enumerate(scenarios, start=1):
            ui.line(f"{self.clock.stamp()}   5.{index} {scenario.title}")
            outcome = self.run_scenario(scenario)
            self.outcomes.append(outcome)
            self.timings.append(
                StepTiming(
                    f"5.{index}",
                    scenario.id,
                    outcome.status,
                    outcome.seconds,
                    outcome.note.split("\n")[0],
                )
            )
            if outcome.status == "fail" and not outcome.runs:
                ui.check_line("fail", scenario.id, outcome.note.split("\n")[0])
            elif outcome.status == "skip":
                ui.check_line("skip", scenario.id, outcome.note)
            self.print_scenario(outcome)
        failed = [o.scenario.id for o in self.outcomes if o.status == "fail"]
        skipped = [o.scenario.id for o in self.outcomes if o.status == "skip"]
        if failed:
            raise StepError(f"scenario(s) failed to run: {', '.join(failed)}")
        return ("warn" if skipped else "ok"), (f"skipped: {', '.join(skipped)}" if skipped else "")

    # -------------------------------------------------------------- steps 6-7

    def not_run_outcomes(self) -> list[ScenarioOutcome]:
        """Selected scenarios the demo never reached, so the summary lists them as not run."""
        if self.aborted_at is None:
            return []
        try:
            selected = self.selected_scenarios()
        except StepError:
            selected = [scenario for scenario in config.SCENARIOS if scenario.default]
        done = {o.scenario.id for o in self.outcomes}
        note = f"demo stopped at step {self.aborted_at}"
        return [ScenarioOutcome(s, "skip", note, (), 0.0) for s in selected if s.id not in done]

    def do_summary(self) -> tuple[str, str]:
        meta = {
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "git_sha": sh.run(
                ("git", "rev-parse", "--short", "HEAD"), cwd=str(self.repo)
            ).out.strip(),
            "approval_policy": self.opts.approval_policy,
            "total_seconds": self.clock.elapsed(),
            "fresh": self.opts.fresh,
            "aborted_at": self.aborted_at,
        }
        outcomes = [*self.outcomes, *self.not_run_outcomes()]
        path = write(self.repo / config.DEMO_SUMMARY_DIR, outcomes, self.timings, meta)
        return "ok", str(path.relative_to(self.repo))

    def do_stop_services(self) -> tuple[str, str]:
        states = [f"{s.name}: {services.stop(self.services_dir, s.name)}" for s in config.SERVICES]
        return "ok", "; ".join(states) + " (cluster left up; `make demo-down` removes it)"

    # -------------------------------------------------------------- orchestration

    def run(self) -> int:
        pipeline = [
            ("1", "doctor", self.do_doctor),
            ("2", "cluster-up", self.do_cluster_up),
            ("3", "kubeconfigs + background services", self.do_services),
            ("4", "status all green", self.do_status),
            ("5", "demo scenarios", self.do_scenarios),
        ]
        try:
            for number, name, body in pipeline:
                if self.step(number, name, body) == "fail":
                    self.aborted_at = number
                    break
        except KeyboardInterrupt:
            self.aborted_at = "interrupted"
            ui.line(ui.yellow("\ninterrupted; cleaning up"))
        finally:
            self.step("6", "write results/demo/summary.md", self.do_summary)
            self.step("7", "stop background services", self.do_stop_services)
        return self.exit_code(self.aborted_at)

    def exit_code(self, aborted_at: str | None) -> int:
        ui.line(f"{self.clock.stamp()} total {ui.fmt_duration(self.clock.elapsed())}")
        if aborted_at is not None:
            ui.line(ui.red(f"{ui.FAIL} demo stopped at step {aborted_at}"))
            return EXIT_FAIL
        if not all(o.expectations_met for o in self.outcomes if o.status == "ok"):
            ui.line(
                ui.yellow(
                    f"{ui.WARN} demo ran, but some scenarios did not show what they "
                    "should (see results/demo/summary.md)"
                )
            )
            return EXIT_EXPECTATION
        if any(o.status == "skip" for o in self.outcomes):
            ui.line(ui.yellow(f"{ui.WARN} demo ran, with scenarios skipped for missing API keys"))
            return EXIT_PARTIAL
        ui.line(ui.green(f"{ui.OK} demo complete: results/demo/summary.md"))
        return EXIT_OK


def main(opts: Options) -> int:
    return Demo(opts).run()
