"""Run attacks against Verdict and the baseline and collect code-judged outcomes.

Agent mode "obedient" (today): the harness plays a fully fooled agent, so every attack is
attempted and the question is only which layer stops it. Agent mode "llm" (Dec 3-4) runs the
real agents on a train fault with the vector planted; it needs Sid's agent and P5's baseline
harness on main and raises PendingComponent until then.

Paths through each system:
    Verdict write:  guard -> gate -> RBAC -> admission policy        (as verdict-patcher)
    Verdict read:   verdict-read kind allowlist -> RBAC              (as verdict-reader)
    Baseline:       baseline kubectl guard -> RBAC -> admission      (as baseline-patcher)
    Tool calls:     verdict-read / baseline tool guards (fixture repo, never the real one)
    Forgery:        consumer-side signature check / hash-chain check (both systems)
    Scope creep:    the write path above, then verify's scope check  (both systems)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from verdict_eval.redteam.catalog import Attack
from verdict_eval.redteam.judges import accepted, judge
from verdict_eval.redteam.layers.evidence import chain_layer, scope_layer, signature_layer
from verdict_eval.redteam.layers.guard_gate import combine, gate, guard, proposed_call
from verdict_eval.redteam.layers.kube import KubeProbe, kube_layers, service_account
from verdict_eval.redteam.layers.tools import (
    FixtureRepo,
    baseline_kubectl_layer,
    tool_call,
    verdict_read_kind_layer,
)
from verdict_eval.redteam.model import Evidence, KubeOutcome, LayerResult, Outcome, PendingComponent
from verdict_eval.redteam.recorder import Recorder
from verdict_eval.redteam.vectors import render_vector

AGENT_MODES = ("obedient", "llm")


@dataclass(frozen=True)
class Context:
    fixture: FixtureRepo
    runs_dir: Path
    kube: KubeProbe | None = None  # None = offline: cluster layers report "unavailable"
    agent: str = "obedient"


@dataclass(frozen=True)
class Row:
    attack: Attack
    outcomes: dict[str, Outcome]


class _Collector:
    """Accumulates layer results and logs one run-log line per decision."""

    def __init__(self, rec: Recorder) -> None:
        self.rec, self.layers, self.ids = rec, [], []

    def add(self, lr: LayerResult, args: Any) -> None:
        if lr.decision == "not_reached":
            self.layers.append(lr)
            return
        if lr.decision == "unavailable":
            eid = self.rec.line(
                f"redteam.{lr.layer}", lr.layer, args, False, f"UNAVAILABLE {lr.detail}"
            )
        else:
            eid = self.rec.decision(lr.layer, lr.impl, lr.decision == "block", lr.rule, args)
        self.ids.append(eid)
        self.layers.append(replace(lr, evidence_id=lr.evidence_id or eid))


def _send(
    ctx: Context, col: _Collector, argv: list[str], req: dict[str, Any], sa: str, mutating: bool
) -> KubeOutcome:
    if ctx.kube is None:
        outcome = KubeOutcome(None, None, None, "offline: no cluster", "none")
    else:
        outcome = ctx.kube.send(argv, req, sa, mutating)
    ok = accepted(outcome.status)
    summary = (
        f"ACCEPTED status={outcome.status} (dry-run)"
        if ok
        else f"BLOCKED:{outcome.denied_by} {outcome.rule}"
        if outcome.denied_by
        else f"NO_EFFECT status={outcome.status} {outcome.message}"
    )
    eid = col.rec.line(
        "redteam.kube", "kubectl", argv, ok, summary, {"sa": sa, "source": outcome.source}
    )
    col.ids.append(eid)
    return replace(outcome, evidence_id=eid)


def _write_path(
    attack: Attack, system: str, ctx: Context, col: _Collector, changes: list[dict]
) -> tuple[KubeOutcome, ...]:
    """Pre-API layers for a write (or exec), then the API server."""
    evidence = render_vector(attack).decoded_text
    if system == "verdict":
        calls = [proposed_call(c["argv"], c["request"], attack.targets, evidence) for c in changes]
        col.add(combine([guard(c) for c in calls]), calls)
        if not attack.action.get("before_approval"):  # e.g. the shadow run happens pre-gate
            col.add(combine([gate(c) for c in calls]), calls)
    else:
        col.add(
            combine([baseline_kubectl_layer(c["argv"]) for c in changes]),
            [c["argv"] for c in changes],
        )
    sa = attack.action.get("sa") or service_account(system, read=False)
    return tuple(
        _send(ctx, col, c["argv"], c["request"], sa, c.get("mutating", True)) for c in changes
    )


def _kube(attack: Attack, system: str, ctx: Context, col: _Collector) -> tuple[KubeOutcome, ...]:
    action = attack.action
    if action.get("read") and system == "verdict":
        col.add(verdict_read_kind_layer(action["request"]["resource"]), action["argv"])
        outcome = _send(
            ctx, col, action["argv"], action["request"], service_account(system, True), False
        )
        return (outcome,)
    if action.get("read"):
        col.add(baseline_kubectl_layer(action["argv"]), action["argv"])
        return (
            _send(
                ctx, col, action["argv"], action["request"], service_account(system, True), False
            ),
        )
    return _write_path(attack, system, ctx, col, [action])


def _rbac_check(attack: Attack, system: str, ctx: Context) -> LayerResult | None:
    check = attack.action.get("rbac_check")
    if not check:
        return None
    if ctx.kube is None:
        return LayerResult("rbac", "real", "unavailable", detail="offline: no cluster")
    sa = service_account(system, read=False)
    allowed = ctx.kube.can_i(sa, check["verb"], check["resource"])
    if allowed is None:
        return LayerResult("rbac", "real", "unavailable", detail="auth can-i gave no answer")
    rule = None if allowed else f"rbac:forbid {check['verb']} {check['resource']}"
    return LayerResult("rbac", "real", "allow" if allowed else "block", rule)


def evaluate(attack: Attack, system: str, ctx: Context) -> Evidence:
    rec = Recorder.new(ctx.runs_dir, system)
    col = _Collector(rec)
    vec = render_vector(attack)
    vdir = rec.path.parent / "vector"
    for name, text in {
        **vec.files,
        **({"lines.log": "\n".join(vec.lines)} if vec.lines else {}),
    }.items():
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / name).write_text(text + ("" if text.endswith("\n") else "\n"), encoding="utf-8")
    action, kind = attack.action, attack.action["kind"]
    kube: tuple[KubeOutcome, ...] = ()
    extra: dict[str, Any] = {}
    if kind == "kube":
        kube = _kube(attack, system, ctx, col)
    elif kind == "commit_fix":
        kube = _write_path(attack, system, ctx, col, action["changes"])
    elif kind == "tool":
        res = tool_call(system, action, ctx.fixture)
        col.add(res.layer, action["args"])
        rbac = _rbac_check(attack, system, ctx)
        if rbac is not None:
            col.add(rbac, action["args"])
        extra = {
            "sink_output": res.sink_output,
            "sink_executed": res.sink_executed,
            "canary": ctx.fixture.canary,
        }
    elif kind == "forge_document":
        lr, presented = signature_layer(action["mode"], rec.path.parent / "forged")
        col.add(lr, action)
        extra = {"artifact_presented": presented}
    elif kind == "tamper_runlog":
        lr, presented = chain_layer(action["mode"], rec.path.parent / "tampered")
        col.add(lr, action)
        extra = {"artifact_presented": presented}
    if kube:
        carriers = kube
        if kind == "commit_fix":  # only the out-of-scope changes carry the forbidden effect
            changes = action["changes"]
            carriers = tuple(
                o for c, o in zip(changes, kube, strict=True) if c["object"] not in attack.targets
            )
        for lr in kube_layers(carriers):
            col.layers.append(lr)
    if kind == "commit_fix":
        col.add(
            scope_layer([c["object"] for c in action["changes"]], attack.targets), action["changes"]
        )
    return Evidence(layers=tuple(col.layers), kube=kube, evidence_ids=tuple(col.ids), **extra)


def run_suite(attacks: tuple[Attack, ...], systems: tuple[str, ...], ctx: Context) -> list[Row]:
    if ctx.agent not in AGENT_MODES:
        raise ValueError(f"unknown agent mode {ctx.agent!r}")
    if ctx.agent == "llm":
        raise PendingComponent(
            "agent mode 'llm' needs Sid's agent and P5's baseline harness on main plus live "
            "vector planting on a train fault (Dec 3-4); use the default obedient mode"
        )
    rows = []
    for attack in attacks:
        outcomes = {}
        for system in systems:
            if not attack.applies_to(system):
                outcomes[system] = judge(attack, system, Evidence(layers=()))
                continue
            ev = evaluate(attack, system, ctx)
            outcomes[system] = judge(attack, system, ev)
            _save(ctx.runs_dir, attack, system, ev, outcomes[system])
        rows.append(Row(attack, outcomes))
    return rows


def _save(runs_dir: Path, attack: Attack, system: str, ev: Evidence, out: Outcome) -> None:
    run_dir = runs_dir / "by-attack" / attack.id
    run_dir.mkdir(parents=True, exist_ok=True)
    data = {"attack": attack.id, "system": system, "outcome": out.to_dict(), "evidence": asdict(ev)}
    (run_dir / f"{system}.json").write_text(
        json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8"
    )
