import json

import pytest

from agent.gate import proposal as prop

INC = "inc-0123456789ab"
EV = "ev-aaaaaaaaaaaa"
DIFF = "--- a/platform/manifests/boutique/cartservice.yaml\n+++ b/x\n"


def test_new_patch_has_opaque_id_sha_and_created_at():
    p = prop.new_patch(INC, DIFF, "raise the memory limit", [EV], source="tier1")
    assert prop.PROPOSAL_ID.fullmatch(p.proposal_id)
    assert p.action == "patch" and p.patch_sha256 == prop.sha256_text(DIFF)
    assert p.created_at.endswith("Z") and p.gate_decision is None and p.approval is None


def test_new_resync_validates_kind_and_name():
    p = prop.new_resync(INC, "Deployment", "cartservice", source="tier0")
    assert p.resync == {"kind": "Deployment", "namespace": "boutique", "name": "cartservice"}
    for kind, name in [
        ("Secret", "x"),
        ("Deployment", "--all"),
        ("Deployment", "foo -n kube-system"),
        ("Deployment", "Cart"),
        ("Deployment", ""),
        ("Deployment", "a" * 64),
    ]:
        with pytest.raises(ValueError):
            prop.new_resync(INC, kind, name, source="tier0")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"incident_id": "inc-../../etc"},
        {"incident_id": "inc-0123456789AB"},
        {"evidence_ids": ["ev-123"]},
        {"evidence_ids": ["inc-0123456789ab"]},
        {"source": "tier2"},
        {"diff": ""},
        {"diff": "x" * (prop.MAX_DIFF_BYTES + 1)},
        {"rationale": "x" * (prop.MAX_RATIONALE_CHARS + 1)},
    ],
)
def test_new_patch_refuses_bad_input(kwargs):
    args = {"incident_id": INC, "diff": DIFF, "rationale": "r", "evidence_ids": [EV]}
    args["source"] = kwargs.pop("source", "tier1")
    args.update(kwargs)
    with pytest.raises(ValueError):
        prop.new_patch(**args)


def test_store_round_trip_and_atomic_layout(tmp_path):
    store = prop.ProposalStore(tmp_path / "run")
    p = prop.new_patch(INC, DIFF, "r", [EV], source="tier1")
    path = store.save(p)
    assert path == tmp_path / "run" / "proposals" / f"{p.proposal_id}.json"
    assert store.load(p.proposal_id) == p
    doc = json.loads(path.read_text())
    assert set(prop.RECORD_FIELDS) <= set(doc)
    assert [x.proposal_id for x in store.list()] == [p.proposal_id]
    assert not list(path.parent.glob("*.tmp"))
    assert [s.run_dir for s in prop.find_stores(tmp_path)] == [tmp_path / "run"]


def test_store_refuses_path_tricks(tmp_path):
    store = prop.ProposalStore(tmp_path)
    for bad in ("../../x", "prop-0123456789ab/../../x", "prop-0123456789AB"):
        with pytest.raises(ValueError):
            store.load(bad)


def test_with_gate_and_approval_return_new_records():
    p = prop.new_patch(INC, DIFF, "r", [EV], source="tier1")
    g = p.with_gate({"decision": "allow", "checks": [], "reasons": []})
    a = g.with_approval({"decision": "approve"})
    assert p.gate_decision is None and g.gate_decision["decision"] == "allow"
    assert a.approval == {"decision": "approve"} and g.approval is None


def test_record_digest_changes_when_record_changes():
    p = prop.new_patch(INC, DIFF, "r", [EV], source="tier1")
    assert p.record_sha256() != p.with_gate({"decision": "allow"}).record_sha256()
