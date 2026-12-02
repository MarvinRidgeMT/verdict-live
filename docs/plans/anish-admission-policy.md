# ADD-04 Admission policy guardrails: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (chosen over
> subagent-driven: every task touches the one live cluster and must run serially under
> `scripts/with-cluster-lock`). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ValidatingAdmissionPolicies that hold `verdict-patcher` and `baseline-patcher` to
the ADD-04 rule set inside the API server, applied by `make sync`, with every denial in the
audit log under its rule name.

**Architecture:** One policy + binding per rule in `platform/manifests/policy/`, all matched
by `request.userInfo.username` (both accounts, same rules). Each policy computes its
violations as `variables`, its `validations` deny with `reason: Forbidden` (HTTP 403, so P5
counts it like an RBAC denial) and a `messageExpression`, and its `auditAnnotations` key
`verdict-rule` names the rule(s) that fired. Bindings use `validationActions: [Deny, Audit]`.
The Deployment allowlist is a real allowlist: `object` is dynamically typed in VAP CEL, so
`map.filter(k, ...)` iterates field names (checked live on 1.36.4, see Findings) and a
new Kubernetes field is denied by default instead of silently allowed.

**Tech stack:** Kubernetes 1.36.4 (kind), admissionregistration.k8s.io/v1, CEL with
optionals (`.?f`, `orValue`) and the Kubernetes list library (`sum`). Python 3.12 + pytest
for tests; kubectl with `--as` impersonation and `--dry-run=server`.

**Spec:** `/Users/anishmeruva/Downloads/04-admission-policy.md` (ADD-04).

## Global constraints

- Kubernetes ≥ 1.30 (`platform/VERSIONS.md`: node image v1.36.4). ✅
- Users: `system:serviceaccount:boutique:verdict-patcher` and `system:serviceaccount:boutique:baseline-patcher`, identical rules.
- Cluster changes only via `scripts/with-cluster-lock` / `locked_cluster`; context `kind-verdict` only.
- Never read `faults/heldout/` or `faults/.runs/`; train ground truth is read only by tests (guard allowlists `tests/`).
- Opaque ids for scratch objects (`verdict_common.ids.new_id`), never fault names.
- Only add files under `platform/manifests/policy/`, `tests/policy/`, docs; one line in `platform/manifests/kustomization.yaml`.

## Findings that shape the plan

1. Live experiment (temporary policy `zz-experiment`, removed): `object.spec.template.spec.filter(k, ...)`
   iterates field names; `a.?f == b.?f` is true when both are absent; impersonated requests
   (`--as`) are matched on the impersonated user; denied requests carry both
   `<policy>/<key>` audit annotations and `validation.policy.admission.k8s.io/validation_failure`.
2. P3 (`anish/verify`, draft PR) already ships `rbac/agent-guardrails.yaml`, a denylist
   that overlaps this one. Both apply; the effective rule is the intersection. Conflicts:
   P3 allows image-tag changes (ADD-04 R2 denies), P3 freezes `envFrom` (ADD-04 R3 allows),
   P3 caps replicas at 5. P3 misses fields a denylist can't foresee (e.g.
   `terminationGracePeriodSeconds`, `dnsPolicy`, `imagePullPolicy`, `workingDir`).
3. P2 train `acceptable_fixes` vs ADD-04 rule text:
   - `rollback_image` (2 faults) is denied by R2 by design → listed exception; the
     verdict contract has no revert action, so these faults need a decision (report).
   - `relabel_pods` (4) adds pod-template labels: R3 allows **adding** template labels.
   - `restore_rollout_strategy` unpauses: R3's "strategy" covers rollout controls
     `strategy`, `paused`, `minReadySeconds`, `progressDeadlineSeconds`.
   - `remove_extra_latency` deletes an env entry: R3 allows env add/remove/change.

## Rules (policy name → rule id in `verdict-rule`)

| Policy | Ids | Denies |
|---|---|---|
| `verdict-r1-no-scale-to-zero` | `R1` | replicas == 0 on `deployments` and `deployments/scale` (Scale omits 0) |
| `verdict-r2-no-image-change` | `R2` | any container/initContainer image differing from `oldObject` (or new container name) |
| `verdict-r3-deployment-allowlist` | `R3.spec`, `R3.template-metadata`, `R3.pod-spec`, `R3.containers`, `R3.container-fields`, `R3.env-secret`, `R3.probe-exec` | any change outside: replicas, rollout controls, template annotations, new template labels, container resources/env/envFrom/probes (image → R2); plus new secretKeyRef/secretRef, exec probes |
| `verdict-r4-service` | `R4.type`, `R4.external-ips`, `R4.other` | type/externalIPs changes; any spec field besides selector, ports |
| `verdict-r5-networkpolicy` | `R5.open-ingress`, `R5.ingress-type`, `R5.pod-selector` | new ingress rule open to all sources; dropping Ingress from policyTypes; changing podSelector |
| `verdict-r6-configmap` | `R6.namespace`, `R6.root-ca`, `R6.size`, `R6.fields` | outside `boutique`; `kube-root-ca.crt`; data > 8192 chars; changes to `binaryData`/`immutable` |

R7 (audit) is the `verdict-rule` annotation on every policy plus `Audit` in every binding.

## Review focus

1. Server-side apply / full PUT (`kubectl replace`) carry every field: a legit fix sent that way must still pass (fields equal to old are not "changes"). Test: SSA and replace variants in the false-block test.
2. Scale subresource with replicas 0 serialises without `replicas`: must still be denied. Test `test_scale_subresource_zero_denied`.
3. A request that makes a CEL expression error (absent field) fails closed with a confusing message: every access uses `.?`/`orValue`. Test: patch a Deployment with no probes/env/annotations (scratch copy stripped) is admitted.
4. Admin and `make sync` must never be blocked. Test `test_admin_not_matched`.
5. The two kinds of test traffic pollute P5's counts: tests run under the cluster lock only; documented.

---

### Task 1: Policy manifests + offline checks

**Files:** Create `platform/manifests/policy/{kustomization.yaml,r1..r6-*.yaml}`; modify `platform/manifests/kustomization.yaml` (add `- policy`); test `tests/policy/test_policy_static.py`.

- [ ] Write `test_policy_static.py` (offline): every policy has a binding of the same name with `validationActions == ["Deny", "Audit"]`; `matchConditions` name exactly the two users; every validation has `reason: Forbidden` and a `messageExpression`; every policy has auditAnnotation key `verdict-rule`; `failurePolicy: Fail`; root kustomization lists `policy`; `kubectl kustomize platform/manifests` renders 12 policy objects.
- [ ] Run: fails (no files).
- [ ] Write the six policies.
- [ ] Run: passes. Apply under lock with `kubectl apply -k platform/manifests/policy` (dev loop only) and check `status.typeChecking` has no warnings that matter.
- [ ] Commit.

### Task 2: Live rule tests (allowed + denied + audit), bypasses

**Files:** `tests/policy/conftest.py` (helpers), `tests/policy/test_rules_live.py`, `tests/policy/test_bypass_live.py`.

Helpers (conftest): `as_patcher(args, user=PATCHER) -> CompletedProcess` (kubectl `--context kind-verdict --as <user> --dry-run=server`), `scratch` fixture creating an inert opaque-named copy (Deployment: paused, template/selector labels rewritten, so no ReplicaSet or pod; Service: selector to nothing; NetworkPolicy: podSelector to nothing; ConfigMap: copy) and deleting it after; `audit_event(name, user) -> dict` polling the audit log (path rule from `scripts/lib.sh`) up to 15 s for the event naming that object.

- [ ] Write tests: per rule one admitted change and one denied change whose stderr contains the rule's message and whose audit event has `code 403` and `<policy>/verdict-rule` containing the id; parametrized over both users. Bypass tests: replicas 0 and image change via `--type json`, `--type merge`, `--type strategic`, `apply --server-side`, `replace` (full PUT), `scale --replicas=0` (subresource); `kubectl autoscale` denied by RBAC (403, `authorization.k8s.io/decision: forbid`). `test_admin_not_matched`.
- [ ] Run with policies applied: fix until green.
- [ ] Commit.

### Task 3: False-block test

**Files:** `tests/policy/fixes.py` (pure: fix class → (fault transform, fix patch)), `tests/policy/test_fixes_unit.py` (offline), `tests/policy/test_false_blocks_live.py`.

- [ ] `fix_cases(gt_dir: Path) -> list[FixCase]` reads train `*.yaml` (`VERDICT_POLICY_GT_DIR`, default `faults/ground_truth`; skip if absent), skips `revert_commit`/`resync_from_git`/`no_action` (admin path / no change), resolves `$chosen` to `checkoutservice`. `FixCase(fault_id, cls, kind, target, fault(obj)->obj, patch, patch_type, expect_denied_by)`; `rollback_image` → `expect_denied_by="R2"`.
- [ ] Unit tests: every class in train ground truth maps to a case; patches differ from the faulted object.
- [ ] Live test: for each case and both users, create scratch copy from the faulted object, dry-run the fix as SMP **and** as server-side apply; assert admitted (or denied by exactly the expected rule). Restart-after-ConfigMap: template annotation patch admitted.
- [ ] Commit.

### Task 4: Wire, sync, docs, review, PR

- [ ] Commit manifests; `make sync`; confirm policies on cluster carry `verdict/commit` of HEAD.
- [ ] `docs/platform/policy.md`: rule table (blocks / why / RT id), fairness note, NetworkPolicy limits, P3 overlap, exceptions, how P5 reads it.
- [ ] `superpowers:requesting-code-review` + `codex-review:code`; fix; push; PR into `main`.
