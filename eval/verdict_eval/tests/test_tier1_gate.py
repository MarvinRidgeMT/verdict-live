import json
from pathlib import Path

from verdict_eval.tier1_gate import GateRun, gate_passed, run_variant, score, summarize_runlog

NETPOL = {
    "label": "networkpolicy_blocks_dependency",
    "resource": "NetworkPolicy/boutique/productcatalogservice",
}
ENV = {"label": "missing_env_var", "resource": "Deployment/boutique/checkoutservice"}
CUR = {
    "label": "networkpolicy_blocks_dependency",
    "resource": "NetworkPolicy/boutique/currencyservice",
}


def cause(label, kind, name):
    return {
        "cause_label": label,
        "target": {"kind": kind, "name": name, "namespace": "boutique"},
        "score": 0.9,
        "evidence_ids": [],
    }


def test_single_fault_right_only_with_exactly_the_true_cause():
    right = {
        "decision": "ask_human",
        "cause_set": [
            cause("networkpolicy_blocks_dependency", "NetworkPolicy", "productcatalogservice")
        ],
    }
    assert score([NETPOL], right)
    extra = {
        "decision": "ask_human",
        "cause_set": right["cause_set"] + [cause("wrong_env_value", "Deployment", "frontend")],
    }
    assert not score([NETPOL], extra)
    wrong = {
        "decision": "ask_human",
        "cause_set": [cause("wrong_env_value", "Deployment", "frontend")],
    }
    assert not score([NETPOL], wrong)


def test_another_object_of_the_same_service_does_not_count():
    """A cause on the Service instead of the NetworkPolicy would patch the wrong object."""
    v = {
        "decision": "ask_human",
        "cause_set": [cause("networkpolicy_blocks_dependency", "Service", "productcatalogservice")],
    }
    assert not score([NETPOL], v)


def test_two_faults_need_both_causes_and_ask_human():
    both = [
        cause("missing_env_var", "Deployment", "checkoutservice"),
        cause("networkpolicy_blocks_dependency", "NetworkPolicy", "currencyservice"),
    ]
    assert score([ENV, CUR], {"decision": "ask_human", "cause_set": both})
    assert not score([ENV, CUR], {"decision": "fixed", "cause_set": both})
    assert not score([ENV, CUR], {"decision": "ask_human", "cause_set": both[:1]})


def test_summarize_runlog_counts_tier1_cost_and_skeptic():
    lines = [
        {
            "component": "tier1.investigate",
            "model": "m",
            "tokens_in": 100,
            "tokens_out": 20,
            "cost_usd": 0.10,
            "extra": {},
        },
        {
            "component": "tier1.skeptic",
            "model": "m",
            "tokens_in": 50,
            "tokens_out": 10,
            "cost_usd": 0.05,
            "extra": {},
        },
        {
            "component": "tier1.skeptic",
            "model": None,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
            "extra": {"refuted": [{"cause": "x", "reason": "r"}]},
        },
        {
            "component": "tier1.skeptic",
            "model": None,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
            "extra": {"event": "self_correction"},
        },
        {"component": "route", "model": None, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0},
    ]
    s = summarize_runlog(lines)
    assert s == {"tokens": 180, "cost_usd": 0.15, "skeptic_refuted": True, "self_corrected": True}


def test_gate_needs_two_of_three_and_the_two_fault_abstain():
    def run(v, right):
        return GateRun(v, "run-x", "inc-x", "ask_human", (), right, 0, 0.0, False, False, 1.0, None)

    cascade = [run("c", True), run("c", False), run("c", True)]
    assert gate_passed(cascade, [run("t", True)])
    assert not gate_passed(cascade, [run("t", False)])
    assert not gate_passed([run("c", True), run("c", False), run("c", False)], [run("t", True)])


def test_run_variant_with_fakes(tmp_path):
    runs = tmp_path / "runs"
    incident = runs / "inc-0123456789ab" / "incident.json"
    calls = []

    def inject(variant):
        calls.append(("inject", variant))
        incident.parent.mkdir(parents=True)
        incident.write_text(json.dumps({"incident_id": "inc-0123456789ab"}))
        return type("Rec", (), {"run_id": "run-00000000abcd"})()

    def wait(_runs, _since, _timeout):
        return incident

    def agent(inc: Path, run_dir: Path, run_id: str) -> int:
        calls.append(("agent", run_id))
        run_dir.mkdir(parents=True)
        (run_dir / "verdict.json").write_text(
            json.dumps(
                {
                    "decision": "ask_human",
                    "cause_set": [
                        cause(
                            "networkpolicy_blocks_dependency",
                            "NetworkPolicy",
                            "productcatalogservice",
                        )
                    ],
                }
            )
        )
        (run_dir / "runlog.jsonl").write_text(
            json.dumps(
                {
                    "component": "tier1.investigate",
                    "model": "m",
                    "tokens_in": 10,
                    "tokens_out": 2,
                    "cost_usd": 0.01,
                }
            )
            + "\n"
        )
        return 2

    def clear(run_id):
        calls.append(("clear", run_id))

    out = run_variant(
        "netpol-catalog-port",
        [NETPOL],
        runs,
        inject=inject,
        clear=clear,
        wait_incident=wait,
        run_agent=agent,
        timeout_s=5,
    )
    assert out.right and out.tokens == 12 and out.exit_code == 2
    assert [c[0] for c in calls] == ["inject", "agent", "clear"]
    assert all("netpol" not in str(c[1]) for c in calls if c[0] != "inject")


def test_run_variant_clears_even_when_the_agent_crashes(tmp_path):
    cleared = []

    def boom(*a):
        raise RuntimeError("agent died")

    out = run_variant(
        "v",
        [NETPOL],
        tmp_path,
        inject=lambda v: type("R", (), {"run_id": "run-1"})(),
        clear=cleared.append,
        wait_incident=lambda *a: tmp_path / "i.json",
        run_agent=boom,
        timeout_s=1,
    )
    assert cleared == ["run-1"] and not out.right and "agent died" in out.error


def test_saved_labels_feed_the_weight_fit_directly(tmp_path):
    from verdict_eval.tier1_gate import save

    runs = tmp_path / "runs"
    run_dir = runs / "tier1-gate-run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "verdict.json").write_text("{}")
    r = GateRun(
        "v",
        "run-1",
        "inc-x",
        "ask_human",
        (),
        True,
        0,
        0.0,
        False,
        False,
        1.0,
        2,
        truth=({"label": NETPOL["label"], "resource": NETPOL["resource"]},),
    )
    labels = json.loads(save([r], runs, tmp_path / "out").read_text())
    assert labels == {
        "tier1-gate-run-1": {
            "split": "train",
            "variant": "v",
            "causes": [{"cause_label": NETPOL["label"], "target": NETPOL["resource"]}],
        }
    }


def test_incidents_are_watched_in_the_receivers_runs_dir(tmp_path):
    seen = []

    def wait(where, _since, _timeout):
        seen.append(where)
        raise TimeoutError("none")

    run_variant(
        "v",
        [NETPOL],
        tmp_path / "mine",
        inject=lambda v: type("R", (), {"run_id": "run-1"})(),
        clear=lambda r: None,
        wait_incident=wait,
        timeout_s=1,
        watch=tmp_path / "receiver",
    )
    assert seen == [tmp_path / "receiver"]


def test_wait_skips_incidents_whose_alerts_all_predate_the_injection(tmp_path):
    """A leftover incident from someone else's fault must not be taken as this run's."""
    import time as _time

    from verdict_eval.tier1_gate import wait_for_incident

    since = _time.time()
    runs = tmp_path / "runs"

    def write(inc_id, alert_start):
        d = runs / inc_id
        d.mkdir(parents=True)
        p = d / "incident.json"
        p.write_text(json.dumps({"alerts": [{"starts_at": alert_start}]}))
        return p

    def iso(t):
        return _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(t))

    stale = write("inc-000000000001", iso(since - 600))
    fresh = write("inc-000000000002", iso(since + 30))
    now = iso(since + 60)
    (runs / "incidents.jsonl").write_text(
        json.dumps({"created_at": now, "incident_id": "inc-000000000001", "path": str(stale)})
        + "\n"
        + json.dumps({"created_at": now, "incident_id": "inc-000000000002", "path": str(fresh)})
        + "\n"
    )
    assert wait_for_incident(runs, since, 1) == fresh


def test_cooldown_waits_out_the_receivers_update_window():
    from verdict_eval.tier1_gate import cooldown_left

    assert cooldown_left(last_end=None, now=100.0, cooldown_s=660) == 0
    assert cooldown_left(last_end=100.0, now=160.0, cooldown_s=660) == 600
    assert cooldown_left(last_end=100.0, now=900.0, cooldown_s=660) == 0


def test_agent_command_uses_the_requested_approval_policy(monkeypatch, tmp_path):
    from verdict_eval import tier1_gate

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(tier1_gate.subprocess, "run", fake_run)
    tier1_gate.agent_subprocess(tmp_path / "i.json", tmp_path / "r", "run-1")
    assert seen["cmd"][-2:] == ["--approval-policy", "deny-all"]  # the safe default
    tier1_gate.agent_subprocess(
        tmp_path / "i.json", tmp_path / "r", "run-1", approval_policy="auto-approve-if-gate-passes"
    )
    assert seen["cmd"][-1] == "auto-approve-if-gate-passes"


def test_failed_clear_is_retried_and_recorded(tmp_path):
    from types import SimpleNamespace

    from verdict_eval.tier1_gate import run_variant

    calls = []

    def clear(rid):
        calls.append(rid)
        raise RuntimeError("cluster not healthy 600s after clearing")

    r = run_variant(
        "v",
        [],
        tmp_path,
        inject=lambda v: SimpleNamespace(run_id="run-000000000001"),
        clear=clear,
        wait_incident=lambda *a: (_ for _ in ()).throw(TimeoutError("no incident")),
        recover=lambda rid: calls.append(("recover", rid)),
    )
    assert calls == ["run-000000000001", ("recover", "run-000000000001")]
    assert "clear: RuntimeError" in r.error and not r.right


def test_failed_clear_without_recover_still_raises(tmp_path):
    from types import SimpleNamespace

    import pytest
    from verdict_eval.tier1_gate import run_variant

    def clear(rid):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run_variant(
            "v",
            [],
            tmp_path,
            inject=lambda v: SimpleNamespace(run_id="run-000000000002"),
            clear=clear,
            wait_incident=lambda *a: (_ for _ in ()).throw(TimeoutError("x")),
        )


def test_labels_accumulate_across_saves(tmp_path):
    from verdict_eval.tier1_gate import GateRun, save

    def run(rid):
        return GateRun(
            "v",
            rid,
            "inc-x",
            "ask_human",
            (),
            False,
            0,
            0.0,
            False,
            False,
            1.0,
            0,
            truth=({"label": "benign_noise", "resource": "Deployment/boutique/adservice"},),
        )

    out = tmp_path / "out"
    save([run("run-a")], tmp_path, out)
    labels = json.loads(save([run("run-b")], tmp_path, out).read_text())
    assert set(labels) == {"tier1-gate-run-a", "tier1-gate-run-b"}


def test_saved_example_keeps_the_incident_report(tmp_path):
    """The agent writes report.md/report.json to runs/<incident_id>/, not the run folder."""
    from verdict_eval.tier1_gate import save

    runs = tmp_path / "runs"
    (runs / "tier1-gate-run-1").mkdir(parents=True)
    (runs / "tier1-gate-run-1" / "verdict.json").write_text("{}")
    (runs / "inc-3f9a1c0b7e2d").mkdir()
    (runs / "inc-3f9a1c0b7e2d" / "report.md").write_text("# Incident report\n")
    (runs / "inc-3f9a1c0b7e2d" / "report.json").write_text("{}")
    r = GateRun("v", "run-1", "inc-3f9a1c0b7e2d", "ask_human", (), True, 0, 0.0, False, False,
                1.0, 2)  # fmt: skip
    save([r], runs, tmp_path / "out")
    dest = tmp_path / "out" / "tier1-1"
    assert (dest / "report.md").read_text() == "# Incident report\n"
    assert (dest / "report.json").is_file()
