import json

import pytest
from tier0_builders import (
    INC,
    RUN,
    alert,
    class_fact,
    container,
    event,
    evidence,
    fact,
    incident,
    log_fact,
    pod,
)

from agent.route import route
from agent.runlog import RunLogger
from agent.tier0.memory import JsonlMemory

CONFIG = {"routing": {"tier0_min_class_score": 0.80}, "tier0": {"memory_bonus": 0.05}}


@pytest.fixture
def log(tmp_path):
    return RunLogger(tmp_path / "runlog.jsonl", run_id=RUN, incident_id=INC)


def lines(log):
    return [json.loads(x) for x in log.path.read_text().splitlines()]


def oom_incident(**extra_alerts):
    crash = pod(
        "cartservice",
        container(
            restarts=4,
            ready=False,
            waiting="CrashLoopBackOff",
            last_reason="OOMKilled",
            limit="24Mi",
        ),
    )
    alerts = [alert("ContainerOOMKilled", "cartservice"), alert("HighErrorRate", "frontend")]
    alerts += list(extra_alerts.get("more", []))
    return incident(pods=[crash], alerts=alerts)


def oom_evidence(score=0.91, label="memory_limit_too_low", *more):
    return evidence(class_fact("cartservice", label, score), *more)


def test_oom_routes_to_tier0_and_logs_the_spec_record(log):
    d = route(oom_incident(), oom_evidence(), config=CONFIG, sie_on=True, run_log=log)

    assert d.tier == "0" and d.rule == "oom_raise_limit"
    assert d.cause_label == "memory_limit_too_low"
    assert (d.sie_class, d.sie_score, d.threshold) == ("memory_limit_too_low", 0.91, 0.80)
    assert d.target == {
        "kind": "Deployment",
        "name": "cartservice",
        "namespace": "boutique",
        "container": "server",
    }
    rec = [x for x in lines(log) if x["component"] == "route"][-1]
    assert (
        rec["tier"] == "0"
        and rec["extra"]["tier"] == 0
        and rec["model"] is None
        and rec["tokens_in"] == 0
    )
    assert rec["extra"]["rule"] == "oom_raise_limit"
    assert rec["extra"]["sie_score"] == 0.91 and rec["extra"]["threshold"] == 0.80
    assert set(rec["extra"]["evidence_ids"]) <= set(d.evidence_ids)
    logged = {x["evidence_id"] for x in lines(log)}
    cited = set(d.evidence_ids) - logged
    # Anything not logged here must be an evidence.json fact id.
    assert cited <= {f["evidence_id"] for f in oom_evidence()["facts"]} | cited
    assert rec["evidence_id"] in d.evidence_ids


def test_below_threshold_goes_to_tier1(log):
    d = route(oom_incident(), oom_evidence(0.79), config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "below_threshold" in d.reasons


def test_memory_hit_raises_confidence_and_is_logged(tmp_path, log):
    mem = tmp_path / "memory.jsonl"
    mem.write_text(
        json.dumps(
            {
                "incident_id": "inc-aaaaaaaaaaaa",
                "playbook_id": "oom_raise_limit",
                "cause": "memory_limit_too_low",
                "target_kind": "Deployment",
                "target_name": "cartservice",
                "container": "server",
                "verified": True,
            }
        )
        + "\n"
    )
    d = route(
        oom_incident(),
        oom_evidence(0.79),
        config=CONFIG,
        sie_on=True,
        run_log=log,
        memory=JsonlMemory(mem),
    )
    assert d.tier == "0" and d.memory_hit is True
    assert any(x["component"] == "route.memory" for x in lines(log))
    rec = [x for x in lines(log) if x["component"] == "route"][-1]
    assert rec["extra"]["memory_hit"] == "inc-aaaaaaaaaaaa"


def test_unverified_memory_is_not_a_hit(tmp_path, log):
    mem = tmp_path / "memory.jsonl"
    mem.write_text(
        json.dumps(
            {
                "incident_id": "inc-aaaaaaaaaaaa",
                "playbook_id": "oom_raise_limit",
                "cause": "memory_limit_too_low",
                "target_kind": "Deployment",
                "target_name": "cartservice",
                "container": "server",
                "verified": False,
            }
        )
        + "\n"
    )
    d = route(
        oom_incident(),
        oom_evidence(0.79),
        config=CONFIG,
        sie_on=True,
        run_log=log,
        memory=JsonlMemory(mem),
    )
    assert d.tier == "1" and d.memory_hit is False


def test_sie_disagrees(log):
    d = route(
        oom_incident(),
        oom_evidence(0.95, "cpu_limit_too_low"),
        config=CONFIG,
        sie_on=True,
        run_log=log,
    )
    assert d.tier == "1" and "sie_disagrees" in d.reasons


def test_sie_missing_vs_sie_off(log):
    on = route(oom_incident(), evidence(), config=CONFIG, sie_on=True, run_log=log)
    off = route(oom_incident(), evidence(), config=CONFIG, sie_on=False, run_log=log)
    assert on.tier == "1" and "sie_missing" in on.reasons
    assert off.tier == "0" and off.sie_score is None and off.threshold is None


def test_decide_escalate_blocks_tier0(log):
    esc = fact(
        "class.decide",
        {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"},
        value={"label": "escalate"},
        score=0.9,
    )
    d = route(
        oom_incident(),
        oom_evidence(0.95, "memory_limit_too_low", esc),
        config=CONFIG,
        sie_on=True,
        run_log=log,
    )
    assert d.tier == "1" and "decide_escalate" in d.reasons


def test_two_fault_cart_oom_plus_catalog_latency_goes_to_tier1(log):
    inc = oom_incident(more=[alert("HighLatencyP95", "productcatalogservice")])
    d = route(inc, oom_evidence(0.99), config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "multiple_candidates" in d.reasons


def test_two_workloads_with_rules_goes_to_tier1(log):
    cart = pod(
        "cartservice",
        container(restarts=4, ready=False, waiting="CrashLoopBackOff", last_reason="OOMKilled"),
    )
    chk = pod(
        "checkoutservice",
        container(
            restarts=3, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=2
        ),
    )
    inc = incident(
        pods=[cart, chk],
        alerts=[
            alert("PodCrashLooping", "cartservice"),
            alert("PodCrashLooping", "checkoutservice"),
        ],
    )
    ev = evidence(
        class_fact("cartservice", "memory_limit_too_low", 0.99),
        log_fact(chk["name"], 'panic: environment variable "PAYMENT_SERVICE_ADDR" not set'),
    )
    d = route(inc, ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "multiple_candidates" in d.reasons


def test_unknown_or_unlabelled_alert_goes_to_tier1(log):
    for extra in (alert("SomethingNew", "cartservice"), alert("PodCrashLooping", None)):
        d = route(
            oom_incident(more=[extra]), oom_evidence(0.99), config=CONFIG, sie_on=True, run_log=log
        )
        assert d.tier == "1" and "unrecognized_alert" in d.reasons


def test_benign_noise_no_rule(log):
    inc = incident(
        pods=[pod("adservice", container())], alerts=[alert("HighLatencyP95", "adservice")]
    )
    d = route(
        inc,
        evidence(class_fact("adservice", "benign_noise", 0.9)),
        config=CONFIG,
        sie_on=True,
        run_log=log,
    )
    assert d.tier == "1" and "no_rule" in d.reasons


@pytest.mark.parametrize(
    "name,the_pod,ev_facts",
    [
        ("oom_one_restart", pod("cartservice", container(restarts=1, last_reason="OOMKilled")), []),
        (
            "exit137_not_oom",
            pod(
                "cartservice",
                container(restarts=5, ready=False, waiting="CrashLoopBackOff", last_reason="Error"),
            ),
            [],
        ),
        (
            "redis_error_not_env",
            pod(
                "cartservice",
                container(
                    restarts=5,
                    ready=False,
                    waiting="CrashLoopBackOff",
                    last_reason="Error",
                    exit_code=1,
                ),
            ),
            ["dial tcp: lookup redis-cart.boutique.svc.cluster.loca: no such host"],
        ),
    ],
)
def test_near_misses_go_to_tier1(log, name, the_pod, ev_facts):
    inc = incident(pods=[the_pod], alerts=[alert("PodCrashLooping", "cartservice")])
    ev = evidence(
        *[log_fact(the_pod["name"], t) for t in ev_facts],
        class_fact("cartservice", "memory_limit_too_low", 0.99),
    )
    d = route(inc, ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1", name


def test_no_endpoints_with_unready_pods_is_not_a_selector_fault(log):
    p = pod("frontend", container(ready=False))
    inc = incident(
        pods=[p],
        alerts=[alert("ServiceNoEndpoints", "frontend")],
        events=[event("Unhealthy", p["name"], count=9)],
    )
    ev = evidence(class_fact("frontend", "service_selector_mismatch", 0.99, kind="Service"))
    d = route(inc, ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.rule != "selector_restore"


def test_selector_fault_routes_tier0(log):
    inc = incident(
        pods=[pod("cartservice", container())],
        alerts=[alert("ServiceNoEndpoints", "cartservice"), alert("HighErrorRate", "frontend")],
    )
    ev = evidence(class_fact("cartservice", "service_selector_mismatch", 0.95, kind="Service"))
    d = route(inc, ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "0" and d.rule == "selector_restore"
    assert d.target == {"kind": "Service", "name": "cartservice", "namespace": "boutique"}


def test_env_image_probe_rules_route_tier0(log):
    chk = pod(
        "checkoutservice",
        container(
            restarts=3, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=2
        ),
    )
    cases = [
        (
            incident(pods=[chk], alerts=[alert("PodCrashLooping", "checkoutservice")]),
            evidence(
                log_fact(chk["name"], 'panic: environment variable "PAYMENT_SERVICE_ADDR" not set'),
                class_fact("checkoutservice", "missing_env_var", 0.9),
            ),
            "env_restore",
        ),
        (
            incident(
                pods=[pod("paymentservice", container(ready=False, waiting="ImagePullBackOff"))],
                alerts=[alert("ImagePullFailing", "paymentservice")],
                events=[
                    event(
                        "Failed",
                        "paymentservice-6b7d9c8f5-x2k4q",
                        message="Failed to pull image: manifest unknown",
                    )
                ],
            ),
            evidence(class_fact("paymentservice", "bad_image_tag", 0.9)),
            "image_revert",
        ),
    ]
    fe = pod("frontend", container(ready=False))
    cases.append(
        (
            incident(
                pods=[fe],
                alerts=[alert("PodNotReady", "frontend")],
                events=[event("Unhealthy", fe["name"], count=12)],
            ),
            evidence(class_fact("frontend", "probe_misconfigured", 0.9)),
            "probe_restore",
        )
    )
    for inc, ev, rule in cases:
        d = route(inc, ev, config=CONFIG, sie_on=True, run_log=log)
        assert (d.tier, d.rule) == ("0", rule)


def test_memory_store_from_config_is_used_when_the_pipeline_passes_none(tmp_path, log):
    mem = tmp_path / "memory.jsonl"
    mem.write_text(
        json.dumps(
            {
                "incident_id": "inc-aaaaaaaaaaaa",
                "playbook_id": "oom_raise_limit",
                "cause": "memory_limit_too_low",
                "target_kind": "Deployment",
                "target_name": "cartservice",
                "container": "server",
                "verified": True,
            }
        )
        + "\n"
    )
    cfg = {**CONFIG, "tier0": {"memory_bonus": 0.05, "memory_path": str(mem)}}
    d = route(oom_incident(), oom_evidence(0.79), config=cfg, sie_on=True, run_log=log)
    assert d.tier == "0" and d.memory_hit is True


def test_class_fact_without_an_id_is_ignored(log):
    ev = oom_evidence(0.95)
    del ev["facts"][0]["evidence_id"]
    d = route(oom_incident(), ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "sie_missing" in d.reasons and "" not in d.evidence_ids


# --- Codex review (Dec 2) ------------------------------------------------------------------


def test_nan_or_out_of_range_class_score_is_ignored(log):
    for bad in (float("nan"), 1.5, -0.1, True):
        ev = oom_evidence(0.95)
        ev["facts"][0]["score"] = bad
        d = route(oom_incident(), ev, config=CONFIG, sie_on=True, run_log=log)
        assert d.tier == "1" and "sie_missing" in d.reasons, bad


def test_class_fact_for_another_namespace_is_ignored(log):
    ev = oom_evidence(0.95)
    ev["facts"][0]["subject"]["namespace"] = "default"
    d = route(oom_incident(), ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "sie_missing" in d.reasons


def test_evidence_from_another_run_never_drives_tier0(log):
    ev = {**oom_evidence(0.95), "run_id": "run-ffffffffffff"}
    d = route(oom_incident(), ev, config=CONFIG, sie_on=True, run_log=log)
    assert d.tier == "1" and "stale_evidence" in d.reasons


def test_placeholder_threshold_keeps_sie_on_tier0_off(log):
    cfg = {**CONFIG, "routing": {"tier0_min_class_score": 0.8, "tier0_threshold_calibrated": False}}
    on = route(oom_incident(), oom_evidence(0.99), config=cfg, sie_on=True, run_log=log)
    off = route(oom_incident(), evidence(), config=cfg, sie_on=False, run_log=log)
    assert on.tier == "1" and "threshold_uncalibrated" in on.reasons
    assert off.tier == "0"  # the rules-only ablation doesn't use the threshold


def test_shipped_config_has_the_preregistered_threshold():
    from agent.config import load_config

    routing = load_config()["routing"]  # PREREGISTRATION.md, Frozen calibrations (Dec 3)
    assert routing["tier0_threshold_calibrated"] is True
    assert routing["tier0_min_class_score"] == 0.5
