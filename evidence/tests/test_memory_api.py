"""Incident memory API for the report (request row 88): evidence.memory.add_incident."""

import copy
import json

import pytest

from evidence import memory
from evidence.config import REPO_ROOT

REPORT = json.loads((REPO_ROOT / "contracts/examples/report.example.json").read_text())


def _report(iid="inc-3f9a1c0b7e2d", top="memory_limit_too_low", outcome="fixed"):
    doc = copy.deepcopy(REPORT)
    doc["incident_id"] = iid
    doc["verdict"]["fields"]["causes"] = [
        {"cause_label": "cpu_limit_too_low", "score": 0.1},
        {"cause_label": top, "score": 0.8},
    ]
    doc["verdict"]["fields"]["outcome"] = outcome
    return doc


def _entries(store):
    return json.loads(store.read_text())["entries"]


def test_add_incident_stores_an_entry_by_incident_id(tmp_path):
    store = tmp_path / "memory-incidents.json"
    assert memory.add_incident(_report(), path=store) == "inc-3f9a1c0b7e2d"
    (entry,) = _entries(store)
    assert entry["id"] == "inc-3f9a1c0b7e2d"
    assert entry["cause"] == "memory_limit_too_low"  # highest score, not first listed
    assert entry["outcome"] == "fixed"
    assert set(entry) == {"id", "signature", "cause", "service", "outcome"}
    assert "cartservice" in entry["signature"] and len(entry["signature"]) <= 1000


def test_add_incident_upserts(tmp_path):
    store = tmp_path / "m.json"
    memory.add_incident(_report(outcome="fix_failed"), path=store)
    memory.add_incident(_report("inc-000000000001"), path=store)
    memory.add_incident(_report(outcome="fixed"), path=store)  # rerun of the first incident
    entries = _entries(store)
    assert [e["id"] for e in entries] == ["inc-3f9a1c0b7e2d", "inc-000000000001"]
    assert entries[0]["outcome"] == "fixed"


@pytest.mark.parametrize(
    "bad",
    [None, {}, {"incident_id": "not-an-id"}, {"incident_id": "inc-3f9a1c0b7e2d/../x"}],
)
def test_add_incident_refuses_a_document_without_a_valid_id(tmp_path, bad):
    with pytest.raises(ValueError):
        memory.add_incident(bad, path=tmp_path / "m.json")
    assert not (tmp_path / "m.json").exists()


def test_report_without_causes_is_stored_as_unknown(tmp_path):
    doc = _report()
    doc["verdict"]["fields"]["causes"] = []
    memory.add_incident(doc, path=tmp_path / "m.json")
    assert _entries(tmp_path / "m.json")[0]["cause"] == "unknown"


def test_load_pending_loads_the_queue_once_and_leaves_it(tmp_path):
    queue = tmp_path / "memory_pending.jsonl"
    lines = [
        json.dumps(_report()),
        "not json",
        json.dumps({"incident_id": "bad"}),
        json.dumps(_report("inc-000000000001")),
    ]
    queue.write_text("\n".join(lines) + "\n")
    store = tmp_path / "m.json"
    assert memory.load_pending(queue, store=store) == {"loaded": 2, "skipped": 2}
    assert memory.load_pending(queue, store=store) == {"loaded": 2, "skipped": 2}  # idempotent
    assert len(_entries(store)) == 2
    assert queue.read_text() == "\n".join(lines) + "\n"  # the report's queue is not ours to edit


def test_load_pending_without_a_queue_does_nothing(tmp_path):
    assert memory.load_pending(tmp_path / "none.jsonl", store=tmp_path / "m.json") == {
        "loaded": 0,
        "skipped": 0,
    }
    assert not (tmp_path / "m.json").exists()


def test_lookup_never_reads_runtime_incidents(tmp_path, monkeypatch):
    # Held-out runs must not see each other: lookup reads only the train index.
    monkeypatch.setattr(memory, "INCIDENTS_PATH", tmp_path / "m.json")
    memory.add_incident(_report())
    hits = memory.lookup("cartservice OOMKilled memory limit Affected services", k=10)
    assert all(h["memory_id"] != "inc-3f9a1c0b7e2d" for h in hits)
