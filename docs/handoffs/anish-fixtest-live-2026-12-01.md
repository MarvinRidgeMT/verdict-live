# Handoff: anish/fixtest-live — P7 drift refusal (2026-12-01)

Spec: `~/Downloads/P7-fix-test-copies.md` (approved; not in the repo). Earlier handoff: `docs/handoffs/anish-fixtest-2026-11-30.md` (offline half, merged in #10).
Scope set by Anish on 2026-12-01: P1 is merged but P3 (#11) isn't, so build only the drift check now. It needs reads only, no P3 accounts.

## Status

- DONE: `verify/shadow/drift.py`.
  - `check_drift(target, head_objects, fetch)` compares the live target Deployment and every ConfigMap it reads with Git.
  - `drift_paths(git_obj, live_obj)` returns the differing field paths.
  - `kubectl_fetch()` reads `kubectl get -o json --show-managed-fields` with `--context kind-verdict` pinned, or with a given kubeconfig.
  - Verified by `uv run pytest verify/shadow -q` and by `RUN_LIVE=1 uv run pytest verify/shadow/tests/test_drift_live.py` (read-only, passed on 2026-12-01).
- DONE: `prepare_fixtest(..., live=fetch)` runs the drift check after the scope check and before rendering. Without `live`, nothing touches the cluster, which is the old behaviour.
- NOT STARTED: the rest of the live half (handoff 2026-11-30, "NOT STARTED" list). Blocked on P3.

## Decisions

- **Method: values plus ownership, not `kubectl diff`.** Why: `kubectl diff` misses drift that adds fields Git doesn't set, and P2's drift uses `kubectl patch --type=json`, which can add. Its dry-run also needs patch rights. An object has drifted if either check finds something:
  1. A field Git sets has a different value live, or is missing. Quantities compare by value. Keyed lists (containers, env, ports, volumes, …) match by key; ports default to protocol TCP.
  2. A writer owns a field in `metadata.managedFields` that Git doesn't set. Owners with `subresource: status` are ignored, but `scale` is not, so `kubectl scale` counts as drift.

  The API server's defaults have no owner, so they never trip check 2. ConfigMap `data`/`binaryData` are also compared exactly.

  A writer that owns an atomic map or list (recorded as one leaf, e.g. `nodeSelector`, `tolerations`, `spec.selector`) owns it whole, so its live value must equal Git's exactly. That was added after review: without it, an extra key inside a `nodeSelector` that Git also sets passed both checks.
- **Ignored bookkeeping fields:**
  - `verdict/commit`, `deployment.kubernetes.io/revision` and `last-applied-configuration` on the object.
  - `verdict/config-hash` and `kubectl.kubernetes.io/restartedAt` on the pod template.

  Why: sync and rollouts write them, and they don't change what the pods run.

  A bare `kubectl rollout restart` is deliberately not drift. The reviewer flagged it, but a restart doesn't change what the pods run, so a copy built from Git still tests the right thing. When P2 pairs a restart with ConfigMap drift, the ConfigMap is caught. If `kubectl-rollout` owned anything else, check 2 would flag it.
- **Same-value patches are not drift.** Why: after a patch-and-undo, `kubectl-patch` keeps owning fields whose values equal Git again. That's the real state of `cartservice` and `frontend` today.
- **Fails closed.** Each of these is a refusal:
  - missing or empty `managedFields`, an unknown `fieldsType`, or an unknown fieldsV1 key
  - duplicate list keys
  - a live object that is missing or can't be read
  - a ConfigMap the target reads that isn't in Git
- **Reasons:**
  - `not testable on a copy: live <Kind> <name> differs from Git HEAD; the copy would test the Git version`
  - `… can't be read`, or `… can't be read (not found)`

  The reason names the first object that differs: the target, then ConfigMaps by name. `DriftCheck.paths` lists every differing path, with no values. Why no values: values could be fault details, and paths are enough to debug.
- **Fixtures** (`verify/shadow/tests/fixtures/drift/`) are real live objects with their Git manifests, cleaned up:
  - `verdict/commit` stamps replaced by a placeholder
  - uid, resourceVersion, timestamps and status removed
  - the `cartservice` readiness port set back to Git's value

  Why: when they were captured, `cartservice` was running from an unpublished commit another session had synced. It changed the readiness probe port and looked like an injected fault. The check flagged it correctly, but that state must not be committed.

## Changes

Branch `anish/fixtest-live` from `origin/main` (47bec95). Files:
- `verify/shadow/drift.py` (new)
- `verify/shadow/prepare.py` (`live=`)
- `verify/shadow/__init__.py`
- tests: `test_drift.py`, `test_drift_live.py`, `test_prepare.py`
- fixtures: `fixtures/drift/`
- docs: this handoff, a correction in the 2026-11-30 handoff, and plan item 4

## Verification

- `uv run pytest verify/shadow -q`: 203 passed, 1 skipped (live). Full suite `uv run pytest -q`: 528 passed, 7 skipped (live). `make lint`, `make guards` and `make secrets` are clean.
- Review round 1, Claude subagent (read-only, reproduced findings against the fixtures):
  - Fixed: extra keys inside atomic maps or list elements went undetected.
  - Fixed: `sizeLimit` is now compared by value.
  - Recorded: the check is a snapshot (point 0 below).
  - Kept, with reasons above: a rollout restart is not drift.
  - Noted only: an old-style `status` owner on the main resource would be a false positive. That fails closed, and it isn't seen today.
- Codex review: started, but the account hit its usage limit partway through (resets 2026-12-01 17:49), so there was no verdict. Re-run `/codex-review:code` on this branch.
- Live read-only on 2026-12-01, re-run after the review fixes: all 12 boutique Deployments and 3 Git-managed ConfigMaps report no drift against the Git version named by their `verdict/commit` stamp. That includes `cartservice` and `frontend`, which have same-value `kubectl-patch` ownership.
- Against main's HEAD, live `cartservice` was reported as drifted on `readinessProbe.grpc.port`. That was correct: it had been synced from the unpublished commit.
- UNVERIFIED:
  - detecting an actual `kubectl patch` injected live. Unit tests build the ownership records by hand to look like what the API server writes; no fault was injected, because the cluster is shared and production must not be changed by tests.
  - P3's reader account. `kubectl_fetch(kubeconfig=...)` should work with get-only rights, but it hasn't been tried.

## Open questions / known gaps

0. The check is a snapshot taken during `prepare_fixtest`. `run.py` must call `check_drift` again right before it applies the copy, to narrow the window between check and test.

1. Objects created outside Git, such as a NetworkPolicy created as drift, are not checked. The decision covered the target and its ConfigMaps only. Scope already refuses NetworkPolicy fixes, but a created NetworkPolicy plus a Deployment fix would still be tested on a copy.
2. When P3 lands, swap `kubectl_fetch()` for P3's reader. Its `get_object` doesn't pass `--show-managed-fields`, so call `Kube(...).get_json([..., "--show-managed-fields"])` and map not-found to `None`.

## Next action

```bash
git fetch && gh pr view 11 --json state   # P3 merged?
```
When it shows MERGED, merge `origin/main` here and start `verify/shadow/run.py` (spec step 2) with `prepare_fixtest(..., live=...)` as its first call.

## Skills Review

- ✅ test-driven-development: every test was red first. One test fake (an added ConfigMap key with no owner) exposed a real hardening gap: `data` is now compared exactly.
- ✅ security-and-hardening: fails closed. Values are kept out of reasons and paths. Fixtures were cleaned of a live fault state.
- ✅ source-driven-development: the method was checked against the real API server (live managedFields, defaults), not memory.
- ⚠️ Environment: the shared cluster was running another session's unpublished commit while this was built. Read-only work only, and never put cluster state in a commit.
