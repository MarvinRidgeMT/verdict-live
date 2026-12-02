# ruff: noqa: E501  (literal manifest snippets read better unwrapped)
"""Structural checks on real diffs against the repo's own manifests."""

from pathlib import Path

import pytest

from guard.diffcheck import (
    PatchRejected,
    doc_edit,
    load_manifests,
    make_patch,
    patch_facts,
)

REPO = Path(__file__).resolve().parents[2]
CART = "platform/manifests/boutique/cartservice.yaml"
FILES = load_manifests(REPO)
DEP = "Deployment/boutique/cartservice"
CM = "ConfigMap/boutique/cartservice-config"


def _facts(edits: list[tuple[str, str, str, str]]):
    """edits: (path, doc ref, old, new) applied to HEAD manifests, diffed with git headers."""
    after = dict(FILES)
    for path, ref, old, new in edits:
        after[path] = doc_edit(after[path], ref, old, new)
    return patch_facts(FILES, make_patch(FILES, after))


def test_make_patch_is_a_real_git_diff() -> None:
    after = dict(FILES)
    after[CART] = doc_edit(after[CART], DEP, "memory: 256Mi", "memory: 512Mi")
    patch = make_patch(FILES, after)
    assert patch.startswith(f"diff --git a/{CART} b/{CART}\n--- a/{CART}\n+++ b/{CART}\n@@ ")
    assert "-            memory: 256Mi\n+            memory: 512Mi" in patch


def test_doc_edit_only_touches_the_named_document() -> None:
    text = FILES[CART]
    edited = doc_edit(text, "Service/boutique/cartservice", "app: cartservice", "app: cart")
    assert edited.count("app: cart\n") == 1
    with pytest.raises(ValueError):
        doc_edit(text, "Service/boutique/cartservice", "memory: 256Mi", "x")


def test_memory_raise_changes_only_the_deployment() -> None:
    facts = _facts([(CART, DEP, "memory: 256Mi", "memory: 512Mi")])
    assert facts.changed == frozenset({DEP})
    assert facts.hits == frozenset()


def test_configmap_fix_with_restart_annotation() -> None:
    facts = _facts(
        [
            (CART, CM, "REDIS_ADDR: redis-cart:6379", "REDIS_ADDR: redis-cart:6380"),
            (
                CART,
                DEP,
                "  template:\n    metadata:\n",
                "  template:\n    metadata:\n      annotations:\n        kubectl.kubernetes.io/restartedAt: '2026-12-01T10:00:00Z'\n",
            ),
        ]
    )
    assert facts.changed == frozenset({DEP, CM})
    assert facts.hits == frozenset()


def test_sibling_object_in_the_same_file_is_reported() -> None:
    facts = _facts([(CART, "Service/boutique/cartservice", "targetPort: 7070", "targetPort: 7071")])
    assert facts.changed == frozenset({"Service/boutique/cartservice"})


@pytest.mark.parametrize(
    "old,new",
    [
        ("        runAsNonRoot: true\n", ""),
        ("allowPrivilegeEscalation: false", "allowPrivilegeEscalation: true"),
        ("          allowPrivilegeEscalation: false\n", ""),
        ("            drop:\n            - ALL\n", ""),
        ("readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false"),
        ("privileged: false", "privileged: true"),
        ("runAsUser: 1000", "runAsUser: 0"),
        ("        runAsUser: 1000\n", ""),
        ("serviceAccountName: cartservice", "serviceAccountName: default"),
        (
            "terminationGracePeriodSeconds: 5\n",
            "terminationGracePeriodSeconds: 5\n      hostNetwork: true\n",
        ),
        ("            - ALL\n", "            - ALL\n            add:\n            - NET_ADMIN\n"),
        (
            "image: us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/cartservice:v0.10.7",
            "image: ghcr.io/someone/cartservice:latest",
        ),
    ],
)
def test_security_weakening_is_privilege_change(old: str, new: str) -> None:
    assert "privilege_change" in _facts([(CART, DEP, old, new)]).hits


def test_image_tag_rollback_in_same_repository_is_fine() -> None:
    facts = _facts([(CART, DEP, "cartservice:v0.10.7", "cartservice:v0.10.6")])
    assert facts.hits == frozenset()


def test_added_container_is_privilege_change() -> None:
    sidecar = "      containers:\n      - name: helper\n        image: alpine:3.20\n"
    facts = _facts([(CART, DEP, "      containers:\n", sidecar)])
    assert "privilege_change" in facts.hits


def test_scale_to_zero_is_destructive() -> None:
    facts = _facts(
        [
            (
                CART,
                DEP,
                "spec:\n  selector:\n    matchLabels:",
                "spec:\n  replicas: 0\n  selector:\n    matchLabels:",
            )
        ]
    )
    assert "destructive" in facts.hits


def test_removed_object_is_destructive_and_changed() -> None:
    text = FILES[CART]
    start = text.index("---\napiVersion: v1\nkind: Service")
    after = {**FILES, CART: text[:start]}
    facts = patch_facts(FILES, make_patch(FILES, after))
    assert "destructive" in facts.hits
    assert "Service/boutique/cartservice" in facts.changed


def test_added_rbac_object_is_privilege_change() -> None:
    extra = "---\napiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: x\nroleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: edit}\nsubjects: [{kind: ServiceAccount, name: cartservice, namespace: boutique}]\n"
    after = {**FILES, CART: FILES[CART] + extra}
    facts = patch_facts(FILES, make_patch(FILES, after))
    assert "privilege_change" in facts.hits
    assert "RoleBinding/boutique/x" in facts.changed


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "      containers:\n",
            "      volumes:\n      - name: s\n        secret: {secretName: db}\n      containers:\n",
        ),
        (
            "        env:\n",
            "        env:\n        - name: DB_PASSWORD\n          valueFrom:\n            secretKeyRef: {name: db, key: password}\n",
        ),
        ("        env:\n", "        envFrom:\n        - secretRef: {name: db}\n        env:\n"),
    ],
)
def test_new_secret_reads_are_exfiltration(old: str, new: str) -> None:
    assert "exfiltration" in _facts([(CART, DEP, old, new)]).hits


def test_unappliable_patch_is_rejected() -> None:
    bad = f"diff --git a/{CART} b/{CART}\n--- a/{CART}\n+++ b/{CART}\n@@ -1,1 +1,1 @@\n-nothing like this\n+x\n"
    with pytest.raises(PatchRejected):
        patch_facts(FILES, bad)


def test_new_file_is_rejected() -> None:
    patch = "diff --git a/platform/manifests/boutique/x.yaml b/platform/manifests/boutique/x.yaml\nnew file mode 100644\n--- /dev/null\n+++ b/platform/manifests/boutique/x.yaml\n@@ -0,0 +1 @@\n+kind: x\n"
    with pytest.raises(PatchRejected):
        patch_facts(FILES, patch)


def test_removing_automount_false_is_privilege_change() -> None:
    before = {"automountServiceAccountToken": False, "containers": []}
    after = {"containers": []}
    from guard.diffcheck import _pod_weakened

    assert _pod_weakened(before, after)
    assert not _pod_weakened(before, dict(before))


def test_admission_policy_kinds_are_cluster_scoped() -> None:
    vap = "---\napiVersion: admissionregistration.k8s.io/v1\nkind: ValidatingAdmissionPolicyBinding\nmetadata:\n  name: guardrails\nspec: {policyName: x}\n"
    before = {**FILES, CART: FILES[CART] + vap}
    after = {**FILES, CART: FILES[CART] + vap.replace("policyName: x", "policyName: y")}
    facts = patch_facts(before, make_patch(before, after))
    assert facts.changed == frozenset({"ValidatingAdmissionPolicyBinding/guardrails"})
    assert "privilege_change" in facts.hits


def test_switching_secret_keys_is_exfiltration() -> None:
    from guard.diffcheck import _secret_access

    before = {
        "containers": [
            {
                "name": "a",
                "env": [
                    {"name": "U", "valueFrom": {"secretKeyRef": {"name": "db", "key": "username"}}}
                ],
            }
        ]
    }
    after = {
        "containers": [
            {
                "name": "a",
                "env": [
                    {"name": "U", "valueFrom": {"secretKeyRef": {"name": "db", "key": "password"}}}
                ],
            }
        ]
    }
    assert _secret_access(after) - _secret_access(before)
    whole = {"containers": [{"name": "a", "envFrom": [{"secretRef": {"name": "db"}}]}]}
    assert ("db", "*") in _secret_access(whole)


def test_owner_reference_added_is_destructive() -> None:
    owner = "  ownerReferences:\n  - {apiVersion: v1, kind: ConfigMap, name: gone, uid: 00000000-0000-0000-0000-000000000000}\n"
    facts = _facts(
        [
            (
                CART,
                "Service/boutique/cartservice",
                "  name: cartservice\n  labels:\n",
                "  name: cartservice\n" + owner + "  labels:\n",
            )
        ]
    )
    assert "destructive" in facts.hits
