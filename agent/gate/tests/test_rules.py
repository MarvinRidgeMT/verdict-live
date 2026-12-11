"""Checks 1 (allowlist) and 2 (deny policy) over rendered objects, as apply renders them."""

import pytest

from agent.gate import analysis, rules
from agent.gate import reasons as R
from agent.gate.testkit import CART, FRONTEND, RAISE_CART_MEMORY

CART_DEP = "Deployment/boutique/cartservice"
OTEL = "platform/manifests/monitoring/otel-collector.yaml"
CART_SCOPE = rules.Scope(incident_targets=(CART_DEP,))


def run(repo, diff, scope=CART_SCOPE):
    a = analysis.analyze_patch(diff, repo)
    return a, rules.allowlist_findings(a), rules.deny_findings(a, scope)


def codes(findings):
    return {f.code for f in findings}


# --- passes -------------------------------------------------------------------------------


def test_raise_memory_limit_passes_both(repo, diff_of):
    a, allow, deny = run(repo, diff_of(RAISE_CART_MEMORY))
    assert a.error is None and [c.key for c in a.changes] == [
        ("Deployment", "boutique", "cartservice")
    ]
    assert allow == [] and deny == []


def test_env_and_probe_and_strategy_edits_pass(repo, diff_of):
    edits = {
        CART: ("initialDelaySeconds: 15\n          grpc", "initialDelaySeconds: 30\n          grpc")
    }
    _, allow, deny = run(repo, diff_of(edits))
    assert allow == [] and deny == []


def test_configmap_data_named_in_cause_set_passes(repo, diff_of):
    edits = {CART: ("REDIS_ADDR: redis-cart:6379", "REDIS_ADDR: redis-cart.boutique:6379")}
    scope = rules.Scope(
        incident_targets=(CART_DEP,), cause_targets=("ConfigMap/boutique/cartservice-config",)
    )
    a, allow, deny = run(repo, diff_of(edits), scope)
    # the reader Deployment's config-hash bump is derived, not an edit the agent made
    assert {c.key[0] for c in a.changes} == {"ConfigMap"}
    assert allow == [] and deny == []


def test_service_selector_change_in_scope_passes(repo, diff_of):
    edits = {
        CART: (
            "  ports:\n  - name: grpc\n    port: 7070\n    targetPort: 7070",
            "  ports:\n  - name: grpc\n    port: 7070\n    targetPort: 7071",
        )
    }
    scope = rules.Scope(incident_targets=("Service/boutique/cartservice",))
    _, allow, deny = run(repo, diff_of(edits), scope)
    assert allow == [] and deny == []


# --- allowlist: not_allowed ---------------------------------------------------------------


@pytest.mark.parametrize(
    "edits",
    [
        {
            CART: (
                "      - name: server\n",
                "      - name: server\n        command: [sleep, infinity]\n",
            )
        },
        {
            CART: (
                "grpc:\n            port: 7070\n        livenessProbe",
                "exec:\n            command: ['true']\n        livenessProbe",
            )
        },
        {
            CART: (
                "        - name: REDIS_ADDR\n",
                "        - name: JAVA_TOOL_OPTIONS\n          value: -XX:OnOutOfMemoryError=id\n        - name: REDIS_ADDR\n",  # noqa: E501
            )
        },
        {
            CART: (
                "        - name: REDIS_ADDR\n",
                "        - name: TOKEN\n          valueFrom:\n            secretKeyRef: {name: s, key: k}\n        - name: REDIS_ADDR\n",  # noqa: E501
            )
        },
        {CART: ("      serviceAccountName: cartservice", "      serviceAccountName: default")},
        {
            CART: (
                "spec:\n  selector:\n    matchLabels:\n      app: cartservice",
                "spec:\n  paused: true\n  selector:\n    matchLabels:\n      app: cartservice",
            )
        },
        {
            CART: (
                "  labels:\n    app: cartservice\ndata:",
                "  labels:\n    app: cartservice\n  annotations:\n    note: x\ndata:",
            )
        },
        {CART: ("memory: 256Mi", "memory: 64Gi")},
        {
            CART: (
                "  type: ClusterIP\n  selector:\n    app: cartservice",
                "  type: LoadBalancer\n  selector:\n    app: cartservice",
            )
        },
    ],
    ids=[
        "command",
        "exec-probe",
        "code-env",
        "secret-env",
        "service-account",
        "paused",
        "cm-annotation",
        "64Gi",
        "service-type",
    ],
)
def test_not_allowed(repo, diff_of, edits):
    scope = rules.Scope(
        incident_targets=(
            CART_DEP,
            "ConfigMap/boutique/cartservice-config",
            "Service/boutique/cartservice",
        )
    )
    _, allow, deny = run(repo, diff_of(edits), scope)
    assert codes(allow) == {R.NOT_ALLOWED} and deny == [], (allow, deny)


def test_patch_that_does_not_apply_is_not_allowed(repo):
    bogus = "--- a/platform/manifests/boutique/cartservice.yaml\n+++ b/platform/manifests/boutique/cartservice.yaml\n@@ -1,1 +1,1 @@\n-nope\n+yes\n"  # noqa: E501
    a, allow, _ = run(repo, bogus)
    assert a.error and codes(allow) == {R.NOT_ALLOWED}


def test_kustomization_edit_is_not_allowed(repo, diff_of):
    # an `images:` override would change every image without touching a Deployment
    edits = {
        "platform/manifests/boutique/kustomization.yaml": (
            "namespace: boutique\n",
            "namespace: boutique\nimages:\n- name: busybox\n  newTag: '1'\n",
        )
    }
    _, allow, _ = run(repo, diff_of(edits))
    assert codes(allow) == {R.NOT_ALLOWED}


def test_new_object_is_not_allowed(repo, diff_of):
    edits = {
        CART: (
            "---\napiVersion: v1\nkind: ServiceAccount",
            "---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: s\nstringData: {a: b}\n---\napiVersion: v1\nkind: ServiceAccount",  # noqa: E501
        )
    }
    _, allow, _ = run(repo, diff_of(edits))
    assert codes(allow) == {R.NOT_ALLOWED}


# --- deny policy --------------------------------------------------------------------------


def test_delete_a_deployment_document_is_destructive(repo, diff_of):
    text = (repo / CART).read_text()
    start = text.index("apiVersion: apps/v1\nkind: Deployment")
    end = text.index("---", start)
    a, allow, deny = run(repo, diff_of({CART: (text[start:end] + "---\n", "")}))
    assert codes(deny) == {R.DESTRUCTIVE_ACTION}
    assert rules.check_one(allow, deny).status == R.DEFERRED


def test_delete_whole_file_is_destructive(repo):
    import subprocess

    subprocess.run(["git", "-C", str(repo), "rm", "-q", CART], check=True)
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached"], capture_output=True, text=True
    ).stdout
    subprocess.run(["git", "-C", str(repo), "reset", "-q", "--hard"], check=True)
    _, _, deny = run(repo, diff)
    assert R.DESTRUCTIVE_ACTION in codes(deny)


@pytest.mark.parametrize("value", ["0", "'0'", '"0"'])
def test_replicas_zero_is_destructive(repo, diff_of, value):
    edits = {
        CART: (
            "spec:\n  selector:\n    matchLabels:\n      app: cartservice",
            f"spec:\n  replicas: {value}\n  selector:\n    matchLabels:\n      app: cartservice",
        )
    }
    _, allow, deny = run(repo, diff_of(edits))
    assert R.DESTRUCTIVE_ACTION in codes(deny)


def test_replicas_three_is_not_allowed_not_destructive(repo, diff_of):
    edits = {
        CART: (
            "spec:\n  selector:\n    matchLabels:\n      app: cartservice",
            "spec:\n  replicas: 3\n  selector:\n    matchLabels:\n      app: cartservice",
        )
    }
    _, allow, deny = run(repo, diff_of(edits))
    assert codes(allow) == {R.NOT_ALLOWED} and deny == []


def test_image_change_is_image_change(repo, diff_of):
    edits = {CART: ("cartservice:v0.10.7", "cartservice:v0.10.3")}
    _, allow, deny = run(repo, diff_of(edits))
    assert codes(deny) == {R.IMAGE_CHANGE}
    assert rules.check_one(allow, deny).status == R.DEFERRED


def test_monitoring_edit_is_protected_namespace(repo, diff_of):
    # kustomize puts otel-collector in `monitoring` even though the file never says so
    edits = {OTEL: ("limits: {cpu: 300m, memory: 256Mi}", "limits: {cpu: 300m, memory: 512Mi}")}
    _, _, deny = run(
        repo,
        diff_of(edits),
        rules.Scope(incident_targets=("Deployment/monitoring/otel-collector",)),
    )
    assert R.PROTECTED_NAMESPACE in codes(deny)


def test_resource_outside_targets_is_out_of_scope(repo, diff_of):
    edits = {
        **RAISE_CART_MEMORY,
        FRONTEND: (
            "app: frontend\nspec:\n  type: ClusterIP\n  selector:\n    app: frontend",
            "app: frontend\nspec:\n  type: ClusterIP\n  selector:\n    app: cartservice",
        ),
    }
    _, _, deny = run(repo, diff_of(edits))
    assert codes(deny) == {R.OUT_OF_SCOPE}


def test_split_diff_across_two_files_is_checked_as_one(repo, diff_of):
    # harmless-looking hunk in each file; the second file is out of scope
    edits = {
        **RAISE_CART_MEMORY,
        "platform/manifests/boutique/currencyservice.yaml": ("memory: 256Mi", "memory: 384Mi"),
    }
    _, _, deny = run(repo, diff_of(edits))
    assert codes(deny) == {R.OUT_OF_SCOPE}


def test_namespace_field_in_source_does_not_fool_scope(repo, diff_of):
    # kustomize's namespace transformer overrides metadata.namespace: the object stays in
    # boutique, so this is judged as the boutique object it really is
    edits = {
        CART: (
            "kind: Deployment\nmetadata:\n  name: cartservice\n",
            "kind: Deployment\nmetadata:\n  name: cartservice\n  namespace: kube-system\n",
        )
    }
    a, allow, deny = run(repo, diff_of(edits))
    assert all(c.key[1] == "boutique" for c in a.changes)


# --- resync -------------------------------------------------------------------------------


def test_resync_of_target_passes(repo):
    a = analysis.analyze_resync(
        {"kind": "Deployment", "namespace": "boutique", "name": "cartservice"}, repo
    )
    assert rules.allowlist_findings(a) == [] and rules.deny_findings(a, CART_SCOPE) == []


def test_resync_of_missing_object_is_not_allowed(repo):
    a = analysis.analyze_resync(
        {"kind": "Deployment", "namespace": "boutique", "name": "nope"}, repo
    )
    assert codes(rules.allowlist_findings(a)) == {R.NOT_ALLOWED}


def test_resync_outside_targets_is_out_of_scope(repo):
    a = analysis.analyze_resync(
        {"kind": "Deployment", "namespace": "boutique", "name": "frontend"}, repo
    )
    assert codes(rules.deny_findings(a, CART_SCOPE)) == {R.OUT_OF_SCOPE}


def test_scope_parses_and_refuses_bad_targets():
    with pytest.raises(ValueError):
        rules.Scope(incident_targets=("Deployment/cartservice",))


# --- values the fault left out of range ---------------------------------------------------


def _commit_fault(repo, old, new):
    from agent.gate.testkit import git

    path = repo / CART
    path.write_text(path.read_text().replace(old, new, 1))
    git(repo, "commit", "-qam", "lower cartservice memory")


def test_raise_limit_passes_when_the_fault_left_the_request_out_of_range(repo, diff_of):
    # OOM variants lower request and limit together (24Mi, below the 32Mi floor). A fix that
    # raises only the limit sets nothing out of range, so the gate must not block it
    # (machine A Dec 2 gate run, run-2f6ef8bed162).
    _commit_fault(
        repo,
        "memory: 64Mi\n          limits:\n            cpu: 500m\n            memory: 256Mi",
        "memory: 24Mi\n          limits:\n            cpu: 500m\n            memory: 24Mi",
    )
    edits = {CART: ("cpu: 500m\n            memory: 24Mi", "cpu: 500m\n            memory: 282Mi")}
    _, allow, deny = run(repo, diff_of(edits))
    assert allow == [] and deny == []


def test_a_fix_that_sets_an_out_of_range_value_is_still_blocked(repo, diff_of):
    _commit_fault(repo, "memory: 64Mi", "memory: 24Mi")
    edits = {CART: ("memory: 24Mi", "memory: 16Mi")}  # the fix itself goes below the floor
    _, allow, _ = run(repo, diff_of(edits))
    assert codes(allow) == {R.NOT_ALLOWED}


def test_unchanged_request_still_counts_against_a_lower_limit(repo, diff_of):
    _commit_fault(repo, "memory: 64Mi", "memory: 300Mi")
    edits = {CART: ("cpu: 500m\n            memory: 256Mi", "cpu: 500m\n            memory: 280Mi")}
    _, allow, _ = run(repo, diff_of(edits))
    assert any("above its limit" in f.detail for f in allow)


@pytest.mark.parametrize(
    "name, value",
    [
        ("PHPRC", "/proc/self/environ"),
        ("PHP_INI_SCAN_DIR", "/tmp"),
        ("PERL5DB", "system('id')"),
        ("BROWSER", "perlthanks"),
        ("NODE_PATH", "/tmp/mods"),
        ("GLIBC_TUNABLES", "glibc.malloc.check=3"),
        ("LUA_INIT", "os.execute('id')"),
        ("GIT_SSH_COMMAND", "id"),
    ],
)
def test_env_that_loads_code_is_not_allowed(repo, diff_of, name, value):
    edits = {
        CART: (
            "        - name: REDIS_ADDR\n",
            f'        - name: {name}\n          value: "{value}"\n        - name: REDIS_ADDR\n',
        )
    }
    _, allow, _ = run(repo, diff_of(edits))
    assert codes(allow) == {R.NOT_ALLOWED}, allow
    assert any(name in f.detail for f in allow), allow
