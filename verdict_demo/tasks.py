"""`make results`, `make eval-full` and `make demo-down`."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from verdict_demo import config, services, sh, ui
from verdict_demo.makeutil import StepError, make

# Variables that would let `make results` reach a cluster or an API. Unset on purpose, so a
# successful run proves the numbers come from the published raw data alone.
OFFLINE_UNSET = (*config.SECRET_ENV_VARS, "KUBECONFIG")


def offline_env(base: Mapping[str, str]) -> dict[str, str]:
    env = {k: v for k, v in base.items() if k not in OFFLINE_UNSET}
    env["KUBECONFIG"] = "/dev/null"  # any kubectl call fails instead of using ~/.kube/config
    env["VERDICT_OFFLINE"] = "1"
    return env


def _run(cmd: Sequence[str], repo: Path, env: Mapping[str, str]) -> int:
    ui.line(ui.dim("$ " + " ".join(cmd)))
    try:
        return subprocess.call(list(cmd), cwd=str(repo), env=dict(env))  # noqa: S603
    except FileNotFoundError:
        ui.line(ui.red(f"{ui.FAIL} `{cmd[0]}` not found; run `make doctor`"))
        return 1


def _changed_files(repo: Path, files: Sequence[str]) -> Sequence[str]:
    result = sh.run(("git", "-C", str(repo), "status", "--porcelain", "--", *files), timeout=30)
    return [line[3:] for line in result.out.splitlines() if line.strip()]


def _plan(env: Mapping[str, str]) -> config.ResultsPlan | None:
    try:
        return config.results_plan(env.get(config.HELDOUT_SET_ENV))
    except ValueError as exc:
        ui.line(ui.red(f"{ui.FAIL} {exc}"))
        return None


def results(repo: Path, check: bool) -> int:
    plan = _plan(os.environ)
    if plan is None:
        return 2
    raw = repo / plan.raw_dir
    if not raw.is_dir() or not any(raw.iterdir()):
        ui.line(
            ui.red(
                f"{ui.FAIL} {plan.raw_dir}/ is missing or empty. It is published "
                "with the final results; pull the latest main."
            )
        )
        return 1
    code = _run(plan.report_cmd, repo, offline_env(os.environ))
    if code != 0:
        ui.line(ui.red(f"{ui.FAIL} report command failed (exit {code})"))
        return code
    if plan.compare_cmd:
        code = _run(plan.compare_cmd, repo, offline_env(os.environ))
        if code != 0:
            ui.line(ui.red(f"{ui.FAIL} comparison command failed (exit {code})"))
            return code
    if not check:
        ui.line(ui.green(f"{ui.OK} rebuilt tables and figures in {plan.out_dir}/"))
        return 0
    compared = [f for f in plan.compared if (repo / f).exists()]
    changed = _changed_files(repo, compared)
    if changed:
        ui.line(
            ui.red(
                f"{ui.FAIL} rebuilt results differ from the committed ones: "
                f"{', '.join(changed)} (see `git diff`)"
            )
        )
        return 1
    ui.line(ui.green(f"{ui.OK} rebuilt {', '.join(compared)} match the committed files exactly"))
    return 0


def eval_full(repo: Path, assume_yes: bool, arm: str = "headline") -> int:
    """`make eval-full` (headline: Verdict vs baseline) or `make eval-sie-off` (arm="sie-off":
    Verdict with VERDICT_SIE=off only), for the held-out set $HELDOUT_SET selects."""
    plan = _plan(os.environ)
    if plan is None:
        return 2
    sie_off = arm == "sie-off"
    title = "SIE-off arm (Verdict only)" if sie_off else "(Verdict vs baseline)"
    ui.line(ui.bold(f"Pre-registered held-out evaluation {title}, set {plan.set_name}"))
    ui.line("Estimating time and cost (from the eval's budget model)…")
    budget = config.EVAL_BUDGET_SIE_OFF_CMD if sie_off else plan.budget_cmd
    if _run(budget, repo, os.environ) != 0:
        ui.line(ui.red(f"{ui.FAIL} budget estimate failed; not starting the evaluation"))
        return 1
    if not assume_yes:
        if not sys.stdin.isatty():
            ui.line(ui.red(f"{ui.FAIL} needs confirmation; rerun with YES=1 to start unattended"))
            return 1
        answer = input("Start the full evaluation with this time and cost? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            ui.line("Not started.")
            return 0
    return _run(plan.sie_off_cmd if sie_off else plan.full_cmd, repo, os.environ)


def eval_combine(repo: Path) -> int:
    """Join the headline and SIE-off arms into the set's raw/ (v2 only)."""
    plan = _plan(os.environ)
    if plan is None:
        return 2
    if plan.combine_cmd is None:
        ui.line(ui.red(f"{ui.FAIL} set {plan.set_name}: raw rows are already published"))
        return 2
    return _run(plan.combine_cmd, repo, offline_env(os.environ))


def demo_down(repo: Path) -> int:
    services_dir = repo / config.SERVICES_DIR
    for svc in config.SERVICES:
        ui.check_line("ok", svc.name, services.stop(services_dir, svc.name))
    try:
        make(
            "cluster-down",
            repo,
            repo / config.DEMO_WORK_DIR / "logs",
            os.environ,
            10 * 60,
            ("YES=1",),
        )
    except StepError as exc:
        ui.line(ui.red(f"{ui.FAIL} {exc}"))
        return 1
    clusters = sh.run(("kind", "get", "clusters"), timeout=30)
    if clusters.ok and config.KIND_CLUSTER in clusters.out.split():
        ui.line(ui.red(f"{ui.FAIL} kind cluster `{config.KIND_CLUSTER}` still exists"))
        return 1
    ui.line(ui.green(f"{ui.OK} services stopped and the `{config.KIND_CLUSTER}` cluster is gone"))
    return 0
