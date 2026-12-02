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
    assert any("forbidden field" in p or "not allowed" in p for p in problems)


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


FRONTEND_PATH = "platform/manifests/boutique/frontend.yaml"
FRONTEND = "Deployment/boutique/frontend"


@pytest.fixture
def frontend_repo(repo):
    shutil.copy(FIXTURES / "manifests" / "frontend.yaml", repo / FRONTEND_PATH)
    return repo


def edit(repo, rel, old, new):
    text = (repo / rel).read_text()
    assert old in text, old
    return diff(repo, rel, text.replace(old, new, 1))


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("cartservice:7070", "evil:7070", "not the target"),  # ConfigMap in the same file
        (
            "name: frontend-external\n",
            "name: frontend-external\n  annotations: {a: b}\n",
            "not the target",
        ),
        (
            "      - name: server\n",
            "      - name: server\n        command: [sh, -c, x]\n",
            "not allowed",
        ),
        (
            "        - containerPort: 8080\n",
            "        - containerPort: 8080\n          hostPort: 80\n",
            "not allowed",
        ),
    ],
)
def test_structural_check_rejects_edits_outside_the_allowed_fields(frontend_repo, old, new, why):
    problems = validate_patch(edit(frontend_repo, FRONTEND_PATH, old, new), frontend_repo, FRONTEND)
    assert any(why in p for p in problems), problems


def test_structural_check_allows_a_resource_change_on_the_target(frontend_repo):
    text = (frontend_repo / FRONTEND_PATH).read_text()
    old = next(ln for ln in text.splitlines() if ln.strip().startswith("memory:"))
    patch = edit(frontend_repo, FRONTEND_PATH, old, old.split(":")[0] + ": 512Mi")
    assert validate_patch(patch, frontend_repo, FRONTEND) == []


def test_image_change_only_for_bad_image_tag_and_same_repository(frontend_repo):
    text = (frontend_repo / FRONTEND_PATH).read_text()
    image = next(ln for ln in text.splitlines() if ln.strip().startswith("image:"))
    repo_part = image.rsplit(":", 1)[0]
    retag = edit(frontend_repo, FRONTEND_PATH, image, f"{repo_part}:v0.10.6")
    assert validate_patch(retag, frontend_repo, FRONTEND)  # other labels: image is off limits
    assert validate_patch(retag, frontend_repo, FRONTEND, cause_label="bad_image_tag") == []
    other = edit(frontend_repo, FRONTEND_PATH, image, image.split("image:")[0] + "image: evil/x:1")
    assert validate_patch(other, frontend_repo, FRONTEND, cause_label="bad_image_tag")


def test_env_from_a_secret_is_rejected(frontend_repo):
    patch = edit(
        frontend_repo,
        FRONTEND_PATH,
        "        env:\n",
        "        env:\n        - name: X\n          valueFrom:\n            secretKeyRef:"
        " {name: s, key: k}\n",
    )
    assert any("secret" in p for p in validate_patch(patch, frontend_repo, FRONTEND))


def test_a_new_secret_reference_is_rejected_even_if_one_exists(frontend_repo):
    """Codex #5: compare secret references structurally, not by substring."""
    from agent.tier1.patch_scope import check_target

    def dep(env):
        return {"spec": {"template": {"spec": {"containers": [{"name": "server", "env": env}]}}}}

    old = [{"name": "A", "valueFrom": {"secretKeyRef": {"name": "s1", "key": "k"}}}]
    new = old + [{"name": "B", "valueFrom": {"secretKeyRef": {"name": "s2", "key": "k"}}}]
    assert any("secret" in p for p in check_target(dep(old), dep(new), "Deployment", None))
    assert (
        check_target(dep(old), dep(old + [{"name": "C", "value": "1"}]), "Deployment", None) == []
    )


# ---------------------------------------------------------------- drift: resync and adoption

KUSTOMIZATION = "platform/manifests/boutique/kustomization.yaml"


class ObjTelemetry:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, kind, name, namespace):
        from agent.tier1.observe import Lookup

        obj = self.objects.get(f"{kind}/{namespace}/{name}")
        return Lookup("ok", obj) if obj is not None else Lookup("not_found", None)

    def prom_instant(self, q):
        return None

    def now(self):
        return None


def _cart_live(repo, mutate):
    import copy

    import yaml as _yaml

    docs = list(_yaml.safe_load_all((repo / CART_PATH).read_text()))
    dep = copy.deepcopy(next(d for d in docs if d and d.get("kind") == "Deployment"))
    mutate(dep)
    return dep


ENV_CAUSE = Candidate(
    cause_label="missing_env_var",
    target="Deployment/boutique/cartservice",
    service="cartservice",
    supporting=frozenset({"ev-000000000001"}),
    contradicting=frozenset(),
)


def test_drift_in_the_causes_fields_is_a_resync_without_a_model_call(ctx, repo):
    def drop_env(dep):
        dep["spec"]["template"]["spec"]["containers"][0]["env"] = []

    tel = ObjTelemetry({"Deployment/boutique/cartservice": _cart_live(repo, drop_env)})
    llm = ScriptedLlm([])
    out = propose(ctx, llm, clock(), ENV_CAUSE, repo, (), telemetry=tel)
    assert isinstance(out, Proposal) and out.action == "resync" and out.diff == ""
    assert out.target == {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
    assert out.verify_contract == "crashloop_env" and "env" in out.rationale
    assert llm.calls == []


def test_drift_elsewhere_still_takes_the_patch_path(ctx, repo):
    def shrink(dep):
        dep["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "8Mi"

    tel = ObjTelemetry({"Deployment/boutique/cartservice": _cart_live(repo, shrink)})
    llm = ScriptedLlm(
        [
            llm_result({"patch": "", "target_resource": "x/y/z", "rationale": ""}),
            llm_result({"patch": "", "target_resource": "x/y/z", "rationale": ""}),
        ]
    )
    out = propose(ctx, llm, clock(), ENV_CAUSE, repo, (), telemetry=tel)
    assert isinstance(out, AskHuman) and out.reason == "invalid_patch" and len(llm.calls) == 2


LIVE_NETPOL = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {
        "name": "productcatalogservice",
        "namespace": "boutique",
        "uid": "u-1",
        "resourceVersion": "42",
        "managedFields": [{"x": 1}],
        "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{}"},
    },
    "spec": {
        "podSelector": {"matchLabels": {"app": "productcatalogservice"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                "ports": [{"port": 3555, "protocol": "TCP"}],
            }
        ],
    },
}
FIXED_NETPOL_YAML = """apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: productcatalogservice
  namespace: boutique
spec:
  podSelector:
    matchLabels:
      app: productcatalogservice
  policyTypes: [Ingress]
  ingress:
  - from:
    - podSelector:
        matchLabels:
          app: frontend
    ports:
    - port: 3550
      protocol: TCP
"""


@pytest.fixture
def adopt_repo(repo):
    (repo / NETPOL_PATH).unlink()  # the policy exists only in the cluster
    (repo / KUSTOMIZATION).write_text(
        "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: boutique\n"
        "resources:\n  - cartservice.yaml\n"
    )
    return repo


def adopt_answer(manifest=FIXED_NETPOL_YAML):
    return {"manifest": manifest, "rationale": "restore port 3550"}


def test_an_object_only_in_the_cluster_is_adopted_into_git(ctx, adopt_repo):
    import subprocess

    tel = ObjTelemetry({UPSTREAM: LIVE_NETPOL})
    llm = ScriptedLlm([llm_result(adopt_answer())])
    out = propose(ctx, llm, clock(), CAUSE, adopt_repo, (), telemetry=tel)
    assert isinstance(out, Proposal) and out.action == "adopt"
    new_rel = "platform/manifests/boutique/networkpolicy-productcatalogservice.yaml"
    # git-format, as the gate (S3) parses it: `diff --git` sections, new file mode
    assert f"diff --git a/{new_rel} b/{new_rel}\nnew file mode 100644\n--- /dev/null\n" in out.diff
    assert f"diff --git a/{KUSTOMIZATION} b/{KUSTOMIZATION}\n--- a/{KUSTOMIZATION}\n" in out.diff
    from agent.gate.analysis import adopt_shape_problem

    assert adopt_shape_problem(out.diff, out.target) is None
    prompt = llm.calls[0]["prompt"]
    assert "3555" in prompt and "uid" not in prompt and "managedFields" not in prompt
    done = subprocess.run(
        ["git", "apply", "-"], input=out.diff, text=True, cwd=adopt_repo, capture_output=True
    )
    assert done.returncode == 0, done.stderr
    new = adopt_repo / "platform/manifests/boutique/networkpolicy-productcatalogservice.yaml"
    assert "port: 3550" in new.read_text()
    assert "networkpolicy-productcatalogservice.yaml" in (adopt_repo / KUSTOMIZATION).read_text()


@pytest.mark.parametrize(
    ("manifest", "why"),
    [
        (FIXED_NETPOL_YAML.replace("name: productcatalogservice\n", "name: other\n", 1), "target"),
        (
            FIXED_NETPOL_YAML.replace(
                "  namespace: boutique\n", "  namespace: boutique\n  labels: {x: y}\n"
            ),
            "not allowed",
        ),
        (FIXED_NETPOL_YAML + "---\nkind: ConfigMap\nmetadata: {name: c}\n", "one object"),
    ],
)
def test_bad_adoptions_are_rejected(ctx, adopt_repo, manifest, why):
    tel = ObjTelemetry({UPSTREAM: LIVE_NETPOL})
    llm = ScriptedLlm([llm_result(adopt_answer(manifest)), llm_result(adopt_answer(manifest))])
    out = propose(ctx, llm, clock(), CAUSE, adopt_repo, (), telemetry=tel)
    assert isinstance(out, AskHuman) and out.reason == "invalid_adoption"
    assert why in llm.calls[1]["prompt"]


def test_no_manifest_and_no_live_object_asks_a_human(ctx, adopt_repo):
    out = propose(ctx, ScriptedLlm([]), clock(), CAUSE, adopt_repo, (), telemetry=ObjTelemetry({}))
    assert isinstance(out, AskHuman) and out.reason == "no_manifest"


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        # P3/S3 adoption rules for a NetworkPolicy: podSelector/policyTypes/egress as live
        ("      app: productcatalogservice\n", "      app: other\n", "not allowed"),
        ("  policyTypes: [Ingress]\n", "  policyTypes: [Ingress, Egress]\n", "not allowed"),
        # ingress `from` peers: only non-empty podSelector.matchLabels
        (
            "    - podSelector:\n        matchLabels:\n          app: frontend\n",
            "    - ipBlock: {cidr: 0.0.0.0/0}\n",
            "peer",
        ),
        (
            "    - podSelector:\n        matchLabels:\n          app: frontend\n",
            "    - podSelector: {}\n",
            "peer",
        ),
        # integer ports, no endPort
        ("    - port: 3550\n", "    - port: grpc\n", "port"),
        ("    - port: 3550\n", "    - port: 3550\n      endPort: 3560\n", "endPort"),
    ],
)
def test_networkpolicy_adoption_follows_the_gate_rules(ctx, adopt_repo, old, new, why):
    manifest = FIXED_NETPOL_YAML.replace(old, new, 1)
    assert manifest != FIXED_NETPOL_YAML
    tel = ObjTelemetry({UPSTREAM: LIVE_NETPOL})
    llm = ScriptedLlm([llm_result(adopt_answer(manifest)), llm_result(adopt_answer(manifest))])
    out = propose(ctx, llm, clock(), CAUSE, adopt_repo, (), telemetry=tel)
    assert isinstance(out, AskHuman) and out.reason == "invalid_adoption"
    assert why in llm.calls[1]["prompt"]
