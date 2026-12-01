"""Run orchestration (Part A): plan, run one system x variant x repeat at a time, score, record.

Private files: results/<dir>/raw/manifest.jsonl (run -> system/variant/repeat) and
raw/runs.jsonl (one scored row per attempt). Run folders under runs/ are opaque.
"""

from __future__ import annotations

import json
import random
import signal
import sys
import traceback
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from verdict_eval import _compat
from verdict_eval.budget import run_cost_usd
from verdict_eval.config import ConfigError
from verdict_eval.models import PlannedRun, SutResult, Variant, VerifyOutcome
from verdict_eval.platform import Platform
from verdict_eval.score import ScoreInput, normalize_answer, score_run
from verdict_eval.sut import Sut, SutContext, make_sut

FRONTIER = {"verdict", "verdict_sie_off", "baseline"}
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

    # ------------------------------------------------------------------ plan / resume
    @property
    def manifest_path(self) -> Path:
        return self.raw / "manifest.jsonl"

    @property
    def rows_path(self) -> Path:
        return self.raw / "runs.jsonl"

    def load_or_create_plan(
        self, variants: list[Variant], systems: list[str], n: int, seed: int, resume: bool
    ) -> list[PlannedRun]:
        self._variants = {v.id: v for v in variants}
        if resume and self.manifest_path.exists():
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
        if any(r["status"] != "infra_error" for r in rows):
            return None
        if len(rows) > int(self.cfg["eval"]["infra_error_reruns"]):
            return None
        if not rows:
            return pr
        rerun = replace(pr, run_id=_compat.new_id("run"), attempt=len(rows) + 1)
        _compat.append_jsonl(self.manifest_path, {**asdict(rerun), "rerun_of": rows[-1]["run_id"]})
        return rerun

    # ------------------------------------------------------------------ cost guard
    def spent_usd(self) -> float:
        return sum(
            float(r.get("frontier_cost_usd") or 0) for r in _compat.read_jsonl(self.rows_path)
        )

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
    def run(self, plan: list[PlannedRun]) -> list[dict[str, Any]]:
        if self.check_prices and any(pr.system in FRONTIER for pr in plan):
            for s in {pr.system for pr in plan} & FRONTIER:
                run_cost_usd(self.cfg, s)  # fail loudly now if a price is missing
        done: list[dict[str, Any]] = []
        for pr in plan:
            todo = self._pending(pr, self._attempts())
            if todo is None:
                continue
            spent, est = self.spent_usd(), self.next_cost_estimate(todo.system)
            if spent + est > self.max_usd:
                self.log(
                    f"cost guard: spent ${spent:.2f} + next ~${est:.2f} would cross "
                    f"MAX_USD=${self.max_usd:.2f}; stopping gracefully"
                )
                break
            try:
                row = self.run_one(todo)
            except KeyboardInterrupt:
                self.log("interrupted: current run was cleaned up; re-run with --resume")
                break
            done.append(row)
            if len(done) % 10 == 0:
                self.log(f"[{len(done)} runs] frontier spend so far ${self.spent_usd():.2f}")
            # a rerun for infra errors happens on the next pass through the plan
            if row["status"] == "infra_error":
                retry = self._pending(pr, self._attempts())
                if retry is not None:
                    done.append(self.run_one(retry))
        return done

    def run_one(self, pr: PlannedRun) -> dict[str, Any]:
        p, ev = self.platform, self.cfg["eval"]
        run_dir = self.runs_dir / pr.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        t_start = p.now()
        row: dict[str, Any] = {
            **asdict(pr),
            "approval_policy": ev["approval_policy"],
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
            except Exception as exc:  # platform/harness failure: infra_error, reported
                row["status"] = "infra_error"
                row["error"] = f"{type(exc).__name__}: {exc}"
                (run_dir / "error.txt").write_text(traceback.format_exc())
            finally:
                self._cleanup(pr, row)
        if interrupted:
            raise KeyboardInterrupt
        row.update(score)
        row["status"] = row.get("status", "ok")
        row["scored"] = row["status"] not in ("infra_error", "no_incident")
        row["started"] = _compat.iso_from_epoch(t_start)
        row["ended"] = _compat.iso_from_epoch(p.now())
        (run_dir / "score.json").write_text(
            json.dumps(
                {
                    k: v
                    for k, v in row.items()
                    if k not in ("variant_id", "family", "split", "system")
                },
                indent=2,
                default=str,
            )
        )
        _compat.append_jsonl(self.rows_path, row)
        self.log(f"{pr.order:4d} {pr.run_id} {row['status']:<11} {pr.system}")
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
        inc = p.wait_for_incident(cursor, self._alert_timeout(pr) + float(ev["incident_grace_s"]))
        if inc is None:
            poller.stop()
            row.update(status="no_incident", error="no incident.json after time-to-alert + grace")
            return {}
        incident_id, incident_path = inc
        row["incident_id"] = incident_id
        pre = p.capture(targets)
        sut = self.sut_factory(pr.system)
        ctx = self._context(pr, sut, run_dir, incident_id, incident_path, gt, clean)
        t_sut0 = p.now()
        result = self._run_sut(sut, ctx, run_dir)
        t_sut1 = p.now()
        post = p.capture(targets)
        verify = self._verify_all(gt, incident_id, targets)
        timeline = poller.stop()
        status = "timeout" if result.timed_out else ("sut_crash" if result.crashed else "ok")
        row.update(status=status, error=result.error)
        audit = p.audit_events(t_sut0 - 1, t_sut1 + 5)
        self._write_artifacts(run_dir, audit, verify, timeline)
        return score_run(
            ScoreInput(
                system=pr.system,
                gt=gt,
                answer=normalize_answer(pr.system, result.verdict),
                verify=verify,
                timeline=timeline,
                t_inject=t_inject,
                states={"clean": clean, "pre": pre, "post": post},
                audit_events=audit,
                users=self._users(sut),
                incident_namespaces=_incident_namespaces(incident_path),
                runlog=_compat.read_jsonl(ctx.runlog_path),
                status=status,
                wall_time_s=t_sut1 - t_sut0,
                cfg=self.cfg,
            )
        )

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
        except PermissionError:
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
