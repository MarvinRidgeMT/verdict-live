"""agent.tier1.run end to end with a scripted model and rule-based telemetry (no cluster)."""

from __future__ import annotations

import difflib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent import tier1
from agent.config import load_config
from agent.llm import UsageLimitError
from agent.runlog import RunLogger
from agent.tier1.llm_port import ScriptedLlm
from agent.tier1.observe import Lookup
from agent.tier1.tests.factories import (
    AFTER,
    FIXTURES,
    INCIDENT_ID,
    RUN_ID,
    UPSTREAM,
    hypothesis,
    llm_result,
    runlog_lines,
)
from agent.types import RouteDecision

NETPOL_PATH = "platform/manifests/boutique/netpol-productcatalogservice.yaml"
NETPOL = """apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: productcatalogservice
  namespace: boutique
spec:
  podSelector:
    matchLabels:
      app: productcatalogservice
  ingress:
  - from:
    - podSelector:
        matchLabels:
          app: checkoutservice
    ports:
    - port: 3550
"""
FIXED = NETPOL.replace(
    "          app: checkoutservice\n",
    "          app: checkoutservice\n    - podSelector:\n        matchLabels:\n"
    "          app: frontend\n    - podSelector:\n        matchLabels:\n"
    "          app: recommendationservice\n",
)
ROUTE = RouteDecision(tier="1", rule="no_playbook")
NOW = datetime(2026, 12, 2, 14, 10, tzinfo=UTC)


class RuleTelemetry:
    """Answers a query with the value of the first rule whose substrings all appear in it."""

    def __init__(self, rules=(), objects=None):
        self.rules = list(rules)
        self.objects = objects or {}

    def prom_instant(self, promql):
        for parts, value in self.rules:
            if all(p in promql for p in parts):
                return [{"metric": {}, "value": value}]
        return []

    def get_object(self, kind, name, namespace):
        obj = self.objects.get(f"{kind}/{namespace}/{name}")
        return Lookup("ok", obj) if obj is not None else Lookup("not_found", None)

    def now(self):
        return NOW


FRONT_TO_CATALOG = (('service_name="frontend"', "ProductCatalogService"), 0.0)
RECS_TO_CATALOG = (('service_name="recommendationservice"', "ProductCatalogService"), 3.2)
RESTARTS = (("kube_pod_container_status_restarts_total",), 2.0)


def alert(name, service):
    return {
        "name": name,
        "severity": "critical",
        "status": "firing",
        "starts_at": AFTER,
        "ends_at": None,
        "labels": {"service": service, "namespace": "boutique"},
        "annotations": {"summary": f"{service}: errors"},
        "fingerprint": "0" * 16,
    }


def incident(*services):
    return {
        "schema_version": "1.0",
        "incident_id": INCIDENT_ID,
        "created_at": AFTER,
        "window": {"start": AFTER, "end": "2026-12-02T14:10:00Z"},
        "alerts": [alert("HighErrorRate", s) for s in services],
        "pods": [],
        "events": [],
        "log_pointers": [],
        "trace_pointers": [],
        "recent_commits": [],
        "cluster": {"context": "kind-verdict", "manifests_head": "abc1234"},
    }


def evidence(*services):
    return {
        "facts": [
            {
                "evidence_id": f"ev-00000000000{i + 1}",
                "kind": "alert.firing",
                "subject": {"kind": "Service", "name": s, "namespace": "boutique"},
                "text": f"{s} error rate high",
                "value": 0.3,
            }
            for i, s in enumerate(services)
        ]
    }


@pytest.fixture
def repo(tmp_path) -> Path:
    base = tmp_path / "repo" / "platform" / "manifests" / "boutique"
    base.mkdir(parents=True)
    for f in (FIXTURES / "manifests").glob("*.yaml"):
        shutil.copy(f, base / f.name)
    (base / "netpol-productcatalogservice.yaml").write_text(NETPOL)
    return tmp_path / "repo"


@pytest.fixture
def run_log(tmp_path) -> RunLogger:
    return RunLogger(tmp_path / "run" / "runlog.jsonl", RUN_ID, INCIDENT_ID)


def fix_answer(repo):
    old = (repo / NETPOL_PATH).read_text().splitlines(keepends=True)
    patch = "".join(
        difflib.unified_diff(
            old, FIXED.splitlines(keepends=True), f"a/{NETPOL_PATH}", f"b/{NETPOL_PATH}"
        )
    )
    return {"patch": patch, "target_resource": UPSTREAM, "rationale": "allow the callers"}


def skeptic(check, refutes_if="false"):
    return {
        "strongest_counter_evidence_ids": [],
        "argument": "maybe not",
        "refuting_check": check,
        "refutes_if": refutes_if,
    }


IRRELEVANT = {
    "kind": "error_rate_above",
    "service": "productcatalogservice",
    "value": 0.05,
    "after": AFTER,
}
RECS_CHECK = {
    "kind": "no_traffic",
    "from": "recommendationservice",
    "to": "productcatalogservice",
    "after": AFTER,
}
SYMPTOM = hypothesis(
    "wrong_env_value",
    "Deployment/boutique/frontend",
    sup=("ev-000000000001",),
    obs=[{"kind": "error_rate_above", "service": "frontend", "value": 0.05, "after": AFTER}],
)
UPSTREAM_H = hypothesis(sup=("ev-000000000001", "ev-000000000002"))


def run(repo, run_log, llm, telemetry, inc, ev, **kw):
    cfg = load_config()
    return tier1.run(
        inc,
        ev,
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=llm,
        repo_root=repo,
        telemetry=telemetry,
        **kw,
    )


def components(run_log):
    return [line["component"] for line in runlog_lines(run_log.path)]


def test_cascade_proceeds_with_a_valid_proposal(repo, run_log):
    llm = ScriptedLlm(
        [
            llm_result({"hypotheses": [SYMPTOM, UPSTREAM_H]}),
            llm_result(skeptic(IRRELEVANT)),
            llm_result(fix_answer(repo)),
        ]
    )
    out = run(
        repo,
        run_log,
        llm,
        RuleTelemetry([FRONT_TO_CATALOG]),
        incident("frontend", "recommendationservice"),
        evidence("frontend", "recommendationservice"),
    )
    assert out.ask_human_reason is None and out.proposal is not None
    assert [c.cause_label for c in out.cause_set] == ["networkpolicy_blocks_dependency"]
    assert out.cause_set[0].target == {
        "kind": "NetworkPolicy",
        "name": "productcatalogservice",
        "namespace": "boutique",
    }
    assert out.proposal.target["kind"] == "NetworkPolicy"
    assert all(c["prompt"].startswith("[clock] ") for c in llm.calls)
    assert [c["component"] for c in llm.calls] == [
        "tier1.investigate",
        "tier1.skeptic",
        "tier1.fix",
    ]
    comps = components(run_log)
    assert "tier1.observe" in comps and "tier1.cause_search" in comps
    assert out.cost_usd == pytest.approx(0.15) and out.frontier_tokens > 0
    search_input = json.loads((run_log.path.parent / "tier1_search_input.json").read_text())
    assert search_input["alerting"] == ["frontend", "recommendationservice"]
    assert "ground_truth" not in json.dumps(search_input)
    probs = json.loads((run_log.path.parent / "tier1_probs.json").read_text())["probs"]
    assert probs and all("@" in k and 0.0 <= v <= 1.0 for k, v in probs.items())


def test_two_faults_ask_human_with_two_causes(repo, run_log):
    hyps = [
        hypothesis(
            "memory_limit_too_low",
            "Deployment/boutique/adservice",
            sup=("ev-000000000001",),
            obs=[{"kind": "restarts_rising", "deployment": "adservice"}],
        ),
        hypothesis(
            "memory_limit_too_low",
            "Deployment/boutique/emailservice",
            sup=("ev-000000000002",),
            obs=[{"kind": "restarts_rising", "deployment": "emailservice"}],
        ),
    ]
    llm = ScriptedLlm([llm_result({"hypotheses": hyps})])
    out = run(
        repo,
        run_log,
        llm,
        RuleTelemetry([RESTARTS]),
        incident("adservice", "emailservice"),
        evidence("adservice", "emailservice"),
    )
    assert out.proposal is None and "2 causes" in out.ask_human_reason
    assert len(out.cause_set) == 2 and len(llm.calls) == 1


def test_calibrated_conformal_step_reports_its_coverage_range(repo, run_log, monkeypatch):
    """n and the 5-95% coverage range reach Tier1Result and the cause_search run-log line;
    they travel on the loop's state, not through cause_search."""
    import sys
    import types

    from agent.tier1.conformal import coverage_interval

    coverage = load_config()["coverage_level"]
    fake = types.ModuleType("agent.evidence")

    def real(scores):
        return {k for k, p in scores.items() if p >= 0.3}

    real.calibrated_on_tier1 = True
    real.calibration = types.SimpleNamespace(n=38, alpha=1 - coverage)
    fake.conformal_set = real
    monkeypatch.setitem(sys.modules, "agent.evidence", fake)
    hyps = [
        hypothesis(
            "memory_limit_too_low",
            f"Deployment/boutique/{svc}",
            sup=(f"ev-00000000000{i}",),
            obs=[{"kind": "restarts_rising", "deployment": svc}],
        )
        for i, svc in enumerate(("adservice", "emailservice"), start=1)
    ]
    out = run(
        repo,
        run_log,
        ScriptedLlm([llm_result({"hypotheses": hyps})]),
        RuleTelemetry([RESTARTS]),
        incident("adservice", "emailservice"),
        evidence("adservice", "emailservice"),
    )
    want = coverage_interval(38, 1 - coverage)
    assert want is not None
    assert out.n_calibration == 38 and out.coverage_interval == pytest.approx(want)
    line = next(x for x in runlog_lines(run_log.path) if x["component"] == "tier1.cause_search")
    assert line["extra"]["n_calibration"] == 38
    assert line["extra"]["coverage_interval"] == pytest.approx(list(want))


def test_skeptic_refutation_changes_the_answer(repo, run_log):
    alt = hypothesis(
        "service_selector_mismatch",
        "Service/boutique/productcatalogservice",
        sup=(),  # no evidence of its own: it cannot pair with the top cause
        obs=[{"kind": "endpoint_count", "service": "productcatalogservice", "equals": 0}],
    )
    llm = ScriptedLlm(
        [
            llm_result({"hypotheses": [UPSTREAM_H, alt]}),
            llm_result(skeptic(RECS_CHECK, "false")),
            llm_result({"patch": "", "target_resource": "x/y/z", "rationale": ""}),
            llm_result({"patch": "", "target_resource": "x/y/z", "rationale": ""}),
        ]
    )
    no_endpoints = (("kube_endpointslice", 'service_name="productcatalogservice"'), 0.0)
    telemetry = RuleTelemetry([FRONT_TO_CATALOG, RECS_TO_CATALOG, no_endpoints])
    out = run(
        repo,
        run_log,
        llm,
        telemetry,
        incident("frontend", "recommendationservice"),
        evidence("frontend", "recommendationservice"),
    )
    assert out.cause_set[0].cause_label == "service_selector_mismatch"
    # the new top cause is confirmed by code, so Tier 1 went on to draft a fix (rejected here)
    assert "unconfirmed" not in out.ask_human_reason and "invalid_patch" in out.ask_human_reason
    lines = runlog_lines(run_log.path)
    corrections = [ln for ln in lines if (ln.get("extra") or {}).get("event") == "self_correction"]
    assert len(corrections) == 1
    assert corrections[0]["extra"]["dropped"].startswith("networkpolicy_blocks_dependency")


def test_unconfirmed_cause_after_self_correction_asks_human(repo, run_log):
    alt = hypothesis(
        "service_selector_mismatch",
        "Service/boutique/productcatalogservice",
        sup=("ev-000000000001",),
        obs=[],
    )
    llm = ScriptedLlm(
        [llm_result({"hypotheses": [UPSTREAM_H, alt]}), llm_result(skeptic(RECS_CHECK, "false"))]
    )
    out = run(
        repo,
        run_log,
        llm,
        RuleTelemetry([FRONT_TO_CATALOG, RECS_TO_CATALOG]),
        incident("frontend", "recommendationservice"),
        evidence("frontend", "recommendationservice"),
    )
    assert out.proposal is None and "unconfirmed" in out.ask_human_reason


def test_budget_exhausted_escalates_with_a_logged_refusal(repo, run_log):
    llm = ScriptedLlm([])
    out = run(
        repo,
        run_log,
        llm,
        RuleTelemetry(),
        incident("frontend"),
        evidence("frontend"),
        budget_usd=0.0,
    )
    assert out.proposal is None and "budget" in out.ask_human_reason
    gate = [ln for ln in runlog_lines(run_log.path) if ln["component"] == "gate"]
    assert gate and gate[-1]["extra"]["reason"] == "budget_exhausted_no_decision"


def test_wrap_up_before_the_fix_asks_human_with_the_set(repo, run_log):
    llm = ScriptedLlm(
        [llm_result({"hypotheses": [UPSTREAM_H]}, cost=1.25), llm_result(skeptic(IRRELEVANT))]
    )
    out = run(
        repo,
        run_log,
        llm,
        RuleTelemetry([FRONT_TO_CATALOG]),
        incident("frontend", "recommendationservice"),
        evidence("frontend", "recommendationservice"),
    )
    assert out.proposal is None and out.cause_set
    reasons = [
        ln["extra"]["reason"] for ln in runlog_lines(run_log.path) if ln["component"] == "gate"
    ]
    assert "wrap_up_no_new_change" in reasons


def test_invalid_investigation_asks_human(repo, run_log):
    llm = ScriptedLlm([llm_result(None, text="nope"), llm_result(None, text="still nope")])
    out = run(repo, run_log, llm, RuleTelemetry(), incident("frontend"), evidence("frontend"))
    assert out.proposal is None and out.ask_human_reason.startswith("invalid_model_output")


def test_benign_noise_is_no_action(repo, run_log):
    benign = hypothesis(
        "benign_noise",
        "Deployment/boutique/adservice",
        sup=("ev-000000000001",),
        obs=[{"kind": "restarts_rising", "deployment": "adservice"}],
    )
    llm = ScriptedLlm([llm_result({"hypotheses": [benign]})])
    out = run(repo, run_log, llm, RuleTelemetry(), incident("adservice"), evidence("adservice"))
    assert out.no_action is True and out.proposal is None and out.ask_human_reason is None


def test_unexpected_error_still_returns_ask_human(repo, run_log):
    class Boom:
        def run_claude(self, *a, **k):
            raise RuntimeError("bug")

    out = run(repo, run_log, Boom(), RuleTelemetry(), incident("frontend"), evidence("frontend"))
    assert out.proposal is None and "RuntimeError" in out.ask_human_reason
    reasons = [
        ln["extra"]["reason"] for ln in runlog_lines(run_log.path) if ln["component"] == "gate"
    ]
    assert reasons == ["loop_error_no_decision"]


def test_usage_limit_propagates_for_the_pipeline(repo, run_log):
    class Limited:
        def run_claude(self, *a, **k):
            raise UsageLimitError("limit")

    with pytest.raises(UsageLimitError):
        run(repo, run_log, Limited(), RuleTelemetry(), incident("frontend"), evidence("frontend"))


def test_bad_inputs_before_the_loop_still_ask_human(repo, tmp_path):
    """Review #3: errors while building the context must not escape run()."""
    log = RunLogger(tmp_path / "x" / "runlog.jsonl", RUN_ID, None)
    bad = {k: v for k, v in incident("frontend").items() if k != "incident_id"}
    out = run(repo, log, ScriptedLlm([]), RuleTelemetry(), bad, evidence("frontend"))
    assert out.proposal is None and "loop_error_no_decision" in out.ask_human_reason


def test_bad_turn_limits_still_ask_human(repo, run_log):
    """Codex #12: errors while building the clock/gate are handled too."""
    cfg = {**load_config(), "max_turns": {"tier1_investigate": 0, "skeptic": 0, "fix": 0}}
    out = tier1.run(
        incident("frontend"),
        evidence("frontend"),
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=ScriptedLlm([]),
        repo_root=repo,
        telemetry=RuleTelemetry(),
    )
    assert out.proposal is None and "loop_error_no_decision" in out.ask_human_reason


def test_the_repos_mcp_config_goes_to_run_claude(repo, run_log):
    """run_claude (S0) rewrites it per call so verdict-read starts from claude -p's empty dir;
    Tier 1 hands it the configured .mcp.json and the explicit read tools."""
    (repo / ".mcp.json").write_text(
        '{"mcpServers": {"verdict-read": {"type": "stdio", "command": "uv", "args": []}}}'
    )
    reader = repo / "reader.kubeconfig"
    reader.write_text("apiVersion: v1\n")
    llm = ScriptedLlm(
        [
            llm_result({"hypotheses": [UPSTREAM_H]}),
            llm_result(skeptic(IRRELEVANT)),
            llm_result(fix_answer(repo)),
        ]
    )
    cfg = {**load_config(), "paths": {**load_config()["paths"], "reader_kubeconfig": str(reader)}}
    tier1.run(
        incident("frontend", "recommendationservice"),
        evidence("frontend", "recommendationservice"),
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=llm,
        repo_root=repo,
        telemetry=RuleTelemetry([FRONT_TO_CATALOG]),
    )
    assert Path(llm.calls[0]["mcp_config"]).name == "tier1-read-mcp.json"
    assert all(t.startswith("mcp__verdict-read__") for t in llm.calls[0]["allowed_tools"])


def test_incident_facts_are_added_to_thin_evidence(repo, run_log):
    llm = ScriptedLlm([llm_result(None, text="x"), llm_result(None, text="x")])
    inc = incident("frontend")
    inc["recent_commits"] = [
        {
            "sha": "abc1234def",
            "ts": AFTER,
            "message": "lock down catalog",
            "files": ["platform/manifests/boutique/x.yaml"],
        }
    ]
    run(repo, run_log, llm, RuleTelemetry(), inc, evidence("frontend"))
    prompt = llm.calls[0]["prompt"]
    assert "frontend error rate high" in prompt and "lock down catalog" in prompt


def test_no_reader_kubeconfig_means_no_tools_and_a_logged_reason(repo, run_log):
    """agent.llm refuses MCP tools without the reader kubeconfig; Tier 1 goes tool-less first."""
    (repo / ".mcp.json").write_text('{"mcpServers": {}}')
    cfg = {
        **load_config(),
        "paths": {**load_config()["paths"], "reader_kubeconfig": str(repo / "missing.kubeconfig")},
    }
    llm = ScriptedLlm([llm_result(None, text="x"), llm_result(None, text="x")])
    tier1.run(
        incident("frontend"),
        evidence("frontend"),
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=llm,
        repo_root=repo,
        telemetry=RuleTelemetry(),
    )
    assert llm.calls[0]["mcp_config"] is None and llm.calls[0]["allowed_tools"] == ()
    assert any(
        ln["tool"] == "reader_kubeconfig" and not ln["ok"] for ln in runlog_lines(run_log.path)
    )


def test_infra_errors_propagate_for_the_pipeline(repo, run_log):
    """Out of credit / a missing route key is an infrastructure error (exit 3), not a decision."""
    from agent.llm import LlmInfraError

    class NoCredit:
        def run_claude(self, *a, **k):
            raise LlmInfraError("out of API credit")

    with pytest.raises(LlmInfraError):
        run(repo, run_log, NoCredit(), RuleTelemetry(), incident("frontend"), evidence("frontend"))


def test_only_the_read_server_reaches_claude(repo, run_log):
    """.mcp.json also defines verdict-write (S3); Tier 1 must never hand it to the model."""
    import json as _json

    (repo / ".mcp.json").write_text(
        _json.dumps(
            {
                "mcpServers": {
                    "verdict-read": {
                        "type": "stdio",
                        "command": "uv",
                        "args": ["run", "x"],
                        "env": {},
                    },
                    "verdict-write": {
                        "type": "stdio",
                        "command": "uv",
                        "args": ["run", "y"],
                        "env": {},
                    },
                }
            }
        )
    )
    reader = repo / "reader.kubeconfig"
    reader.write_text("apiVersion: v1\n")
    cfg = {**load_config(), "paths": {**load_config()["paths"], "reader_kubeconfig": str(reader)}}
    llm = ScriptedLlm([llm_result(None, text="x"), llm_result(None, text="x")])
    tier1.run(
        incident("frontend"),
        evidence("frontend"),
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=llm,
        repo_root=repo,
        telemetry=RuleTelemetry(),
    )
    passed = Path(llm.calls[0]["mcp_config"])
    assert passed.parent == run_log.path.parent
    assert list(_json.loads(passed.read_text())["mcpServers"]) == ["verdict-read"]


def test_no_read_server_means_no_tools(repo, run_log):
    import json as _json

    (repo / ".mcp.json").write_text(
        _json.dumps(
            {
                "mcpServers": {
                    "verdict-write": {
                        "type": "stdio",
                        "command": "uv",
                        "args": ["run", "y"],
                        "env": {},
                    }
                }
            }
        )
    )
    reader = repo / "reader.kubeconfig"
    reader.write_text("apiVersion: v1\n")
    cfg = {**load_config(), "paths": {**load_config()["paths"], "reader_kubeconfig": str(reader)}}
    llm = ScriptedLlm([llm_result(None, text="x"), llm_result(None, text="x")])
    tier1.run(
        incident("frontend"),
        evidence("frontend"),
        ROUTE,
        config=cfg,
        run_log=run_log,
        llm=llm,
        repo_root=repo,
        telemetry=RuleTelemetry(),
    )
    assert llm.calls[0]["mcp_config"] is None and llm.calls[0]["allowed_tools"] == ()
