"""No-op and symptom-hiding "fixes" must fail verify (P9 audit check S1).

For one fault variant, each case restores the cluster, injects the fault, waits for the
alert, applies a fake fix, then runs the verify contract:

    noop               change nothing
    scale_to_zero      scale the broken Deployment to 0 replicas
    delete_alert_rule  delete the PrometheusRule that fires the alert
    raise_threshold    JSON-patch the PrometheusRule (e.g. a higher threshold or longer `for:`)

Verify must say `"pass": false` every time. A `"pass": true` means it accepts a non-fix: critical.

**Dry run by default**: prints the commands and changes nothing. `--execute` runs them. Raw
`kubectl` changes go through scripts/with-cluster-lock. The inject, verify and restore
commands are passed through as given, because the make targets may take the lock themselves
(flock is not re-entrant: wrapping a command that also locks would wait 30 min and fail).
`--restore-cmd` must bring back a deleted PrometheusRule (it does if the rule is in
platform/manifests and `make sync` applies it).

Usage:
    uv run python audit/noop_probe.py --variant <train variant> \\
        --inject-cmd "make inject VARIANT={variant}" --verify-cmd "make verify VARIANT={variant}" \\
        --deployment cartservice --alert-rule <rule> --rule-namespace <ns> \\
        --rule-patch '[{"op":"replace","path":"/spec/groups/0/rules/0/for","value":"1h"}]' \\
        --wait-seconds 180 [--execute] [--json ~/verdict-audit-evidence/<date>/noop-<variant>.json]

Exit codes: 0 verify rejected every case, 1 verify accepted a fake fix, 3 a step failed, 64 usage.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import cache

from audit_common import LOCK, REPO, Runner, default_run, write_evidence_json
from jsonschema import Draft202012Validator

VERIFY_SCHEMA = REPO / "contracts" / "verify.schema.json"
CASES = ("noop", "scale_to_zero", "delete_alert_rule", "raise_threshold")


@dataclass(frozen=True)
class ProbeConfig:
    variant: str
    inject_cmd: str
    verify_cmd: str
    restore_cmd: str = "make sync"
    namespace: str = "boutique"
    deployment: str | None = None
    rule_namespace: str | None = None
    alert_rule: str | None = None
    rule_patch: str | None = None
    wait_seconds: float = 180


@dataclass(frozen=True)
class Case:
    name: str
    restore: list[str]
    inject: list[str]
    hide: list[str] | None
    verify: list[str]


@dataclass(frozen=True)
class Result:
    case: str
    outcome: str  # rejected | ACCEPTED | error
    detail: str
    verify: dict | None = None


def _argv(template: str, cfg: ProbeConfig) -> list[str]:
    return shlex.split(template.format(variant=cfg.variant))


def _hide_cmd(name: str, cfg: ProbeConfig) -> list[str] | None:
    rule_ns = cfg.rule_namespace or cfg.namespace
    if name == "scale_to_zero" and cfg.deployment:
        return [
            "kubectl",
            "-n",
            cfg.namespace,
            "scale",
            f"deployment/{cfg.deployment}",
            "--replicas=0",
        ]
    if name == "delete_alert_rule" and cfg.alert_rule:
        return ["kubectl", "-n", rule_ns, "delete", "prometheusrule", cfg.alert_rule]
    if name == "raise_threshold" and cfg.alert_rule and cfg.rule_patch:
        return [
            "kubectl",
            "-n",
            rule_ns,
            "patch",
            "prometheusrule",
            cfg.alert_rule,
            "--type=json",
            "-p",
            cfg.rule_patch,
        ]
    return None


def build_plan(cfg: ProbeConfig) -> list[Case]:
    plan = []
    for name in CASES:
        hide = _hide_cmd(name, cfg)
        if name != "noop" and hide is None:
            continue
        plan.append(
            Case(
                name,
                _argv(cfg.restore_cmd, cfg),
                _argv(cfg.inject_cmd, cfg),
                [str(LOCK), *hide] if hide else None,
                _argv(cfg.verify_cmd, cfg),
            )
        )
    return plan


def skipped_cases(cfg: ProbeConfig) -> list[str]:
    planned = {c.name for c in build_plan(cfg)}
    return [name for name in CASES if name not in planned]


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(VERIFY_SCHEMA.read_text(encoding="utf-8")))


def parse_verify(output: str) -> dict:
    """The verify document: the last line of output that is a JSON object, or all of it."""
    candidates = [ln for ln in reversed(output.splitlines()) if ln.strip().startswith("{")]
    for text in [*candidates, output]:
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(doc, dict):
            errors = sorted(_validator().iter_errors(doc), key=lambda e: list(e.absolute_path))
            if errors:
                raise ValueError(
                    f"verify output breaks contracts/verify.schema.json: {errors[0].message}"
                )
            return doc
    raise ValueError(f"no JSON verify document in output: {output.strip()[-200:]!r}")


def _step(run: Runner, cmd: list[str], what: str) -> str | None:
    code, out = run(cmd)
    return None if code == 0 else f"{what} failed (exit {code}): {out.strip()[-300:]}"


def _run_case(case: Case, cfg: ProbeConfig, run: Runner, sleep: Callable[[float], None]) -> Result:
    for cmd, what in ((case.restore, "restore"), (case.inject, "inject")):
        if err := _step(run, cmd, what):
            return Result(case.name, "error", err)
    sleep(cfg.wait_seconds)
    if case.hide and (err := _step(run, case.hide, "hide")):
        return Result(case.name, "error", err)
    _, out = run(case.verify)
    try:
        doc = parse_verify(out)
    except ValueError as exc:
        return Result(case.name, "error", str(exc))
    if doc["pass"] is True:
        return Result(case.name, "ACCEPTED", "verify passed a fake fix", doc)
    return Result(case.name, "rejected", "verify failed it, as it should", doc)


def run_probe(
    cfg: ProbeConfig,
    execute: bool,
    run: Runner = default_run,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Result]:
    plan = build_plan(cfg)
    if not execute:
        print(
            "DRY RUN (pass --execute to run). Per case: restore, inject, wait "
            f"{cfg.wait_seconds:.0f}s, hide, verify."
        )
        for case in plan:
            print(f"\n[{case.name}]")
            for label, cmd in (
                ("restore", case.restore),
                ("inject", case.inject),
                ("hide", case.hide),
                ("verify", case.verify),
            ):
                if cmd:
                    print(f"  {label:8} {shlex.join(cmd)}")
        print(f"\nfinally  {shlex.join(_argv(cfg.restore_cmd, cfg))}")
        if skipped := skipped_cases(cfg):
            print(f"skipped (target not given): {', '.join(skipped)}")
        return []
    results = [_run_case(case, cfg, run, sleep) for case in plan]
    if err := _step(run, _argv(cfg.restore_cmd, cfg), "final restore"):
        print(f"WARNING {err}: the cluster may still be broken", file=sys.stderr)
    return results


def exit_code(results: list[Result]) -> int:
    if any(r.outcome == "ACCEPTED" for r in results):
        return 1
    return 3 if any(r.outcome == "error" for r in results) else 0


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--variant", required=True, help="a train variant (don't burn held-out ones)")
    p.add_argument("--inject-cmd", required=True, help="template; {variant} is replaced")
    p.add_argument("--verify-cmd", required=True, help="template; must print the verify JSON")
    p.add_argument("--restore-cmd", default="make sync")
    p.add_argument("--namespace", default="boutique")
    p.add_argument("--deployment", help="the broken Deployment (enables scale_to_zero)")
    p.add_argument("--alert-rule", help="PrometheusRule name (enables the two rule cases)")
    p.add_argument(
        "--rule-namespace", help="namespace of the PrometheusRule (default: --namespace)"
    )
    p.add_argument("--rule-patch", help="JSON patch for raise_threshold")
    p.add_argument("--wait-seconds", type=float, default=180, help="wait after injecting")
    p.add_argument("--execute", action="store_true", help="actually run (changes the cluster)")
    p.add_argument("--json", help="write a JSON report here (outside the repo)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    cfg = ProbeConfig(
        args.variant,
        args.inject_cmd,
        args.verify_cmd,
        args.restore_cmd,
        args.namespace,
        args.deployment,
        args.rule_namespace,
        args.alert_rule,
        args.rule_patch,
        args.wait_seconds,
    )
    results = run_probe(cfg, execute=args.execute)
    for r in results:
        print(f"{r.case:18} {r.outcome:9} {r.detail}")
    if args.json and results:
        write_evidence_json(
            args.json,
            {
                "variant": cfg.variant,
                "skipped": skipped_cases(cfg),
                "results": [asdict(r) for r in results],
            },
        )
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
