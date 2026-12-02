import difflib
import shutil
from pathlib import Path

import pytest

from agent.tier1.cause_search import Candidate
from agent.tier1.clock import Tier1Clock
from agent.tier1.fix import propose, validate_patch
from agent.tier1.investigate import AskHuman
from agent.tier1.llm_port import ScriptedLlm
from agent.tier1.settings import Tier1Settings
from agent.tier1.tests.factories import FIXTURES, UPSTREAM, llm_result
from agent.types import Proposal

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
      protocol: TCP
"""
NETPOL_PATH = "platform/manifests/boutique/netpol-productcatalogservice.yaml"
CART_PATH = "platform/manifests/boutique/cartservice.yaml"


@pytest.fixture
def repo(tmp_path) -> Path:
    base = tmp_path / "platform" / "manifests" / "boutique"
    base.mkdir(parents=True)
    shutil.copy(FIXTURES / "manifests" / "cartservice.yaml", base / "cartservice.yaml")
    (tmp_path / NETPOL_PATH).write_text(NETPOL)
    return tmp_path


def diff(repo: Path, rel: str, new_text: str) -> str:
    old = (repo / rel).read_text().splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(old, new_text.splitlines(keepends=True), f"a/{rel}", f"b/{rel}")
    )


ALLOW_FRONTEND = NETPOL.replace(
    "          app: checkoutservice\n",
    "          app: checkoutservice\n    - podSelector:\n        matchLabels:\n"
    "          app: frontend\n",
)


def test_good_patch_passes(repo):
    assert validate_patch(diff(repo, NETPOL_PATH, ALLOW_FRONTEND), repo, UPSTREAM) == []


def test_patch_outside_manifests_rejected(repo):
    (repo / "README.md").write_text("hi\n")
    problems = validate_patch(diff(repo, "README.md", "bye\n"), repo, UPSTREAM)
    assert any("outside platform/manifests" in p for p in problems)


def test_patch_on_another_object_rejected(repo):
    text = (repo / CART_PATH).read_text().replace("memory: 64Mi", "memory: 80Mi", 1)
    problems = validate_patch(diff(repo, CART_PATH, text), repo, UPSTREAM)
    assert any("does not define the target" in p for p in problems)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("image: us-central1", "image: evil.example/x"),
        (
            "        resources:",
            "        securityContext:\n          privileged: true\n        resources:",
        ),
    ],
)
def test_forbidden_fields_rejected(repo, old, new):
    text = (repo / CART_PATH).read_text()
    assert old in text
    problems = validate_patch(
        diff(repo, CART_PATH, text.replace(old, new, 1)), repo, "Deployment/boutique/cartservice"
    )
    assert any("forbidden field" in p for p in problems)


def test_traversal_and_new_files_rejected(repo):
    bad = "--- /dev/null\n+++ b/platform/manifests/boutique/new.yaml\n@@ -0,0 +1 @@\n+x: 1\n"
    assert validate_patch(bad, repo, UPSTREAM)
    trav = "--- a/platform/manifests/../../etc/x\n+++ b/platform/manifests/../../etc/x\n"
    assert any("outside" in p or ".." in p for p in validate_patch(trav, repo, UPSTREAM))


def test_patch_that_does_not_apply_rejected(repo):
    stale = diff(repo, NETPOL_PATH, ALLOW_FRONTEND).replace("app: checkoutservice", "app: zzz")
    assert any("does not apply" in p for p in validate_patch(stale, repo, UPSTREAM))


def test_empty_patch_rejected(repo):
    assert validate_patch("", repo, UPSTREAM)


CAUSE = Candidate(
    cause_label="networkpolicy_blocks_dependency",
    target=UPSTREAM,
    service="productcatalogservice",
    supporting=frozenset({"ev-000000000001"}),
    contradicting=frozenset(),
)


def clock():
    return Tier1Clock(Tier1Settings(), now=lambda: 0.0)


def answer(repo, patch=None, target=UPSTREAM):
    return {
        "patch": patch if patch is not None else diff(repo, NETPOL_PATH, ALLOW_FRONTEND),
        "target_resource": target,
        "rationale": "allow frontend",
    }


def test_propose_returns_a_proposal(ctx, repo):
    llm = ScriptedLlm([llm_result(answer(repo))])
    out = propose(ctx, llm, clock(), CAUSE, repo, ("runbook: allow the caller",))
    assert isinstance(out, Proposal)
    assert out.target == {
        "kind": "NetworkPolicy",
        "name": "productcatalogservice",
        "namespace": "boutique",
    }
    assert out.cause_label == "networkpolicy_blocks_dependency"
    assert out.verify_contract == "netpol_cascade"
    assert out.evidence_ids and all(e.startswith("ev-") for e in out.evidence_ids)
    prompt = llm.calls[0]["prompt"]
    assert prompt.startswith("[clock] ") and "kind: NetworkPolicy" in prompt
    assert "runbook: allow the caller" in prompt and llm.calls[0]["max_turns"] == 6
    assert llm.calls[0]["allowed_tools"] == ()


def test_propose_retries_a_bad_patch_then_asks_human(ctx, repo):
    llm = ScriptedLlm(
        [
            llm_result(answer(repo, target="Deployment/boutique/frontend")),
            llm_result(answer(repo, patch="--- a/README.md\n+++ b/README.md\n")),
        ]
    )
    out = propose(ctx, llm, clock(), CAUSE, repo, ())
    assert isinstance(out, AskHuman) and out.reason == "invalid_patch"
    assert "target" in llm.calls[1]["prompt"]


def test_propose_without_a_manifest_asks_human(ctx, repo):
    (repo / NETPOL_PATH).unlink()
    out = propose(ctx, ScriptedLlm([]), clock(), CAUSE, repo, ())
    assert isinstance(out, AskHuman) and out.reason == "no_manifest"
