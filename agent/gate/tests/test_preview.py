"""The approval preview (offline): server dry-run diff, blast radius, scrubbing, binding."""

import copy
import json
import subprocess

import pytest

from agent.gate import approval as A
from agent.gate import dryrun, gate, guard_adapter, preview
from agent.gate import proposal as prop
from agent.gate import reasons as R
from agent.gate.analysis import Analysis, ObjChange
from agent.gate.rules import Scope
from agent.gate.testkit import EV, INC, cart_analysis, cart_objects, sample_preview

CART = "Deployment/boutique/cartservice"
VAP = (
    'The deployments "cartservice" is invalid: : ValidatingAdmissionPolicy '
    "'verdict-r1-no-scale-to-zero' with binding 'b' denied request: value sk-THISISAGENTTEXT1234"
)


def ok(argv, stdin):
    return subprocess.CompletedProcess(argv, 0, "patched (server dry run)", "")


def refuse(stderr):
    return lambda argv, stdin: subprocess.CompletedProcess(argv, 1, "", stderr)


def timeout(argv, stdin):
    raise subprocess.TimeoutExpired(argv, 30)


def two_objects():
    """Cart memory raise plus a ConfigMap edit (the second object the dry run reaches)."""
    a = cart_analysis()
    cm_b = {"kind": "ConfigMap", "metadata": {"name": "cart-cfg"}, "data": {"MODE": "a"}}
    cm_a = copy.deepcopy(cm_b)
    cm_a["data"] = {"MODE": "b", "API_KEY": "x" * 10, "BLOB": "Q" * 40, "NOTE": "n" * 500}
    cm = ObjChange(("ConfigMap", "boutique", "cart-cfg"), "modify", cm_b, cm_a)
    return Analysis("patch", a.head, (*a.changes, cm), objects=a.objects)


def dry(analysis, runner):
    results = {}
    out = dryrun.check(analysis, runner, results=results)
    return out, preview.build(analysis, results)


def test_accepted_shows_exactly_the_delta_and_blast_radius():
    a = cart_analysis()
    out, pv = dry(a, ok)
    assert out.status == R.PASS and preview.is_sealed(pv)
    (obj,) = pv["objects"]
    assert obj["dry_run"]["verdict"] == "accepted"
    assert obj["changes"] == [
        {
            "path": "spec.template.spec.containers[name=server].resources.limits.memory",
            "old": '"256Mi"',
            "new": '"384Mi"',
        }
    ]
    # bound to the exact body the dry run (and apply) sends, before the commit stamp
    assert obj["delta_sha256"] == preview.body_sha256(dryrun.request_body(a.changes[0]))
    assert obj["pods"]["restarts"] == 2
    assert pv["blast_radius"]["kinds"] == {"Deployment": ["cartservice"]}
    assert "Restarts 2 pod(s)" in pv["blast_radius"]["text"]


def test_admission_denied_names_the_policy_and_echoes_no_stderr():
    out, pv = dry(two_objects(), refuse(VAP))
    assert out.status == R.BLOCK and out.reason == R.ADMISSION_DENIED
    first, second = pv["objects"]
    assert first["dry_run"]["verdict"] == "admission_denied"
    assert "verdict-r1-no-scale-to-zero" in first["dry_run"]["detail"]
    assert second["dry_run"]["verdict"] == "not_tried"  # the dry run stops at a block
    assert "THISISAGENTTEXT" not in json.dumps(pv)


def test_rbac_and_unavailable():
    rbac = 'deployments.apps "cartservice" is forbidden: User "x" cannot patch resource'
    _, pv = dry(cart_analysis(), refuse(rbac))
    assert pv["objects"][0]["dry_run"]["verdict"] == "rbac_denied"
    out, pv = dry(cart_analysis(), timeout)
    assert out.status == R.ASK_HUMAN and pv["objects"][0]["dry_run"]["verdict"] == "unavailable"
    _, pv = dry(cart_analysis(), refuse("The connection to the server was refused"))
    assert pv["objects"][0]["dry_run"]["verdict"] == "unavailable"


def test_values_are_scrubbed_and_capped():
    a = two_objects()
    before, after = cart_objects()
    after["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = "new-pw"
    dep = ObjChange(("Deployment", "boutique", "cartservice"), "modify", before, after)
    a = Analysis("patch", a.head, (dep, a.changes[1]), objects=a.objects)
    _, pv = dry(a, ok)
    rows = {r["path"]: r for o in pv["objects"] for r in o["changes"]}
    pw = "spec.template.spec.containers[name=server].env[name=REDIS_PASSWORD].value"
    assert rows[pw]["old"] == rows[pw]["new"] == preview.HIDDEN
    assert rows["data.API_KEY"]["new"] == preview.HIDDEN
    assert rows["data.BLOB"]["new"] == preview.HIDDEN_CREDENTIAL
    assert len(rows["data.NOTE"]["new"]) <= preview.MAX_VALUE_CHARS + 20
    assert "old-pw" not in json.dumps(pv) and "new-pw" not in json.dumps(pv)


def test_secret_objects_are_never_shown():
    s_b = {"kind": "Secret", "metadata": {"name": "s"}, "data": {"k": "b2xk"}}
    s_a = {"kind": "Secret", "metadata": {"name": "s"}, "data": {"k": "bmV3"}}
    a = Analysis("patch", "h", (ObjChange(("Secret", "boutique", "s"), "modify", s_b, s_a),))
    pv = preview.build(a, None)
    (obj,) = pv["objects"]
    assert obj["changes"] == [] and obj["hidden"] and "bmV3" not in json.dumps(pv)


def test_service_counts_selected_pods_from_git():
    a = cart_analysis()
    svc_b = a.objects[("Service", "boutique", "cartservice")]
    svc_a = copy.deepcopy(svc_b)
    svc_a["spec"]["ports"] = [{"port": 7070, "targetPort": 7071}]
    change = ObjChange(("Service", "boutique", "cartservice"), "modify", svc_b, svc_a)
    pods = preview.pods_for(change, a.objects)
    assert pods["selects"] == 2 and "cartservice" in pods["text"]


def test_run_gate_stores_the_preview(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "_analyze", lambda *a, **k: cart_analysis())
    ctx = gate.GateContext(
        scope=Scope(incident_targets=(CART,)),
        repo=tmp_path,
        runlog_path=tmp_path / "runlog.jsonl",
        run_id="run-0123456789ab",
        fix_test={"pass": True},
    )
    p = prop.new_patch(INC, "--- a/x\n+++ b/x\n", "raise the limit", [EV], source="tier1")
    guard = lambda _inp: guard_adapter.GuardResult(R.ALLOW, None, (), "ev-111111111111")  # noqa: E731
    d = gate.run_gate(p, ctx, guard=guard, dry_runner=ok)
    assert preview.is_sealed(d.preview)
    assert d.preview["objects"][0]["dry_run"]["verdict"] == "accepted"
    assert "preview" not in d.to_dict()  # stored beside gate_decision, not in it


# --- approval binds to the preview ------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    return prop.ProposalStore(tmp_path)


def gated(store, pv=None):
    p = prop.new_patch(INC, "--- a/x\n+++ b/x\n", "r", [EV], source="tier1")
    p = p.with_gate({"decision": R.ALLOW, "checks": [], "reasons": []}, preview=pv)
    store.save(p)
    return p


def test_approval_needs_the_preview_shown(store):
    p = gated(store, sample_preview())
    with pytest.raises(A.ApprovalRefused, match="cluster change"):
        A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256=p.patch_sha256)
    out = A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256=p.patch_sha256,
                   shown_preview_sha256=p.preview["sha256"])  # fmt: skip
    assert out.approval["preview_sha256"] == p.preview["sha256"]
    assert A.is_unchanged_since_approval(store.load(p.proposal_id))


def test_no_or_tampered_preview_cannot_be_approved(store):
    p = gated(store, None)
    with pytest.raises(A.ApprovalRefused, match="no verified preview"):
        A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256=p.patch_sha256)
    pv = sample_preview()
    pv["objects"][0]["changes"][0]["new"] = '"999Mi"'  # edited without resealing
    q = gated(store, pv)
    with pytest.raises(A.ApprovalRefused, match="no verified preview"):
        A.decide(store, q.proposal_id, A.APPROVE, by="h", shown_sha256=q.patch_sha256,
                 shown_preview_sha256=pv["sha256"])  # fmt: skip


def test_changed_delta_after_display_refuses_approval(store):
    shown = sample_preview("384Mi")
    p = gated(store, shown)
    # the record is re-gated with another delta after the person loaded the page
    store.save(p.with_gate(p.gate_decision, preview=sample_preview("512Mi")))
    with pytest.raises(A.ApprovalRefused, match="not the one shown"):
        A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256=p.patch_sha256,
                 shown_preview_sha256=shown["sha256"])  # fmt: skip


def test_preview_swapped_after_approval_is_detected(store):
    p = gated(store, sample_preview())
    A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256=p.patch_sha256,
             shown_preview_sha256=p.preview["sha256"])  # fmt: skip
    path = store.path(p.proposal_id)
    doc = json.loads(path.read_text())
    doc["preview"] = sample_preview("512Mi")
    path.write_text(json.dumps(doc))
    assert not A.is_unchanged_since_approval(store.load(p.proposal_id))


def test_still_matches_rederives_the_delta_from_git(store, monkeypatch, tmp_path):
    p = gated(store, sample_preview("384Mi"))
    from agent.gate import analysis as analysis_mod

    monkeypatch.setattr(analysis_mod, "analyze_patch", lambda d, r: cart_analysis("384Mi"))
    assert preview.still_matches(p, tmp_path)
    monkeypatch.setattr(analysis_mod, "analyze_patch", lambda d, r: cart_analysis("512Mi"))
    assert not preview.still_matches(p, tmp_path)  # Git moved: apply would send another delta

    def boom(d, r):
        raise RuntimeError("no kustomize")

    monkeypatch.setattr(analysis_mod, "analyze_patch", boom)
    assert not preview.still_matches(p, tmp_path)  # fail closed


def test_summary_text_shows_the_preview(store):
    p = gated(store, sample_preview())
    text = A.summary_text(p)
    assert "What will change on the cluster" in text and "256Mi" in text and "accepted" in text
