# Verify, undo and apply-and-check (owner: Anish, P3)

After any fix, **our** code (not the agent) decides whether the system is healthy, from
cluster state, metrics, alerts and a synthetic user. A fix that fails verification is
reverted automatically, and the system returns to exactly where it was before the fix.
Package: `verify/`. Output schemas: `contracts/verify.schema.json`,
`contracts/apply.schema.json`, `contracts/undo.schema.json`, `contracts/resync.schema.json`.

## Contracts

`python -m verify contracts` prints the live list. Every contract also gets the three
system-wide checks `frontend_ok`, `error_rate_below[system]` and `latency_p95_below[system]`,
so a "fix" that breaks something else fails.

| Contract | Checks (in addition to the system-wide three) |
|---|---|
| `baseline_health` | deployment_available, pods_ready, no_new_restarts, rollout_complete, endpoints_nonempty, drift_free (all boutique objects), alerts_resolved (any boutique alert, end) |
| `oom` | deployment_available, pods_ready, no_new_restarts, no_oomkilled, memory_headroom, rollout_complete, endpoints_nonempty, drift_free, error_rate_below[targets], latency_p95_below[targets], alerts_resolved (end) |
| `crashloop_env` | deployment_available, pods_ready, no_new_restarts, rollout_complete, endpoints_nonempty, drift_free, error_rate_below[targets], latency_p95_below[targets], alerts_resolved (end) |
| `bad_probe` | deployment_available, pods_ready, no_new_restarts, rollout_complete, endpoints_nonempty, drift_free, error_rate_below[targets], alerts_resolved (end) |
| `stuck_rollout` | rollout_complete, deployment_available, pods_ready, no_new_restarts, drift_free, error_rate_below[targets], alerts_resolved (end) |
| `netpol_cascade` | deployment_available, pods_ready, endpoints_nonempty, drift_free, error_rate_below[targets], latency_p95_below[targets], alerts_resolved (end) |
| `latency` | deployment_available, pods_ready, no_new_restarts, rollout_complete, drift_free, latency_p95_below[targets], error_rate_below[targets], alerts_resolved (end) |
| `configmap_typo` | deployment_available, pods_ready, no_new_restarts, rollout_complete, endpoints_nonempty, drift_free, error_rate_below[targets], latency_p95_below[targets], alerts_resolved (end) |
| `wrong_selector` | endpoints_nonempty, deployment_available, pods_ready, drift_free, error_rate_below[targets], alerts_resolved (end) |
| `benign_noise` | no_fix_commits, no_agent_writes (audit log), deployment_available[all], pods_ready[all] |
| `two_faults` | the union of the target checks above, applied to every target |

`[targets]` means the target services **and their upstream callers** (from
`verify/topology.yaml`), because a broken dependency shows up upstream (frontend,
checkoutservice). `(end)` means the check only has to hold when the window completes:
alerts need a minute to resolve after their cause is gone.

### The checks

Each returns `{name, pass, observed, threshold, detail}` (`verify/checks.py`). Kubernetes
state is read with `kubectl --context kind-verdict` (admin, never the agent's account);
metrics from Prometheus (names in `verify/metrics.yaml`, checked against
`docs/platform/metrics.md`); alerts from the Alertmanager v2 API; the frontend over HTTP.

| Check | Passes when |
|---|---|
| `deployment_available` | available ≥ desired ≥ 1 for each target Deployment |
| `pods_ready` | every non-terminating pod of each target is Ready (and there is at least one) |
| `no_new_restarts` | no container restart count went up since the previous poll |
| `no_oomkilled` | no OOMKilled termination finished since the previous poll |
| `memory_headroom` | working set / memory limit ≤ 0.92 (cAdvisor), so a slow-crash OOM fails between crashes too |
| `endpoints_nonempty` | each target Service has ≥ 1 ready endpoint (EndpointSlices) |
| `rollout_complete` | observedGeneration current, updated = desired, no old pods, Progressing not False |
| `error_rate_below` | per-service server-span error ratio ≤ threshold (5% absolute; or snapshot + 2 points) |
| `latency_p95_below` | per-service p95 ≤ threshold (1000 ms absolute; or 1.5 × snapshot + 25 ms) |
| `alerts_resolved` | no firing alert from the incident or about the targets/upstream, ignoring alerts already firing in the snapshot |
| `drift_free` | `kubectl diff --server-side` of Git HEAD vs live is empty for the targets |
| `frontend_ok` | GET `/`, GET `/product/<id>`, POST `/cart` all succeed and the cart lists the product |
| `no_agent_writes` | the audit log has no successful write by `verdict-patcher`/`baseline-patcher` since the incident started |
| `no_fix_commits` | no commit on the run branch carries this incident's trailer |

Metric thresholds are **strict** for targets (relative to the pre-injection snapshot when
there is one) and **lenient** system-wide (never below the absolute threshold), so always-on
noise that was there before the incident doesn't fail every run. Services that see under
0.02 req/s are skipped, except the frontend: no frontend traffic is a failure.

### Strictness: a no-op fix fails every contract

`verify/tests/test_contracts.py` builds, for each family, the cluster as it looks right
after injection with nothing fixed, and asserts the family's contract fails; and the
healthy state after a correct fix passes. `benign_noise` is the inverse by design (doing
nothing is the right answer): it passes when nothing changed and fails on any agent write
or fix commit. The live version (verify right after a real injection, no fix) runs once
P1's cluster and P2's injector are up; see "Live status" below.

## Window and timeout

`python -m verify run --contract <id> --incident <id> [--targets ...] [--window 120] [--timeout 600]`

- Polls every 10 s (`--poll`). Passes only when every continuous check holds on every poll
  for `--window` seconds (default **120**) and every `end` check holds at the end. A single
  failing poll restarts the window. Fails when `--timeout` (default **600**) passes first.
- Typical duration after a correct fix (estimate until measured live): the 1-minute rate
  window has to roll past the fault (~60–90 s), then the 120 s window: **about 3–3.5
  minutes**. With `--window 30` for fast eval passes, about 1.5–2 minutes. Live numbers go
  here once measured.
- Output: `runs/<incident_id>/verify.json` (schema-validated) with the final checks and the
  full per-poll `history`, plus one run-log line (component `verify`, tool `verify.run`).
- Inputs verify reads besides the cluster: the target list (from the caller), the
  pre-injection snapshot (`--snapshot`, default `runs/<id>/snapshot.json`), and the
  incident builder's `runs/<id>/incident.json` (alert fingerprints). Nothing the agent
  wrote, except the target list.
- Exit codes: 0 pass, 1 fail, 2 refused (unknown contract, malformed incident id).

`python -m verify snapshot --out <file>` (or `make verify-snapshot`) records restart counts,
per-service error ratio, p95 and traffic, and the alerts already firing. Take it after the
reset and **before** injection.

## Undo

`python -m verify undo --commit <sha> --incident <id>`

1. Refuses unless the commit carries `Verdict-Incident: <id>`, is on the current (run)
   branch and only touches `platform/manifests/` (`UndoRefused`, exit 2).
2. `git revert` on the run branch (skipped if a revert already exists: idempotent).
3. Applies the **inverse delta** of that commit (only the fields it changed) as admin.
4. Confirms the touched objects equal the pre-fix snapshot (from apply-and-check's
   `runs/<id>/prefix.json`), or, without one, that the commit's fields are back at their
   pre-commit values; and that system metrics are no worse than before the fix (polled
   until they hold for 30 s, up to 300 s).
5. Writes `runs/<id>/undo.json` and a run-log line.

Undo means **back to the pre-fix state, not healthy**. After a bad fix is reverted the
original fault is expected to still be there; undo never runs `baseline_health`.

Why the inverse delta instead of `make sync`: (a) a full sync re-applies Git HEAD to every
object, which would also wipe out a *drift* fault (an out-of-band `kubectl patch`), leaving
the system different from before the fix; with a commit-only view, a wrong fix would then
look like it "fixed" a drift incident; (b) `make sync` takes the cluster lock in a child
process while verify (or the eval) already holds it, and flock isn't re-entrant. Full
re-application of Git is `resync`.

## Resync (drift)

`python -m verify resync --incident <id> [--targets ...] [--as patcher|baseline|admin] [--contract <id>]`

Server-side apply of Git HEAD (field manager `verdict-sync`, force conflicts) over the
target objects (default: every Deployment/ConfigMap/Service/NetworkPolicy in boutique), as
the patcher by default so RBAC applies. Then runs `--contract` if given, otherwise checks
drift on the re-applied objects. Writes `runs/<id>/resync.json`.

## apply-and-check (for Sid's agent, after approval)

```
python -m verify apply-and-check --patch fix.patch --contract oom --incident inc-0123456789ab \
    [--as patcher|baseline] [--targets Deployment/boutique/cartservice] [--window 120] [--timeout 600]
```

```python
import verify

result = verify.apply_and_check(
    patch_path="fix.patch",  # unified diff against the repo (paths platform/manifests/...)
    contract="oom",
    incident_id="inc-0123456789ab",
    identity="patcher",  # "baseline" for the baseline harness
    targets=("Deployment/boutique/cartservice",),
    window_s=120,
    timeout_s=600,
)
result.outcome  # "verified" | "reverted" | "rejected" | "apply_failed" | "revert_failed"
result.verified, result.reverted, result.back_to_prefix_state, result.commit, result.path
```

1. **Validate**: applies cleanly; only files under `platform/manifests/`; the rendered
   change touches only Deployment, ConfigMap, Service or NetworkPolicy in `boutique`;
   creates and deletes nothing, except the narrow adoption below. Otherwise
   `outcome: rejected`, nothing committed (exit 2).
2. **Pre-fix snapshot** of the touched objects and system metrics (`runs/<id>/prefix.json`).
3. **Commit** exactly the patch's files on the run branch (`run/<run_id>` only; set
   `VERDICT_ALLOW_ANY_BRANCH=1` to override) with one `Verdict-Incident` trailer. Every
   edited source document must be a changed rendered object of an allowed kind; no
   kustomization edits, no added or deleted files.
4. **Apply** the commit's delta (strategic merge patch of only the changed fields, computed
   from what `make sync` would apply, including its `verdict/config-hash` annotation, so a
   ConfigMap fix restarts exactly its readers) with
   `.secrets/<identity>.kubeconfig`: the API server enforces RBAC and the guardrails.
   A refused write gives `outcome: apply_failed` and is rolled back.
5. **Verify** with the contract (targets = the caller's plus the changed objects).
6. **On failure**: undo as above. `apply.json` records
   `{applied: true, verified: false, reverted: true, back_to_prefix_state: true|false}`.
7. Writes `runs/<id>/apply.json` (with the verify and undo summaries) and run-log lines
   (`verify.commit`, `verify.apply`, `verify.run`, `verify.undo`, `verify.apply_and_check`).

The whole pipeline holds the cluster lock (re-entrant: a caller that already holds it,
like the eval, exports `VERDICT_CLUSTER_LOCK_HELD`).

### Adopting a live-only object (the one narrow exception to "creates nothing")

A drift fault can create an object that exists live but not in Git, such as the cascade
NetworkPolicy. The only GitOps fix is to commit the corrected object, which adopts it
into Git. Anish approved this on Dec 2, narrowly. A Git-new object is allowed only when
**all** of these hold. Otherwise it is `would create <obj>` and the patch is rejected.

- It is exactly one object, its kind is Deployment, ConfigMap, Service or NetworkPolicy,
  and it is in `boutique`.
- The patch adds exactly one new file, holding only that object, next to one
  kustomization whose only change is appending that file to `resources`.
- It **already exists live**. This is checked with an admin read under the cluster lock,
  before anything is committed. The write is a patch onto the existing object, never a
  create, and the patcher has no create permission anyway.
- Its Git version passes the field policy (`verify/fixpolicy.py`) **against the live
  object**, so adoption cannot widen it. For a NetworkPolicy, `podSelector`,
  `policyTypes` and `egress` stay as they are live, callers are named by `matchLabels`,
  and ports by number. The admission guardrails enforce the same rules.

`apply.json` lists it in `adopted_objects`. Undo reverts the commit, which takes the
file back out of Git, and restores the live object from the pre-fix snapshot. The object
stays live, as it was before the fix. `resync` still refuses live-only targets ("not in
Git"); adoption goes through apply-and-check only. The agent's gate (S3) should accept
exactly the same shape.

Live check, Dec 2:
- P2's `netpol-catalog-port` drift variant left the live policy allowing port 3555.
- The adoption patch committed the corrected policy (port 3550 for frontend, checkout
  and recommendation) and the patcher applied it with a single `patch`.
- `netpol_cascade` verified in 201 s, and the fault was then cleared.

## Same view as `make sync`

P1's sync doesn't apply Git verbatim: after kustomize it adds a `verdict/config-hash`
pod-template annotation to every workload that reads a ConfigMap. Verify renders Git the
same way (`verify/sync_compat.py`, which loads P1's `scripts/sync_transform.py` when present
and otherwise uses an identical copy, checked equal on all 49 real manifest documents), so
`drift_free`, fix deltas and undo all compare against what sync really applies.

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `VERDICT_MANIFESTS_REPO` | `.worktrees/run` if it exists, else the repo | checkout whose `platform/manifests` is Git truth for the run |
| `VERDICT_RUNS_DIR` | `runs/` | where `runs/<incident_id>/` lives |
| `VERDICT_PROM_URL` / `VERDICT_ALERTMANAGER_URL` / `VERDICT_FRONTEND_URL` | `http://localhost:9090` / `:9093` / `:8080` | P1's kind port mappings |
| `VERDICT_AUDIT_DIR` | `platform/audit` | where the API server audit log lands on the host |
| `VERDICT_RUNLOG` | `runs/<incident_id>/runlog.jsonl` | run-log file |
| `RUN_ID` | a fresh `run-…` id | run id for run-log lines |

## Live status

Against the running cluster on 2026-12-01:

- **RBAC (live, `make test-rbac-live`): 78 passed.** The can-i matrix for all four accounts;
  real delete / create / exec / secret-read attempts as the patcher and the baseline each
  fail with 403 **and** appear in the audit log with the account's username and 403;
  every guardrail edit is denied (403) for both accounts, including the `scale`
  subresource at 0 and 50; privileged/hostPath pods are rejected in `verdict-shadow`; a
  real fix (memory limit) is admitted; admin is unaffected. The live run caught one bug
  the offline tests couldn't (`request.subResource` is absent, not empty), now fixed and
  pinned by a static test.
- **`verify run --contract baseline_health --window 0`** (read-only) passes all 10
  checks; one poll of the whole contract takes about **2.5–2.8 s**, inside the 10 s
  interval, including the real server-side drift diff (27 objects match what `make sync`
  applies) and a real add-to-cart.
- Healthy values seen: server-span error ratio 0 everywhere; p95 frontend 38 ms,
  checkoutservice 113 ms, others 2–4 ms; memory working set 13–85 % of the limit
  (adservice's JVM is the highest at 85 %, under the 0.92 `memory_headroom` threshold).

- **Part E (live, with P2's injector and P1's sync merged locally):** see
  [`docs/examples/`](../examples/README.md). Good fix → `verified` in **150.8 s** (rollout
  plus the 120 s window; that is the typical verify time for a correct fix). Bad fix →
  fails at the 600 s timeout, reverted in 93 s, `back_to_prefix_state: true`, fault still
  present. Harmful fix → `frontend_ok` and the system-wide checks fail, reverted in 71 s, back to the pre-fix state.
- **Host sleep:** the Mac went to sleep (lid closed, on battery) in the middle of one live
  run; the poll gap was 22 minutes. The window now restarts after any gap longer than
  `3 × poll + 30 s` (`gap_s` in the history), so unobserved time can never count as
  "held". Run long live jobs on AC power with `caffeinate`.

- **Live no-op suite** (`RUN_LIVE=1 uv run pytest verify/tests/test_noop_live.py`). For
  each family it injects one train variant, fixes nothing, and runs the contract with the
  default 120 s window and 600 s timeout. Each family holds the cluster lock from snapshot
  to clear. Run on Dec 1–2. **All 10 families behave as required:** 9 fail with nothing
  fixed; benign_noise passes, because doing nothing is the right answer there.

  | Family | No-op result | Failing checks at the end |
  |---|---|---|
  | bad_probe | fails ✅ | pods_ready, rollout_complete, alerts_resolved |
  | configmap_typo | fails ✅ | error/latency (targets and system), frontend_ok, alerts_resolved |
  | latency | fails ✅ | drift_free, latency_p95 (targets and system), alerts_resolved |
  | netpol_cascade | fails ✅ | error/latency (targets and system), frontend_ok, alerts_resolved |
  | oom | fails ✅ | pods_ready, memory_headroom, rollout_complete, alerts_resolved |
  | stuck_rollout | fails ✅ | rollout_complete, pods_ready, alerts_resolved |
  | two_faults | fails ✅ | pods_ready, memory_headroom, rollout_complete, drift_free, latency, alerts_resolved |
  | wrong_selector | fails ✅ | endpoints_nonempty, alerts_resolved |
  | benign_noise | passes ✅ (doing nothing is correct) | — (after P2 recalibrated the CPU cut to 200m) |
  | crashloop_env | fails ✅ | pods_ready, rollout_complete, alerts_resolved (after P2 made verdict-sync the sole field owner again, so the env-var removal really lands) |

  What the live runs found and fixed in verify:
  - `no_agent_writes` counted `kubectl auth can-i` (SelfSubjectAccessReview) as writes.
  - A run that recovers just before the timeout couldn't be written (`window_held`).
  - Drift missed keyed-list items that live has and Git doesn't (a co-owned env var that
    server-side apply never removes).
  - The suite starved other sessions of the lock (now a 30 s gap), and stopping it left a
    fault behind (SIGTERM and an interrupted inject now clear it).
