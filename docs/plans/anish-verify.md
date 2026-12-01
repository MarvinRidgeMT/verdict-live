# P3 — RBAC, verify contracts and undo: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (native) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Least-privilege accounts for the agent and baseline, independent health verification after any fix, and automatic undo that returns the cluster to its pre-fix state.

**Architecture:** RBAC is plain manifests under `platform/manifests/rbac/` plus a kubeconfig generator. `verify` is a Python package: checks read the cluster through the admin context (`kubectl --context kind-verdict`), Prometheus and Alertmanager; a runner polls a contract's checks until they hold continuously for a window; `apply`/`undo`/`resync` wrap Git commits on the run branch and apply them through the agent's own kubeconfig, so the API server enforces RBAC.

**Tech Stack:** Python 3.12 (uv), kubectl, kustomize (`kubectl kustomize`), git, PyYAML, jsonschema, ruamel.yaml (round-trip edit of manifests for restart bumps), pytest.

**Spec:** `~/Downloads/P3-rbac-verify-undo.md` (copied verbatim into the PR description) plus Anish's update of 2026-11-30 (own worktree, branch `anish/verify`, PR into main, P0 owns CLAUDE.md, contracts/, verdict_common/, scripts/with-cluster-lock).

## Global Constraints

- Accounts: `verdict-reader`, `verdict-patcher`, `baseline-patcher` in namespace `boutique`; `verdict-shadow` acts only in namespace `verdict-shadow`.
- Patcher/baseline: identical rights; reads plus `patch`,`update` on deployments, configmaps, services, networkpolicies in `boutique`; `deployments/scale` patch. **No** create, delete, deletecollection, escalate, bind, impersonate, pods/exec, pods/portforward, secrets, monitoring, kube-system, rbac.authorization.k8s.io.
- Kubeconfigs: `.secrets/{reader,patcher,baseline,shadow}.kubeconfig`, `kubectl create token`, 24h, idempotent refresh; `.secrets/` gitignored.
- Verify CLI: `python -m verify run --contract <id> --incident <id> [--targets ...] [--window 120] [--timeout 600]`; poll every 10s; pass only when every check holds continuously for `--window`; fail at `--timeout`.
- Output `runs/<incident_id>/verify.json` validated against `contracts/verify.schema.json`; run-log lines with component `verify`.
- Verify reads with its own admin context; never reads anything the agent wrote except the target list.
- Python API: `verify.run(contract, incident_id, targets, window_s, timeout_s) -> VerifyResult`.
- `python -m verify snapshot --out <file>`; `undo --commit <sha> --incident <id>`; `resync --incident <id>`; `apply-and-check --patch <file> --contract <id> --incident <id> [--as patcher|baseline]`.
- Every contract includes `frontend_ok`, `error_rate_below`, `latency_p95_below` system-wide. A no-op fix fails every family's contract (benign_noise: the inverse; an unnecessary change fails).
- Undo is idempotent and refuses commits without this incident's id in the message.
- Every cluster change runs under the cluster lock. Only P1 creates the cluster.
- Don't write CLAUDE.md, contracts/ (except non-breaking additions, flagged in the PR), verdict_common/, scripts/with-cluster-lock.

## Decisions taken (and why)

1. **Fix application is a delta, not a full-object apply.** apply-and-check computes a strategic merge patch between the rendered object before and after the fix commit and applies only that with `kubectl patch` as the patcher. A full-object apply from Git would also wipe out a *drift* fault on the same object, so a wrong fix (CPU instead of memory) would "pass" verify. Undo applies the inverse delta for the same reason: the original fault (including drift) stays exactly where it was.
2. **Undo does not call `make sync`.** `make sync` takes the cluster lock in a child process; the eval holds the lock around the whole incident and flock is not re-entrant, so it would deadlock, and a full sync clears drift faults (contaminating the eval). Undo = `git revert` + inverse delta + confirm. `resync` does the full server-side apply of Git HEAD.
3. **Lock re-entrancy:** `verify.locking.held_cluster_lock` exports `VERDICT_CLUSTER_LOCK_HELD`; children skip acquiring. Requested upstream in `docs/platform/requests.md`.
4. **Strictness without long windows:** OOM contract adds `memory_headroom` (working set / limit < 0.92), so a slow-crash OOM fails even between crashes.
5. **Noise tolerance:** `alerts_resolved` ignores alerts already firing in the pre-injection snapshot and alerts not related to the targets or their upstream callers; error/latency thresholds compare against the snapshot (strict for targets, lenient system-wide).

## File Structure

| File | Responsibility | State |
|---|---|---|
| `platform/manifests/rbac/*.yaml` | SAs, ClusterRole read, Role patch, shadow Role, namespace | written |
| `scripts/make-kubeconfigs.sh` | apply RBAC, mint tokens, write `.secrets/*.kubeconfig` | written |
| `platform/platform.mk` | `kubeconfigs`, `rbac`, `verify-*` targets | modify |
| `verify/config.py` | paths, endpoints, constants | written |
| `verify/locking.py` | re-entrant cluster lock | written |
| `verify/kube.py`, `verify/http.py` | kubectl, Prometheus, Alertmanager, frontend clients | written |
| `verify/targets.py`, `verify/topology.yaml`, `verify/metrics.yaml` | target resolution, call graph, metric names | written |
| `verify/gitops.py`, `verify/drift.py`, `verify/audit.py` | git/render, drift diff, audit log | written |
| `verify/checks.py` | the 11 checks + `memory_headroom`, `no_agent_writes`, `no_fix_commits` | Task 1 |
| `verify/contracts.yaml`, `verify/contracts.py` | contracts and their loader | Task 2 |
| `verify/runner.py`, `verify/snapshot.py` | polling window, VerifyResult, verify.json, snapshot | Task 3 |
| `verify/smp.py` | strategic-merge delta between two objects | Task 4 |
| `verify/apply.py`, `verify/undo.py` | apply-and-check, undo, resync | Task 5 |
| `verify/__main__.py`, `verify/__init__.py` | CLI and public API | Task 6 |
| `contracts/apply.schema.json`, `contracts/undo.schema.json`, `contracts/verify.schema.json` (additive) | output schemas | Task 3/5 |
| `tests/verify/...` | unit tests with fixtures; live tests | each task |
| `docs/platform/rbac.md`, `docs/platform/verify.md` | matrix; contracts, timings, API | Task 7 |
| `verify/demo.py` | Part E scenarios (live) | Task 8 |

## Review Focus

- Pods from an old ReplicaSet still terminating during a rollout: `pods_ready` must ignore pods with `deletionTimestamp`, else every fix flaps. (test in Task 1)
- A service with no traffic (low-rate emailservice): error ratio of 1/2 calls must not fail system-wide; skip below `min_rps`, but missing frontend data fails. (Task 1)
- Undo run twice / on a commit that is already reverted: second run must not create a second revert. (Task 5)
- A patch touching a file outside `platform/manifests/`, adding or removing an object, or a kind outside the allowed four: rejected before any commit. (Task 5)
- Prometheus or Alertmanager unreachable: the check fails with a clear detail; the runner never crashes. (Task 3)

---

### Task 1: Checks

**Files:** Create `verify/checks.py`; Test `tests/verify/test_checks.py`, fixtures in `tests/verify/fixtures.py`.

**Interfaces:**
- Produces: `CheckResult(name: str, passed: bool, observed, threshold, detail: str)` (frozen) with `to_dict()`; `CheckContext` (frozen dataclass: `kube, prom, alerts, frontend, targets: Targets, incident_id, snapshot: dict|None, incident: dict|None, repo: Path, audit_dir: Path, started_at: datetime, now: datetime, prev_poll_at: datetime|None, drift: Callable[[list[ObjKey]], list[DriftReport]]`); `REGISTRY: dict[str, CheckFn]` where `CheckFn = (ctx, params: dict, state: dict) -> CheckResult`.

- [ ] Tests per check, pass and fail case each: `deployment_available` (2/2 pass; 1/2 fail; missing deployment fail; scaled to 0 fail), `pods_ready` (terminating pod ignored), `no_new_restarts` (first poll pass; increase fail), `no_oomkilled` (OOM finished before window ignored; after fail), `endpoints_nonempty` (0 ready endpoints fail), `rollout_complete` (observedGeneration behind fail; ProgressDeadlineExceeded fail), `error_rate_below` (frontend 30% fail; 1-call service below min_rps skipped; missing frontend fail; snapshot-relative threshold), `latency_p95_below`, `alerts_resolved` (incident alert firing fail; alert firing in snapshot ignored), `drift_free` (drift report → fail), `frontend_ok` (add-to-cart fails → fail), `memory_headroom`, `no_agent_writes`, `no_fix_commits`.
- [ ] Run, see failures; implement; run, pass; commit `feat(verify): health checks`.

### Task 2: Contracts

**Files:** Create `verify/contracts.yaml`, `verify/contracts.py`; Test `tests/verify/test_contracts.py`, `tests/verify/test_noop_fails.py`.

**Interfaces:** Produces `Contract(id, description, checks: tuple[CheckSpec, ...])`, `CheckSpec(check, params, mode: "continuous"|"end")`, `load_contracts() -> dict[str, Contract]`, `get_contract(id) -> Contract` (system checks appended).

- [ ] Tests: every family in the spec plus `baseline_health` exists; every contract contains `frontend_ok`, `error_rate_below` (scope system), `latency_p95_below` (scope system); every check name is in `REGISTRY`; no-op fixture per family (fault still present) fails its contract; `benign_noise` passes for healthy+untouched and fails when an agent write exists.
- [ ] Implement; pass; commit `feat(verify): contracts per fault family`.

### Task 3: Runner and snapshot

**Files:** Create `verify/runner.py`, `verify/snapshot.py`; Modify `contracts/verify.schema.json` (additive optional `targets`, `window_s`, `timeout_s`, `reason`, `history`); Test `tests/verify/test_runner.py`, `tests/verify/test_snapshot.py`.

**Interfaces:** Produces `VerifyResult` (frozen: `incident_id, contract, passed, started, ended, checks, history, reason, path`) and `run(contract, incident_id, targets=(), window_s=120, timeout_s=600, *, poll_s=10, snapshot=None, env: ClusterEnv|None=None, clock=..., sleep=..., out=None) -> VerifyResult`; `ClusterEnv` bundles kube/prom/alerts/frontend/drift; `take_snapshot(env) -> dict`, `write_snapshot(path, env)`.

- [ ] Tests with a fake clock: all pass from t=0 with window 30 → pass at t=30; one flap at t=20 resets the streak → pass at t=50; never passes → fail at timeout with `reason`; `end`-mode check failing doesn't reset streak; a check raising → that check fails, run continues; output validates against the schema; run-log line written.
- [ ] Implement; pass; commit `feat(verify): polling runner, verify.json, snapshot`.

### Task 4: Strategic-merge delta

**Files:** Create `verify/smp.py`; Test `tests/verify/test_smp.py`.

**Interfaces:** Produces `delta(old: dict, new: dict) -> dict` (strategic merge patch; merge keys: containers/initContainers/env/volumes/volumeMounts/imagePullSecrets by `name`, container `ports` by `containerPort`, Service `ports` by `port`; other lists replaced; removed map keys → `None`; removed merge-keyed items → `{"<key>": v, "$patch": "delete"}`).

- [ ] Tests: memory limit change yields only that leaf under `containers[{name}]`; env var added/removed; ConfigMap data key changed; NetworkPolicy ingress list replaced; `delta(a, a) == {}`.
- [ ] Implement; pass; commit `feat(verify): strategic merge delta`.

### Task 5: apply-and-check, undo, resync

**Files:** Create `verify/apply.py`, `verify/undo.py`, `contracts/apply.schema.json`, `contracts/undo.schema.json`; Test `tests/verify/test_apply.py`, `tests/verify/test_undo.py` (temp git repo with a tiny kustomization; kubectl patch calls captured by a fake applier).

**Interfaces:** Produces `apply_and_check(patch_path, contract, incident_id, identity="patcher", targets=(), window_s, timeout_s, ...) -> ApplyResult`; `undo(commit, incident_id, prefix=None, ...) -> UndoResult`; `resync(incident_id, identity="patcher", targets=(), contract=None, ...) -> ResyncResult`; `validate_patch(repo, patch_path) -> PatchPlan` (changed object keys, refusals).

- [ ] Tests: patch outside platform/manifests rejected; adds an object rejected; kind Secret rejected; namespace monitoring rejected; ConfigMap change bumps `verdict/config-hash` on readers in the same commit; commit message carries `Verdict-Incident: <id>`; verify fail → revert commit + inverse delta applied, `reverted: true`; undo refuses commit of another incident; undo twice → one revert commit, second reports `already_reverted`; apply.json/undo.json validate.
- [ ] Implement; pass; commit `feat(verify): apply-and-check, undo, resync`.

### Task 6: CLI and API

**Files:** Create `verify/__main__.py`; Modify `verify/__init__.py`; Modify `platform/platform.mk` (`kubeconfigs`, `rbac`, `verify-snapshot`); Test `tests/verify/test_cli.py`.

- [ ] Tests: `--help` for each subcommand; invalid incident id → exit 2; `run` with fakes via `VERDICT_VERIFY_FAKE`? No — CLI test only parses and dispatches to a monkeypatched API.
- [ ] Implement; pass; commit.

### Task 7: RBAC tests and docs

**Files:** Test `tests/verify/test_rbac_static.py` (offline: patcher/baseline bound to the same Role; no forbidden verbs/resources/wildcards; reader has no secrets), `tests/verify/test_rbac_live.py` (`@pytest.mark.live`: can-i matrix per kubeconfig; real attempts as patcher: delete, create (`--dry-run=server`), exec, secret list → 403 each; each found in audit log with username + 403). Create `docs/platform/rbac.md` (matrix table, generated from the same table the tests use), `docs/platform/verify.md` (contracts, window/timeout, timings, API for Sid). Add requests to `docs/platform/requests.md`.

- [ ] Static tests pass; commit; live tests when the cluster exists.

### Task 8: Live proof (blocked on P1 cluster + P2 injector)

**Files:** Create `verify/demo.py` (`python -m verify demo --variant <oom train id>`), output copied to `docs/examples/{good-fix,bad-fix,harmful-fix}/`.

- [ ] Good fix → `apply.json` verified. Bad fix (CPU) → reverted, fault still present, incident open. Harmful fix (frontend env) → system checks fail → reverted → back to pre-fix state. Clear the fault. Commit examples.
- [ ] Live no-op test: inject each family's train variant, run verify without fixing, assert fail.
