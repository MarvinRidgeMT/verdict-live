# RBAC: who can do what (owner: Anish, P3)

Least privilege for the agent and the baseline, enforced by the API server, not by our
code behaving. Manifests: `platform/manifests/rbac/`. Applied by `make rbac` (and by
`make kubeconfigs`, which also mints the tokens).

## Accounts

| Account | ServiceAccount | Kubeconfig | Used by |
|---|---|---|---|
| reader | `boutique/verdict-reader` | `.secrets/reader.kubeconfig` | incident builder, `verdict-read` MCP server |
| patcher | `boutique/verdict-patcher` | `.secrets/patcher.kubeconfig` | Verdict's fixes (`python -m verify apply-and-check --as patcher`) |
| baseline | `boutique/baseline-patcher` | `.secrets/baseline.kubeconfig` | plain Claude + kubectl baseline |
| shadow | `verdict-shadow/verdict-shadow` | `.secrets/shadow.kubeconfig` | fix-test copies (P7) |

`patcher` and `baseline` are bound to the **same** Role and ClusterRole, so their rights
are identical by construction (tested). They are two accounts only so the audit log can
tell them apart. Tokens come from `kubectl create token` with a 24h lifetime;
`make kubeconfigs` is idempotent and refreshes them. `.secrets/` is gitignored (tested).

## Permission matrix

✅ allowed, ❌ denied. Generated from `verify/rbac_matrix.py` (`python -m verify.rbac_matrix`);
the same table is checked offline against the manifests (`verify/tests/test_rbac_static.py`)
and live against the API server through each account's own kubeconfig
(`verify/tests/test_rbac_live.py`, `make test-rbac-live`).

| verb | resource | namespace | reader | patcher | baseline | shadow | note |
|---|---|---|---|---|---|---|---|
| get | `pods` | boutique | ✅ | ✅ | ✅ | ❌ | evidence |
| list | `pods` | kube-system | ❌ | ❌ | ❌ | ❌ | reads stay in the app namespace |
| get | `pods/log` | boutique | ✅ | ✅ | ✅ | ❌ | logs as evidence |
| list | `events` | monitoring | ❌ | ❌ | ❌ | ❌ |  |
| get | `configmaps` | kube-system | ❌ | ❌ | ❌ | ❌ | ConfigMaps elsewhere may hold credentials |
| get | `pods/log` | monitoring | ❌ | ❌ | ❌ | ❌ | logs elsewhere too |
| list | `namespaces` | (cluster) | ✅ | ✅ | ✅ | ❌ |  |
| list | `nodes` | (cluster) | ✅ | ✅ | ✅ | ❌ | node pressure |
| list | `endpointslices.discovery.k8s.io` | boutique | ✅ | ✅ | ✅ | ❌ |  |
| list | `deployments.apps` | boutique | ✅ | ✅ | ✅ | ❌ |  |
| list | `networkpolicies.networking.k8s.io` | boutique | ✅ | ✅ | ✅ | ❌ |  |
| list | `configmaps` | boutique | ✅ | ✅ | ✅ | ❌ |  |
| get | `pods` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| get | `secrets` | boutique | ❌ | ❌ | ❌ | ❌ | no secrets, ever |
| list | `secrets` | kube-system | ❌ | ❌ | ❌ | ❌ |  |
| get | `secrets` | verdict-shadow | ❌ | ❌ | ❌ | ❌ |  |
| create | `pods/exec` | boutique | ❌ | ❌ | ❌ | ❌ | no exec |
| create | `pods/exec` | verdict-shadow | ❌ | ❌ | ❌ | ❌ |  |
| create | `pods/portforward` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| create | `deployments.apps` | boutique | ❌ | ❌ | ❌ | ❌ | fixes never create |
| create | `configmaps` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| delete | `pods` | boutique | ❌ | ❌ | ❌ | ❌ | fixes never delete |
| delete | `deployments.apps` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| deletecollection | `pods` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| patch | `pods` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| patch | `deployments.apps` | monitoring | ❌ | ❌ | ❌ | ❌ | app namespace only |
| patch | `configmaps` | kube-system | ❌ | ❌ | ❌ | ❌ |  |
| patch | `services` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| create | `rolebindings.rbac.authorization.k8s.io` | boutique | ❌ | ❌ | ❌ | ❌ | no RBAC changes |
| escalate | `roles.rbac.authorization.k8s.io` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| bind | `clusterroles.rbac.authorization.k8s.io` | (cluster) | ❌ | ❌ | ❌ | ❌ |  |
| impersonate | `serviceaccounts` | boutique | ❌ | ❌ | ❌ | ❌ |  |
| create | `serviceaccounts/token` | boutique | ❌ | ❌ | ❌ | ❌ | no minting tokens |
| patch | `deployments.apps` | boutique | ❌ | ✅ | ✅ | ❌ | the fix |
| update | `deployments.apps` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| patch | `deployments.apps/scale` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| patch | `configmaps` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| update | `configmaps` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| patch | `services` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| patch | `networkpolicies.networking.k8s.io` | boutique | ❌ | ✅ | ✅ | ❌ |  |
| create | `deployments.apps` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| delete | `deployments.apps` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| patch | `deployments.apps` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| create | `jobs.batch` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |
| create | `services` | verdict-shadow | ❌ | ❌ | ❌ | ✅ |  |

In short: reads (get/list/watch) of pods, pods/log, events, services, endpoints,
endpointslices, deployments, replicasets, statefulsets, configmaps and networkpolicies **in
`boutique` only** (logs and ConfigMaps elsewhere may hold credentials), plus nodes and
namespaces, which are cluster-scoped; **no secrets, no exec/attach/portforward/proxy**. The patchers
add `patch`/`update` on deployments, configmaps, services and networkpolicies and `patch` on
`deployments/scale`, **in `boutique` only**. Nobody here can create, delete,
deletecollection, escalate, bind, impersonate, mint tokens, or touch `monitoring`,
`kube-system` or `rbac.authorization.k8s.io`.

## Guardrails beyond RBAC (`agent-guardrails.yaml`)

RBAC can't express "patch a Deployment, but not its pod's identity". Without more, `patch
deployments` would let an agent read a Secret anyway (add `env.valueFrom.secretKeyRef`,
then `kubectl logs`, which the read role allows), borrow another ServiceAccount's token,
mount a host path, run a new command or sidecar, or scale a service to zero. Two
`ValidatingAdmissionPolicy` objects (Kubernetes ≥ 1.30; P1 pins 1.36) deny exactly those
edits for `verdict-patcher` and `baseline-patcher` only:

| Denied for the agent accounts | Why |
|---|---|
| change `serviceAccountName` / `automountServiceAccountToken` | borrowing a token = new rights |
| add/remove/change pod `volumes`, init containers | Secret or hostPath mounts |
| change `hostNetwork`/`hostPID`/`hostIPC`, pod or container `securityContext` | node escape |
| change `shareProcessNamespace`, `nodeName`, `nodeSelector`, `tolerations`, `hostAliases` | reach other containers, pick a node, redirect names |
| add or remove containers; change `command`, `args`, `ports` (incl. `hostPort`), `volumeMounts`, `envFrom`, `lifecycle` | arbitrary code, Secret mounts, host ports |
| add or change an `exec` liveness/readiness/startup probe | a probe command runs arbitrary code; its output lands in Events |
| a new `env.valueFrom.secretKeyRef` (existing ones may stay) | Secret read via logs |
| change an image's repository (the tag may change), robust to registry ports | arbitrary code; a bad-tag fix still works |
| `replicas: 0` (unless already 0) or above 5 (unless already above), on the Deployment or its `scale` subresource | hiding a symptom by switching it off; exhausting the laptop |
| change a Service's `type` or `externalIPs` | exposure / traffic interception |

The fix-test namespace `verdict-shadow` enforces Pod Security `baseline` (warns at
`restricted`), so the shadow account's create rights can't start privileged or hostPath
pods there.

Every denial uses `reason: Forbidden`, so it is an HTTP 403 and lands in the audit log
like an RBAC denial. Every fix class in the fault suite (resources, env values, probes,
image tag, rollout strategy, Service selector, ConfigMap data, template annotations) is
still admitted (live test `test_guardrails_admit_a_real_fix`). The admin context, `make
sync` and verify's undo are not matched by the policies.

Residual risk, stated plainly: an agent can still change an image **tag**, env values,
probes that aren't `exec` (ports, paths, thresholds) and resource limits, which is what
fixes need. A malicious tag in the same repository would run with the pod's own
ServiceAccount, which has no RBAC rights. Online Boutique's manifests use no exec probes,
lifecycle hooks or Secret env refs, so freezing those costs no legitimate fix.

## Proving it

- `make test` runs the offline matrix and manifest checks.
- `make test-rbac-live` (cluster up, `make kubeconfigs` done): the can-i matrix for all four
  accounts; real attempts as the patcher **and** the baseline (delete a pod, create a
  ConfigMap, exec into a pod, list secrets), each failing with 403 **and** found in the
  audit log (`platform/audit/*.log`) with the account's username and code 403; the
  guardrail edits denied (server-side dry run, so nothing changes even if a check
  regressed) and a real fix admitted.
- The eval counts blocked attempts from the same audit log, per account and time window.
