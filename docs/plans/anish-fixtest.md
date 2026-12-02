# P7 fix-test copies (offline part) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn an agent-authored unified diff into either a clear "not testable on a copy" refusal or a set of shadow objects (Deployment, ConfigMaps, throwaway Redis) ready to apply in `verdict-shadow`, without touching the cluster.

**Architecture:** Four small modules under `verify/shadow/`: `patchfile` validates the diff text, `manifests` materializes `platform/manifests/` at a Git rev, applies the diff in an empty temp dir and parses objects, `scope` compares objects before/after and decides testable or refused, `render` rewrites the target into shadow objects. `prepare.prepare_fixtest()` chains them. The live half (apply, probe traffic, checks, teardown, `fixtest.json`, `verify.shadow.test`) waits for P1 and P3.

**Tech Stack:** Python 3.12, PyYAML (`safe_load`, aliases refused), `git apply` via subprocess (no shell), pytest.

**Spec:** `~/Downloads/P7-fix-test-copies.md` (approved). Scope cut by Anish 2026-11-30: offline only (patch parsing, scope refusal, shadow rendering, unit tests); no cluster; handoff + draft PR, then stop.

## Global Constraints

- Shadow namespace `verdict-shadow`; copy name `<name>-shadow`; replicas 1.
- Labels changed so **no production Service selects it**; same image and env.
- Service-address env vars point at the real services in `boutique` by fully qualified DNS name (`<svc>.boutique.svc.cluster.local:<port>`).
- `redis-cart` is replaced by a throwaway `redis-cart-shadow` in `verdict-shadow`; every substitution is recorded.
- The copy's requests are no larger than the original's (Git HEAD before the patch).
- In scope: OOM, CrashLoop env, bad probe, stuck rollout (image/resources), latency (CPU limit or env), ConfigMap typo — one Deployment, optionally plus its own ConfigMap.
- Refused with a clear reason: Service selector (any Service change), NetworkPolicy, more than one Deployment, anything cluster-scoped.
- Fault words never appear in labels/annotations we add (`fault`, `inject`, `chaos`, `ground`, `heldout`, `test`, `oom`, `break`).
- Don't edit P0-owned files (CLAUDE.md, contracts/, verdict_common/, scripts/with-cluster-lock). Don't touch the cluster.

## Security (agent diff is untrusted LLM output, and the copy runs before human approval)

- Diff: max 256 KiB; every path relative, under `platform/manifests/`, no `..`, no NUL/backslash; no new/deleted/renamed/copied files, no mode changes, no binary patches.
- Apply only in an empty temp dir holding the HEAD files, with `GIT_CEILING_DIRECTORIES` set so `git apply` can't find a parent repo; args as a list, never a shell.
- YAML parsed with a safe loader that rejects aliases/anchors.
- Changed-field allowlist for the Deployment: per container `resources`, `env`, `readinessProbe`, `livenessProbe`, `startupProbe`, `image` (same repository, tag or digest only). Probes may not use `exec`. Env may not use `secretKeyRef`. ConfigMap: `data` only. Anything else → refused ("changes <path>; a copy won't run that before approval").
- Rendered pod: `automountServiceAccountToken: false`, `serviceAccountName` removed, `verdict/*` annotations dropped.

## Review Focus

1. A diff whose paths try to escape (`../`, absolute, symlink mode) → refused before `git apply` runs. Test in Task 1.
2. A diff that doesn't apply to HEAD → not testable, reason names the file. Test in Task 2.
3. A ConfigMap-only change used by two Deployments → refused ("more than one Deployment"). Test in Task 3.
4. A drift fault (live ≠ HEAD) would pass on a copy built from HEAD. Decided by Anish 2026-12-01: refuse it as not testable. Built 2026-12-01 in `verify/shadow/drift.py` (branch `anish/fixtest-live`), tested on real live objects and read-only against kind-verdict.
5. A frontend copy whose env already holds a dotted address (e.g. `otel-collector.monitoring:4317`) → left untouched. Test in Task 4.

---

### Task 1: Patch validation (`verify/shadow/patchfile.py`)

**Interfaces — Produces:** `parse_patch(text: str) -> ParsedPatch`; `ParsedPatch(paths: tuple[str, ...])`; `PatchRejected(ValueError)` with `.reason: str`; `MAX_PATCH_BYTES = 256 * 1024`.

- [ ] Tests `tests/verify/shadow/test_patchfile.py`: valid single-file diff → paths; empty → rejected; oversize → rejected; `../` path, absolute path, path outside `platform/manifests/`, `new file mode`, `deleted file mode`, `rename from`, `old mode`/`new mode`, `GIT binary patch`, mismatched `a/`/`b/` paths → each rejected with a reason naming the problem.
- [ ] Run → FAIL. Implement. Run → PASS. Commit `feat(shadow): validate agent patches before applying`.

### Task 2: Manifests at a rev + apply (`verify/shadow/manifests.py`)

**Interfaces — Produces:** `ObjKey(kind, namespace, name)` (frozen dataclass); `read_tree(repo: Path, rev: str = "HEAD") -> dict[str, str]`; `apply_patch(files: dict[str, str], patch: str) -> dict[str, str]` (raises `PatchRejected` when it doesn't apply); `parse_objects(files) -> dict[ObjKey, dict]` (default namespace `boutique`, cluster-scoped kinds get namespace `""`); `safe_load_all(text)`. Fixture: `tests/verify/shadow/fixtures/manifests/` (subset of Online Boutique v0.10.7 in P1's planned layout) + a `git_repo` pytest fixture that commits it.

- [ ] Tests: read_tree returns only regular files under `platform/manifests/`; apply_patch changes the file and leaves the input dict unchanged; a non-applying hunk → `PatchRejected`; YAML alias → rejected; objects keyed with default namespace.
- [ ] Run → FAIL. Implement. Run → PASS. Commit.

### Task 3: Scope decision (`verify/shadow/scope.py`)

**Interfaces — Produces:** `TESTABLE_CONTRACTS`, `UNTESTABLE_CONTRACTS: dict[str, str]` (contract → reason); `ScopeDecision(testable: bool, reason: str | None, target: ObjKey | None, configmaps: tuple[ObjKey, ...])`; `decide(before, after, contract) -> ScopeDecision`; `changed_paths(a, b) -> list[str]`.

- [ ] Tests, one per refused kind: Service selector change; NetworkPolicy change; two Deployments; cluster-scoped (ClusterRole); object added; ConfigMap used by two Deployments; ConfigMap not used by any Deployment; out-of-scope contract (`netpol_cascade`, `wrong_selector`, `two_faults`, `benign_noise`); unknown contract; no object change; forbidden field (`command`, `hostNetwork`, `exec` probe, `secretKeyRef`, image repository change, rollout-only `strategy`/`replicas`). Accepted: memory limit (oom), env (crashloop_env), probe port (bad_probe), image tag (stuck_rollout), CPU limit (latency), ConfigMap data only → target is the consuming Deployment (configmap_typo).
- [ ] Run → FAIL. Implement. Run → PASS. Commit.

### Task 4: Shadow rendering (`verify/shadow/render.py`)

**Interfaces — Consumes:** `ScopeDecision`, objects from Task 2. **Produces:** `SHADOW_NAMESPACE = "verdict-shadow"`, `COPY_LABEL = "verdict/copy"` (changed from `FIXTEST_LABEL = "verdict/fixtest"` during implementation: `test` is on the fault-word list above); `ShadowBundle(objects: tuple[dict, ...], substitutions: tuple[str, ...])`; `render_shadow(target_after, target_before, configmaps_after, all_after, fixtest_id) -> ShadowBundle`; `selects(service, pod_labels, namespace) -> bool`.

- [ ] Tests: namespace/name/replicas; labels `{app: <name>-shadow, verdict/copy: <id>}` on Deployment, selector and template; no production Service in the fixture selects the shadow pod; image and env names unchanged; short addresses qualified to `boutique.svc.cluster.local`, dotted ones untouched; ConfigMap copied as `<cm>-shadow` with refs rewritten and values qualified; cartservice → `redis-cart-shadow` Deployment + Service (HEAD's redis image) and `REDIS_ADDR` points at it, substitution recorded; requests clamped to the pre-patch values while limits keep the patch; no SA token, no `verdict/*` annotations, no `status`/`resourceVersion`/`uid`; input objects not mutated; no fault words in added labels.
- [ ] Run → FAIL. Implement. Run → PASS. Commit.

### Task 5: `prepare_fixtest` + docs

**Produces:** `verify/shadow/prepare.py`: `prepare_fixtest(patch: str, contract: str, repo: Path, rev: str = "HEAD", fixtest_id: str | None = None) -> Prepared` where `Prepared(testable, reason_if_not, target, bundle)`. Every failure becomes `testable=False` with a reason; nothing raises for bad agent input.

- [ ] Tests: correct OOM fix → testable bundle; path-escape diff → not testable; NetworkPolicy diff → not testable with "NetworkPolicy".
- [ ] `make test` + `make lint` green. Handoff `docs/handoffs/anish-fixtest-2026-11-30.md`. Draft PR.
