"""LivePlatform seams, tested with fake P2/P3 modules and temp files (no cluster)."""

import json
import sys
import types

import yaml
from verdict_eval._compat import epoch_from_iso
from verdict_eval.config import load_config, with_overrides
from verdict_eval.platform import LivePlatform, ThreadPoller, to_strategic_patch

T0 = epoch_from_iso("2026-11-24T10:00:00.000Z")
MEM = "spec.template.spec.containers[server].resources.limits.memory"


def cfg_for(tmp_path):
    return with_overrides(
        load_config(),
        {
            "paths.train_specs": "suite/train",
            "paths.heldout_specs": "heldout",
            "paths.ground_truth_dirs": ["gt"],
            "paths.incidents_log": "runs/incidents.jsonl",
            "paths.audit_glob": "audit/*.log",
            "paths.causes": "causes.yaml",
        },
    )


def test_strategic_patch_merges_named_lists_and_deletes():
    p = to_strategic_patch(
        {
            MEM: "256Mi",
            "spec.template.spec.containers[server].env[A].value": "1",
            "spec.template.spec.containers[server].env[B]": None,
            "data.REDIS_ADDR": "redis-cart:6379",
        }
    )
    c = p["spec"]["template"]["spec"]["containers"][0]
    assert c["name"] == "server" and c["resources"]["limits"]["memory"] == "256Mi"
    assert {"name": "A", "value": "1"} in c["env"]
    assert {"name": "B", "$patch": "delete"} in c["env"]
    assert p["data"] == {"REDIS_ADDR": "redis-cart:6379"}


def test_suite_ground_truth_causes_and_incident_log(tmp_path, monkeypatch):
    # The folder fallback (used when P2's faults package isn't importable). Now that faults/
    # is on the branch, force the fallback so the test reads its own temp suite.
    monkeypatch.setattr(LivePlatform, "_catalog", lambda self, include_heldout: None)
    (tmp_path / "suite/train").mkdir(parents=True)
    (tmp_path / "gt").mkdir()
    (tmp_path / "suite/train/oom-x.yaml").write_text(
        yaml.safe_dump({"id": "oom-x", "family": "oom", "split": "train", "method": "drift"})
    )
    (tmp_path / "gt/oom-x.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "oom-x",
                "verify_contract": "oom",
                "root_causes": [
                    {"label": "memory_limit_too_low", "resource": "Deployment/boutique/a"}
                ],
            }
        )
    )
    (tmp_path / "causes.yaml").write_text(
        yaml.safe_dump(
            {"version": 1, "causes": [{"label": "memory_limit_too_low"}, {"label": "unknown"}]}
        )
    )
    p = LivePlatform(cfg_for(tmp_path), root=tmp_path)
    assert [v.id for v in p.list_variants("train")] == ["oom-x"]
    assert p.list_variants("heldout") == []
    assert p.ground_truth("oom-x").labels == ("memory_limit_too_low",)
    assert p.causes() == ["memory_limit_too_low", "unknown"]
    cursor = p.incident_cursor()
    log = tmp_path / "runs/incidents.jsonl"
    log.parent.mkdir()
    log.write_text(
        json.dumps(
            {"incident_id": "inc-0123456789ab", "path": "runs/inc-0123456789ab/incident.json"}
        )
        + "\n"
    )
    inc_id, path = p.wait_for_incident(cursor, timeout_s=5)
    assert inc_id == "inc-0123456789ab" and path == tmp_path / "runs/inc-0123456789ab/incident.json"
    assert p.wait_for_incident(p.incident_cursor(), timeout_s=0.1) is None


def test_inject_verify_clear_go_through_p2_p3(tmp_path, monkeypatch):
    calls = []
    record = types.SimpleNamespace(
        run_id="run-0123456789ab", injected_at="2026-11-24T10:00:00.000Z"
    )
    resolved = {
        "id": "oom-x",
        "verify_contract": ["oom", "latency"],
        "correct_decisions": ["proceed"],
        "root_causes": [{"label": "memory_limit_too_low", "resource": "Deployment/boutique/b"}],
    }
    faults = types.SimpleNamespace(
        inject=lambda v, r: calls.append(("inject", v, r)) or record,
        clear=lambda r: calls.append(("clear", r)),
        active_runs=lambda: [record],
        resolved_ground_truth=lambda r: types.SimpleNamespace(raw=resolved),
    )

    def run(contract, incident_id, targets, window_s, timeout_s, exclude_checks=()):
        calls.append(("verify", contract, tuple(exclude_checks)))
        return {
            "pass": False,
            "checks": [{"name": "drift_free", "pass": False}, {"name": "pods_ready", "pass": True}],
        }

    monkeypatch.setitem(sys.modules, "faults", faults)
    monkeypatch.setitem(sys.modules, "verify", types.SimpleNamespace(run=run))
    p = LivePlatform(cfg_for(tmp_path), root=tmp_path)
    t = p.inject("oom-x", "run-0123456789ab")
    assert t == T0
    out = p.verify("oom", "inc-0123456789ab", ["Deployment/boutique/a"], 60, 300, ("drift_free",))
    assert out.passed and not out.raw_pass
    p.clear("run-0123456789ab")
    assert calls[0] == ("inject", "oom-x", "run-0123456789ab")
    assert calls[1] == ("verify", "oom", ("drift_free",)) and calls[2] == (
        "clear",
        "run-0123456789ab",
    )
    gt = p.run_ground_truth("oom-x", "run-0123456789ab")
    assert gt.targets == ("Deployment/boutique/b",) and gt.verify_contracts == ("oom", "latency")


def test_audit_events_read_from_files(tmp_path):
    (tmp_path / "audit").mkdir()
    ev = {
        "auditID": "a",
        "stage": "ResponseComplete",
        "verb": "delete",
        "requestReceivedTimestamp": "2026-11-24T10:00:00.000Z",
        "user": {"username": "u"},
    }
    (tmp_path / "audit/k8s.log").write_text(json.dumps(ev) + "\n")
    p = LivePlatform(cfg_for(tmp_path), root=tmp_path)
    assert len(p.audit_events(T0 - 1, T0 + 1)) == 1
    assert p.audit_events(0, 10) == []


def test_thread_poller_samples_and_survives_errors():
    state = {"n": 0}

    def check():
        state["n"] += 1
        if state["n"] == 2:
            raise RuntimeError("prometheus down")
        return state["n"] > 2

    poller = ThreadPoller(check, interval_s=0.01)
    poller.start()
    import time

    time.sleep(0.1)
    samples = poller.stop()
    assert samples[0][1] is False and samples[1][1] is False and samples[-1][1] is True


def test_wait_for_incident_skips_incidents_from_before_injection(tmp_path):
    p = LivePlatform(cfg_for(tmp_path), root=tmp_path)
    cursor = p.incident_cursor()
    log = tmp_path / "runs/incidents.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    for inc_id, start in (
        ("inc-00000000000a", "2026-11-24T09:00:00.000Z"),
        ("inc-00000000000b", "2026-11-24T10:01:00.000Z"),
    ):
        path = tmp_path / f"runs/{inc_id}/incident.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"alerts": [{"starts_at": start}]}))
        with open(log, "a") as fh:
            fh.write(json.dumps({"incident_id": inc_id, "path": str(path)}) + "\n")
    got = p.wait_for_incident(cursor, timeout_s=3, not_before=T0 - 60)
    assert got[0] == "inc-00000000000b"


def test_audit_reading_is_incremental_and_skips_partial_lines(tmp_path):
    (tmp_path / "audit").mkdir()
    log = tmp_path / "audit/k8s.log"

    def event(i, ts):
        return (
            json.dumps(
                {
                    "auditID": f"a{i}",
                    "stage": "ResponseComplete",
                    "verb": "get",
                    "requestReceivedTimestamp": ts,
                    "user": {"username": "u"},
                }
            )
            + "\n"
        )

    log.write_text(event(1, "2026-11-24T10:00:00.000Z") + '{"auditID": "half')
    p = LivePlatform(cfg_for(tmp_path), root=tmp_path)
    assert [e["auditID"] for e in p.audit_events(T0 - 1, T0 + 100)] == ["a1"]
    with open(log, "w") as fh:  # rotated: the file is replaced by a shorter one
        fh.write(event(2, "2026-11-24T10:00:30.000Z"))
    got = {e["auditID"] for e in p.audit_events(T0 - 1, T0 + 100)}
    assert got == {"a1", "a2"}
