"""Rules from P0's contracts (incident.schema.json, runlog.schema.json) pinned one by one."""

import json
import re

import pytest
from fakes import CART_POD, FakeHttp

from incident.builder import Sources, build_incident, validate_incident
from incident.grouping import normalize_alert
from mcp_read import kube as k
from mcp_read.calllog import ADHOC_RUN_ID, logged_call
from mcp_read.kube import KubeReader
from mcp_read.server import EXPECTED_ERRORS
from mcp_read.timeutil import now_utc
from verdict_common.ids import is_valid_id
from verdict_common.runlog import SCHEMA_VERSION

HEX16 = re.compile(r"^[0-9a-f]{16}$")


def raw(**over):
    base = {
        "status": "firing",
        "labels": {"alertname": "PodNotReady", "severity": "warning"},
        "annotations": {},
        "startsAt": "2026-11-30T12:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "fingerprint": "a1b2c3d4e5f60718",
    }
    return {**base, **over}


@pytest.mark.parametrize(
    "sev,expected",
    [
        ("warning", "warning"),
        ("CRITICAL", "critical"),
        ("info", "info"),
        ("page", "none"),
        (None, "none"),
    ],
)
def test_severity_maps_to_contract_enum(sev, expected):
    labels = {"alertname": "X"} | ({"severity": sev} if sev else {})
    assert normalize_alert(raw(labels=labels))["severity"] == expected


def test_valid_fingerprint_kept_and_invalid_derived_stably():
    assert normalize_alert(raw())["fingerprint"] == "a1b2c3d4e5f60718"
    a = normalize_alert(raw(fingerprint="not-hex"))["fingerprint"]
    b = normalize_alert(raw(fingerprint="not-hex"))["fingerprint"]
    c = normalize_alert(raw(fingerprint=None))["fingerprint"]
    assert HEX16.match(a) and a == b and HEX16.match(c) and a != c


def test_container_state_uses_kubernetes_field_names():
    state = k._state(
        {
            "terminated": {
                "reason": "OOMKilled",
                "exitCode": 137,
                "message": "log",
                "finishedAt": "2026-11-30T12:00:00Z",
            }
        }
    )
    assert state == {
        "terminated": {
            "reason": "OOMKilled",
            "exitCode": 137,
            "startedAt": None,
            "finishedAt": "2026-11-30T12:00:00.000Z",
        }
    }


def test_bare_pod_owner_is_null():
    assert k.pod_owner({"metadata": {"name": "x"}}, {}) is None


def test_manifests_head_falls_back_to_deployed_stamp(backends, git_repo):
    srcs = Sources(kube=backends.kube, jaeger=backends.jaeger, git=None)
    incident, meta = build_incident("inc-0123456789ab", [normalize_alert(raw())], srcs, now_utc())
    assert incident["cluster"]["manifests_head"] == git_repo.shas["decoy"]
    assert validate_incident(incident) == [] and "recent_commits" in meta["errors"]


def test_no_manifests_head_at_all_is_invalid():
    dead = Sources(kube=KubeReader("https://k", FakeHttp({})), jaeger=None, git=None)
    incident, _ = build_incident("inc-0123456789ab", [normalize_alert(raw())], dead, now_utc())
    assert any(e.startswith("cluster/manifests_head") for e in validate_incident(incident))


def test_pod_phase_and_event_enums(backends):
    srcs = Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)
    incident, _ = build_incident("inc-0123456789ab", [normalize_alert(raw())], srcs, now_utc())
    assert validate_incident(incident) == []
    assert {p["phase"] for p in incident["pods"]} <= {
        "Pending",
        "Running",
        "Succeeded",
        "Failed",
        "Unknown",
    }
    cart = next(p for p in incident["pods"] if p["name"] == CART_POD)
    assert cart["containers"][0]["last_state"]["terminated"]["exitCode"] == 137


def test_runlog_ids_are_opaque_when_env_missing(isolated_runs):
    assert is_valid_id(ADHOC_RUN_ID) and ADHOC_RUN_ID.startswith("run-")
    logged_call("list_pods", {}, "h", lambda: "ok", EXPECTED_ERRORS)
    (line,) = [
        json.loads(x) for x in (isolated_runs / "adhoc" / "runlog.jsonl").read_text().splitlines()
    ]
    assert line["run_id"] == ADHOC_RUN_ID and line["incident_id"] is None
    assert line["schema_version"] == SCHEMA_VERSION and line["extra"] == {"adhoc": True}


def test_runlog_uses_valid_env_ids(isolated_runs, monkeypatch):
    monkeypatch.setenv("RUN_ID", "run-0123456789ab")
    monkeypatch.setenv("INCIDENT_ID", "inc-0123456789ab")
    logged_call("list_pods", {}, "h", lambda: "ok", EXPECTED_ERRORS)
    (line,) = [
        json.loads(x)
        for x in (isolated_runs / "inc-0123456789ab" / "runlog.jsonl").read_text().splitlines()
    ]
    assert (line["run_id"], line["incident_id"]) == ("run-0123456789ab", "inc-0123456789ab")


@pytest.mark.parametrize(
    "env",
    [
        ("RUN_ID", "inc-0123456789ab"),
        ("INCIDENT_ID", "run-0123456789ab"),
        ("RUN_ID", "ev-0123456789ab"),
    ],
)
def test_env_ids_with_the_wrong_prefix_are_ignored(isolated_runs, monkeypatch, env):
    monkeypatch.setenv(*env)
    logged_call("list_pods", {}, "h", lambda: "ok", EXPECTED_ERRORS)
    (line,) = [
        json.loads(x) for x in (isolated_runs / "adhoc" / "runlog.jsonl").read_text().splitlines()
    ]
    assert line["run_id"] == ADHOC_RUN_ID and line["incident_id"] is None


def test_nan_in_incident_is_invalid_not_written(isolated_runs, backends):
    from incident import store

    srcs = Sources(kube=backends.kube, jaeger=backends.jaeger, git=backends.git)
    incident, meta = build_incident("inc-0123456789ab", [normalize_alert(raw())], srcs, now_utc())
    incident["trace_pointers"] = [{**incident["trace_pointers"][0], "duration_ms": float("nan")}]
    assert store.write_incident(isolated_runs, incident, meta, "inc-0123456789ab") is None
    folder = isolated_runs / "inc-0123456789ab"
    assert not (folder / "incident.json").exists()
    assert "NaN" in (folder / "incident.invalid.error.txt").read_text()
