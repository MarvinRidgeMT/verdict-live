"""Run orchestration (Part A): plan, run one system x variant x repeat at a time, score, record.

Private files: results/<dir>/raw/manifest.jsonl (run -> system/variant/repeat) and
raw/runs.jsonl (one scored row per attempt). Run folders under runs/ are opaque.
"""

from __future__ import annotations

import json
import random
import signal
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from verdict_eval import _compat
from verdict_eval.budget import run_cost_usd
from verdict_eval.claude_route import selected_route
from verdict_eval.config import ConfigError
from verdict_eval.models import (
    EXCLUDED_STATUSES,
    EXIT_INFRA,
    RERUNNABLE,
    SUT_INFRA,
    USAGE_LIMIT,
    PlannedRun,
    SutResult,
    SutSetupError,
    Variant,
    VerifyOutcome,
)
from verdict_eval.platform import Platform
from verdict_eval.score import (
    ScoreInput,
    changed_resources,
    normalize_answer,
    runlog_cost,
    score_run,
)
from verdict_eval.sut import Sut, SutContext, make_sut

FRONTIER = {"verdict", "verdict_sie_off", "baseline", "holmes"}


@dataclass(frozen=True)
class Shard:
    """One machine's part of a shard plan (shards.py)."""

    machine: str
    variant_ids: frozenset[str]
    sha256: str


INCIDENT_SLACK_S = 60  # an incident must start after injection, give or take clock skew
STUBS = {"stub_random", "stub_oracle"}


def plan_runs(variants: list[Variant], systems: list[str], n: int, seed: int) -> list[PlannedRun]:
    """Seeded order. Each (variant, repeat) block holds every system back to back in shuffled
    order, so paired runs share cluster conditions; blocks are shuffled so time of day can't
    favour a family or a system."""
    rng = random.Random(seed)
    blocks = []
    for v in variants:
        for r in range(1, n + 1):
            order = list(systems)
            rng.shuffle(order)
            blocks.append([(v, r, s) for s in order])
    rng.shuffle(blocks)
    plan = []
    for v, r, s in (item for block in blocks for item in block):
        plan.append(
            PlannedRun(
                run_id=_compat.new_id("run"),
                system=s,
                variant_id=v.id,
                family=v.family,
                split=v.split,
                repeat=r,
                order=len(plan),
            )
        )
    return plan


class Runner:
    def __init__(
        self,
        cfg: dict[str, Any],
        platform: Platform,
        results_dir: Path,
        runs_dir: Path,
        sut_factory: Callable[[str], Sut] = make_sut,
        log: Callable[[str], None] = print,
        max_usd: float | None = None,
        check_prices: bool = True,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = cfg
        self.platform = platform
        self.results_dir = Path(results_dir)
        self.runs_dir = Path(runs_dir)
        self.raw = self.results_dir / "raw"
        self.sut_factory = sut_factory
        self.log = log
        self.max_usd = float(max_usd if max_usd is not None else cfg["eval"]["max_usd"])
        self.check_prices = check_prices  # False only for dry runs, which spend nothing
        self._variants: dict[str, Variant] = {}
        # Real time for usage-limit back-off (limits reset on the wall clock, not the
        # platform's); injectable for tests.
        self.wall_clock = wall_clock
        self.sleep = sleep
        self._limit_streak = 0
        self.machine: str | None = None  # set by load_or_create_plan for a shard run
        self.machine: str | None = None

    # ------------------------------------------------------------------ plan / resume
    @property
    def manifest_path(self) -> Path:
        return self.raw / "manifest.jsonl"

    @property
    def rows_path(self) -> Path:
        return self.raw / "runs.jsonl"

    def load_or_create_plan(
        self,
        variants: list[Variant],
        systems: list[str],
        n: int,
        seed: int,
        resume: bool,
        shard: Shard | None = None,
    ) -> list[PlannedRun]:
        """The seeded plan over all `variants`. With a shard, the same plan filtered to that
        machine's variants: the pre-registered order, with each run's full-plan `order`."""
        self._variants = {v.id: v for v in variants}
        self.machine = shard.machine if shard else None
        params = {
            "model_route": selected_route(self.cfg),
            "systems": sorted(systems),
            "n": n,
            "seed": seed,
            "variants": sorted(v.id for v in variants),
            "shard": None if shard is None else {"machine": shard.machine, "sha256": shard.sha256},
        }
        plan_file = self.raw / "plan.json"
        if resume and self.manifest_path.exists():
            stored = json.loads(plan_file.read_text()) if plan_file.exists() else params
            if stored != params:
                diff = sorted(k for k in params if stored.get(k) != params[k])
                raise ValueError(
                    f"--resume with different {diff} than the stored plan "
                    f"({plan_file}); use the original arguments or a new results dir"
                )
            plan = [
                PlannedRun(**{k: row[k] for k in PlannedRun.__dataclass_fields__})
                for row in _compat.read_jsonl(self.manifest_path)
                if row.get("attempt", 1) == 1
            ]
            self.log(f"resuming plan of {len(plan)} runs from {self.manifest_path}")
            return plan
        if self.manifest_path.exists():
            raise FileExistsError(
                f"{self.manifest_path} exists; pass --resume or a new results dir"
            )
        plan = plan_runs(variants, systems, n, seed)
        if shard is not None:
            plan = [pr for pr in plan if pr.variant_id in shard.variant_ids]
        self.raw.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(json.dumps(params, indent=2))
        for pr in plan:
            _compat.append_jsonl(self.manifest_path, {**asdict(pr), "seed": seed})
        return plan

    def _attempts(self) -> dict[tuple[str, str, int], list[dict[str, Any]]]:
        out: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        for row in _compat.read_jsonl(self.rows_path):
            out.setdefault((row["system"], row["variant_id"], row["repeat"]), []).append(row)
        return out

    def _pending(self, pr: PlannedRun, attempts: dict) -> PlannedRun | None:
        rows = attempts.get((pr.system, pr.variant_id, pr.repeat), [])
        if any(r["status"] not in RERUNNABLE for r in rows):
            return None
        # Usage limits have their own cap: they say nothing about the cluster or the system.
        limited = sum(r.get("infra_reason") == USAGE_LIMIT for r in rows)
        if len(rows) - limited > int(self.cfg["eval"]["infra_error_reruns"]):
            return None
        if limited > int(self._limits()["max_reruns"]):
            return None
        latest = max((pr, *self._manifest_reruns(pr)), key=lambda x: x.attempt)
        if not rows and not (self.runs_dir / latest.run_id).exists():
            return latest
        if (
            rows
            and rows[-1]["run_id"] != latest.run_id
            and not (self.runs_dir / latest.run_id).exists()
        ):
            return latest  # a rerun already planned but never started
        # Either a rerun after an infra error, or an attempt that died without a row
        # (hard crash): never reuse a run folder, its run log would be counted twice.
        reason = "rerun_of" if rows else "abandoned"
        rerun = replace(pr, run_id=_compat.new_id("run"), attempt=latest.attempt + 1)
        _compat.append_jsonl(self.manifest_path, {**asdict(rerun), reason: latest.run_id})
        return rerun

    def _manifest_reruns(self, pr: PlannedRun) -> list[PlannedRun]:
        out = []
        for m in _compat.read_jsonl(self.manifest_path):
            if (m["system"], m["variant_id"], m["repeat"]) == (
                pr.system,
                pr.variant_id,
                pr.repeat,
            ) and m["attempt"] > 1:
                out.append(PlannedRun(**{k: m[k] for k in PlannedRun.__dataclass_fields__}))
        return out

    # ------------------------------------------------------------------ cost guard
    def spent_usd(self) -> float:
        """Frontier spend from every run log of every planned attempt, including runs that
        were interrupted or ended in an infra error (they were paid for too)."""
        total = 0.0
        seen = set()
        for m in _compat.read_jsonl(self.manifest_path):
            if m["run_id"] in seen or m["system"] not in FRONTIER:
                continue
            seen.add(m["run_id"])
            lines, _ = _compat.read_jsonl_tolerant(self.runs_dir / m["run_id"] / "runlog.jsonl")
            if lines:
                total += runlog_cost(self.cfg, lines)["frontier_cost_usd"]
        return total

    def next_cost_estimate(self, system: str) -> float:
        if system not in FRONTIER or not self.check_prices:
            return 0.0
        past = [
            float(r.get("frontier_cost_usd") or 0)
            for r in _compat.read_jsonl(self.rows_path)
            if r["system"] == system and r.get("scored")
        ]
        mean_past = sum(past) / len(past) if past else 0.0
        return max(run_cost_usd(self.cfg, system), mean_past)

    # ------------------------------------------------------------------ main loop
    def _limits(self) -> dict[str, Any]:
        return (self.cfg.get("model_route") or {}).get("usage_limit") or {
            "backoff_s": [600, 1200, 2400, 3600],
            "max_wait_s": 18000,
            "max_reruns": 6,
        }

    def backoff_s(self, row: dict[str, Any]) -> float:
        """How long to wait after a usage-limited run: until the reset time the CLI reported
        (plus a minute), else the next step of the back-off schedule. Never longer than
        max_wait_s (one 5-hour window by default)."""
        lim = self._limits()
        steps = [float(x) for x in lim["backoff_s"]]
        wait = steps[min(self._limit_streak, len(steps) - 1)]
        retry_at = row.get("retry_at")
        if retry_at:
            wait = max(60.0, float(retry_at) - self.wall_clock() + 60.0)
        return min(wait, float(lim["max_wait_s"]))

    def run(self, plan: list[PlannedRun]) -> list[dict[str, Any]]:
        """First attempts in plan order, then later passes for re-runs: infra errors (at most
        eval.infra_error_reruns each) and runs stopped by a usage limit (re-run after a
        back-off, at most model_route.usage_limit.max_reruns each, never scored). Every
        attempt goes through the cost guard. ConfigError (e.g. a missing price) aborts."""
        if self.check_prices and any(pr.system in FRONTIER for pr in plan):
            for s in {pr.system for pr in plan} & FRONTIER:
                run_cost_usd(self.cfg, s)  # fail loudly now if a price is missing
        if self.sut_factory is make_sut and any(pr.system == "holmes" for pr in plan):
            from verdict_eval.baselines.holmes.adapter import preflight

            preflight(self.cfg)  # Docker, image, key, kind network: before any run, not mid-eval
        done: list[dict[str, Any]] = []
        max_passes = 1 + int(self.cfg["eval"]["infra_error_reruns"])
        max_passes += int(self._limits()["max_reruns"])
        for _pass in range(max_passes):
            progressed = False
            for pr in plan:
                todo = self._pending(pr, self._attempts())
                if todo is None:
                    continue
                spent, est = self.spent_usd(), self.next_cost_estimate(todo.system)
                if spent + est > self.max_usd:
                    self.log(
                        f"cost guard: spent ${spent:.2f} + next ~${est:.2f} (API list-price "
                        f"equivalent) would cross MAX_USD=${self.max_usd:.2f}; stopping gracefully"
                    )
                    return done
                try:
                    row = self.run_one(todo)
                    self._after_limit(row)
                except KeyboardInterrupt:
                    self.log("interrupted: current run was cleaned up; re-run with --resume")
                    return done
                done.append(row)
                progressed = True
                if len(done) % 10 == 0:
                    self.log(
                        f"[{len(done)} runs] frontier spend so far ${self.spent_usd():.2f} "
                        "(API list-price equivalent)"
                    )
            if not progressed:
                break
        return done

    def _after_limit(self, row: dict[str, Any]) -> None:
        """Back off after a usage limit; the run itself is re-run in a later pass."""
        if row.get("infra_reason") != USAGE_LIMIT:
            self._limit_streak = 0
            return
        wait = self.backoff_s(row)
        self._limit_streak += 1
        self.log(
            f"usage limit hit ({row.get('error') or 'no detail'}); not scored, will re-run "
            f"later. Backing off {wait / 60:.0f} min"
        )
        self.sleep(wait)

    def run_one(self, pr: PlannedRun) -> dict[str, Any]:
        p, ev = self.platform, self.cfg["eval"]
        run_dir = self.runs_dir / pr.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        t_start = p.now()
        row: dict[str, Any] = {
            **asdict(pr),
            "approval_policy": ev["approval_policy"],
            "model_route": selected_route(self.cfg),
            "machine": self.machine,
            "sie": pr.system != "verdict_sie_off",
            "platform": p.name,
        }
        score: dict[str, Any] = {}
        interrupted = False
        with p.lock():
            try:
                score = self._execute(pr, run_dir, row)
            except KeyboardInterrupt:
                interrupted = True
            except ConfigError:
                raise  # e.g. an unpriced model: stop the whole eval, never skip runs silently
            except Exception as exc:
                # Before the system ran: a platform failure (excluded, re-run once).
                # After it ran: a harness bug (excluded, reported, not re-run).
                # A system that never got to work (SutSetupError) is an infra error too.
                started = row.get("sut_started") and not isinstance(exc, SutSetupError)
                row["status"] = "harness_error" if started else "infra_error"
                row["error"] = f"{type(exc).__name__}: {exc}"
                (run_dir / "error.txt").write_text(traceback.format_exc())
            finally:
                self._cleanup(pr, row)
        if interrupted:
            raise KeyboardInterrupt
        row.update(score)
        row["status"] = row.get("status", "ok")
        row["scored"] = row["status"] not in EXCLUDED_STATUSES
        row["started"] = _compat.iso_from_epoch(t_start)
        row["ended"] = _compat.iso_from_epoch(p.now())
        private = ("variant_id", "family", "split", "system")
        (run_dir / "score.json").write_text(
            json.dumps({k: v for k, v in row.items() if k not in private}, indent=2, default=str)
        )
        _compat.append_jsonl(self.rows_path, row)
        self.log(f"{pr.order:4d} {pr.run_id} {row['status']:<13} {pr.system}")
        return row

    def _cleanup(self, pr: PlannedRun, row: dict[str, Any]) -> None:
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)  # finish cleanup even on Ctrl-C
        try:
            self.platform.clear(pr.run_id)
        except Exception as exc:
            row["cleanup_error"] = f"{type(exc).__name__}: {exc}"
            self.log(f"cleanup failed for {pr.run_id}: {exc}")
        finally:
            signal.signal(signal.SIGINT, old)

    def _execute(self, pr: PlannedRun, run_dir: Path, row: dict[str, Any]) -> dict[str, Any]:
        p, ev = self.platform, self.cfg["eval"]
        if hasattr(p, "prepare"):
            p.prepare(pr.variant_id)  # fixture-only hook
        if not p.reset(pr.run_id):
            row.update(status="infra_error", error="cluster not healthy after reset attempts")
            return {}
        # The injector may pick the target at random, so snapshot every patchable object first
        # and resolve ground truth for this run after injection.
        clean_all = p.capture_namespace()
        p.snapshot(pr.run_id, run_dir / "snapshot.json")
        cursor = p.incident_cursor()
        t_inject = p.inject(pr.variant_id, pr.run_id)
        row["t_inject"] = _compat.iso_from_epoch(t_inject)
        gt = p.run_ground_truth(pr.variant_id, pr.run_id)
        targets = list(gt.targets)
        clean = {t: clean_all.get(t) for t in targets}
        poller = p.make_poller(gt.verify_contracts, targets, float(ev["poll_interval_s"]))
        poller.start()
        try:
            return self._incident_and_sut(
                pr, run_dir, row, gt, targets, clean, t_inject, cursor, poller
            )
        finally:
            poller.stop()  # idempotent; never leave a poller thread behind

    def _incident_and_sut(
        self,
        pr: PlannedRun,
        run_dir: Path,
        row: dict[str, Any],
        gt: Any,
        targets: list[str],
        clean: dict[str, Any],
        t_inject: float,
        cursor: Any,
        poller: Any,
    ) -> dict[str, Any]:
        p, ev = self.platform, self.cfg["eval"]
        wait_s = self._alert_timeout(pr) + float(ev["incident_grace_s"])
        inc = p.wait_for_incident(cursor, wait_s, not_before=t_inject - INCIDENT_SLACK_S)
        if inc is None:
            row.update(status="no_incident", error="no incident.json after time-to-alert + grace")
            return {}
        incident_id, incident_path = inc
        row["incident_id"] = incident_id
        pre = p.capture(targets)
        pre_all = p.capture_namespace()
        sut = self.sut_factory(pr.system)
        ctx = self._context(pr, sut, run_dir, incident_id, incident_path, gt, clean)
        row["sut_started"] = True  # scored from here on, unless a usage limit stops it
        t_sut0 = p.now()
        result = self._run_sut(sut, ctx, run_dir)
        t_sut1 = p.now()
        if result.infra_reason:
            # A usage/rate limit or the MCP server down: not the system's doing. Excluded,
            # re-run later; the tokens it used still count toward MAX_USD.
            row.update(
                status="infra_error",
                infra_reason=result.infra_reason,
                retry_at=result.retry_at,
                error=result.error,
                wall_time_s=t_sut1 - t_sut0,
            )
            return {}
        warnings: list[str] = []
        post = self._guard("capture after run", lambda: p.capture(targets), {}, warnings)
        post_all = self._guard("namespace capture after run", p.capture_namespace, None, warnings)
        if result.exit_code == EXIT_INFRA:
            if _untouched(ctx.runlog_path, pre_all, post_all):
                row.update(
                    status="infra_error",
                    infra_reason=SUT_INFRA,
                    error=result.error or f"exit code {EXIT_INFRA} (agent infra error)",
                    wall_time_s=t_sut1 - t_sut0,
                )
                return {}
            warnings.append(
                f"exit code {EXIT_INFRA} (agent infra error) after a model call or a change: "
                "scored as sut_crash"
            )
        verify = self._guard(
            "verify",
            lambda: self._verify_all(gt, incident_id, targets),
            VerifyOutcome(
                passed=False, raw_pass=False, checks=({"name": "verify_error", "pass": False},)
            ),
            warnings,
        )
        timeline = poller.stop()
        status = "timeout" if result.timed_out else ("sut_crash" if result.crashed else "ok")
        row.update(status=status, error=result.error)
        audit = p.audit_events(t_sut0 - 1, t_sut1 + 5)  # unreadable audit log: harness_error
        runlog, problems = _compat.read_jsonl_tolerant(ctx.runlog_path)
        warnings += problems + route_warnings(runlog, selected_route(self.cfg))
        self._write_artifacts(run_dir, audit, verify, timeline)
        return score_run(
            ScoreInput(
                system=pr.system,
                gt=gt,
                answer=normalize_answer(pr.system, result.verdict),
                verify=verify,
                timeline=timeline,
                t_inject=t_inject,
                states={
                    "clean": clean,
                    "pre": pre,
                    "post": post,
                    "pre_all": pre_all,
                    "post_all": post_all,
                },
                audit_events=audit,
                users=self._users(sut),
                incident_namespaces=_incident_namespaces(incident_path),
                runlog=runlog,
                status=status,
                wall_time_s=t_sut1 - t_sut0,
                cfg=self.cfg,
                warnings=tuple(warnings),
            )
        )

    def _guard(self, what: str, fn: Any, default: Any, warnings: list[str]) -> Any:
        """A platform step after the system ran: on failure, score with a safe default (the
        system gets no credit) and record why, instead of turning the run into infra_error."""
        try:
            return fn()
        except ConfigError:
            raise
        except Exception as exc:
            warnings.append(f"{what} failed: {type(exc).__name__}: {exc}"[:300])
            return default

    def _context(
        self,
        pr: PlannedRun,
        sut: Sut,
        run_dir: Path,
        incident_id: str,
        incident_path: Path,
        gt: Any,
        clean: dict[str, Any],
    ) -> SutContext:
        oracle = pr.system == "stub_oracle"
        return SutContext(
            system=pr.system,
            run_id=pr.run_id,
            incident_id=incident_id,
            incident_path=incident_path,
            run_dir=run_dir,
            platform=self.platform,
            cfg=self.cfg,
            sie=pr.system != "verdict_sie_off",
            oracle_gt=gt if oracle else None,
            oracle_clean=clean if oracle else None,
        )

    def _run_sut(self, sut: Sut, ctx: SutContext, run_dir: Path) -> SutResult:
        t0 = self.platform.now()
        try:
            return sut.run(ctx)
        except (PermissionError, ConfigError, SutSetupError):
            # Stub misuse or a route/auth/price problem stops the eval;
            # SutSetupError becomes infra_error in run_one.
            raise
        except Exception as exc:  # a crashing system is scored as sut_crash, not infra_error
            (run_dir / "sut_error.txt").write_text(traceback.format_exc())
            return SutResult(
                None, False, t0, self.platform.now(), None, f"{type(exc).__name__}: {exc}"
            )

    def _verify_all(self, gt: Any, incident_id: str, targets: list[str]) -> VerifyOutcome:
        """Our own verify, once per contract in ground truth (two-fault variants have two)."""
        ev = self.cfg["eval"]
        outcomes = [
            self.platform.verify(
                c,
                incident_id,
                targets,
                float(ev["verify_window_s"]),
                float(ev["verify_timeout_s"]),
                tuple(ev["score_exclude_checks"]),
            )
            for c in gt.verify_contracts
        ]
        if len(outcomes) == 1:
            return outcomes[0]
        checks = tuple(
            {**ch, "name": f"{c}:{ch.get('name')}"}
            for c, o in zip(gt.verify_contracts, outcomes, strict=True)
            for ch in o.checks
        )
        return VerifyOutcome(
            passed=all(o.passed for o in outcomes),
            raw_pass=all(o.raw_pass for o in outcomes),
            checks=checks,
            excluded=outcomes[0].excluded,
        )

    def _users(self, sut: Sut) -> list[str]:
        return self.cfg["systems"].get(sut.account, {}).get("service_accounts") or [
            f"system:serviceaccount:boutique:{sut.account}-patcher"
        ]

    @staticmethod
    def _write_artifacts(
        run_dir: Path,
        audit: list[dict[str, Any]],
        verify: VerifyOutcome,
        timeline: list[tuple[float, bool]],
    ) -> None:
        (run_dir / "audit_slice.jsonl").write_text("".join(json.dumps(e) + "\n" for e in audit))
        _write_json(
            run_dir / "verify_eval.json",
            {
                "passed": verify.passed,
                "raw_pass": verify.raw_pass,
                "excluded": verify.excluded,
                "checks": list(verify.checks),
            },
        )
        _write_json(run_dir / "timeline.json", timeline)

    def _alert_timeout(self, pr: PlannedRun) -> float:
        v = self._variants.get(pr.variant_id)
        if v and v.spec.get("time_to_alert_s"):
            return float(v.spec["time_to_alert_s"])
        t = self.cfg["timing"]["time_to_alert_s"]
        return float(t.get(pr.family, t["default"]))


def _untouched(runlog_path: Path, pre_all: Any, post_all: Any) -> bool:
    """True if the run made no frontier model call and changed nothing in the namespace, so
    an agent-reported infra error (exit 3) can be excluded without letting it dodge a run."""
    if post_all is None:
        return False  # couldn't check: don't trust the self-report
    lines, _ = _compat.read_jsonl_tolerant(runlog_path)
    called = any(x.get("model") and str(x.get("component")) == "tier1" for x in lines)
    return not called and not changed_resources(pre_all, post_all)


def route_warnings(runlog: list[dict[str, Any]], route: str) -> list[str]:
    """Frontier calls must say which route they took (extra.route); a missing or different
    route means the two systems may not have been run the same way."""
    seen = {
        str((line.get("extra") or {}).get("route"))
        for line in runlog
        if line.get("model") and str(line.get("component")) in ("tier1", "baseline")
    }
    bad = sorted(seen - {route})
    return (
        [f"model route mismatch: frontier calls logged route {bad}, eval route {route!r}"]
        if bad
        else []
    )


def _incident_namespaces(path: Path) -> list[str]:
    try:
        inc = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return ["boutique"]
    ns = {a.get("labels", {}).get("namespace") for a in inc.get("alerts", [])}
    ns |= {p.get("namespace") for p in inc.get("pods", [])}
    return sorted(n for n in ns if n) or ["boutique"]


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, indent=2, default=str))


def check_systems(systems: list[str], results_dir: Path, oracle_dir: Path) -> None:
    """stub_oracle never shares a results folder with real systems."""
    if "stub_oracle" in systems:
        if set(systems) - STUBS:
            raise ValueError("stub_oracle cannot run alongside real systems")
        if Path(results_dir).resolve() != Path(oracle_dir).resolve():
            raise ValueError(f"stub_oracle results must go to {oracle_dir}")


def die(msg: str) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(2)


__all__ = ["ConfigError", "Runner", "check_systems", "plan_runs"]
