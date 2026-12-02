# P2 Fault Suite Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (chosen: the tasks share
> one engine and one spec format, so a single implementer keeps them consistent). Steps use `- [ ]`.

**Goal:** a realistic, leak-free, pre-registered fault suite (10 families, ≥3 train and ≥2 held-out
variants each), with an injector that the eval runner can call as `faults.inject` / `faults.clear`.

**Architecture:** each family is a pure function from a Kubernetes object to JSON-patch ops. The
engine applies the same ops either as a Git commit in a throwaway worktree (`commit`) or as
`kubectl patch` (`drift`). Everything that touches the cluster, Git or P0's helpers goes through a
`Platform` adapter, which unit tests replace with fakes.

**Tech Stack:** Python 3.11+, PyYAML, ruamel.yaml (round-trip edits that keep comments), pytest,
kubectl, git worktrees.

**Spec:** `P2-fault-suite.md` (Anish's prompt) plus the 2026-11-30 update: open a PR to main (never
merge), and don't write P0-owned files (`CLAUDE.md`, `contracts/`, `verdict_common/`,
`scripts/with-cluster-lock`).

## Global Constraints

- Branch `anish/faults`. Never write P0-owned files. Merge `origin/anish/setup` once it's pushed.
- Only P1 creates the cluster. Every cluster change runs under `cluster_lock()` / `scripts/with-cluster-lock`.
- Nothing that reaches the cluster, Git, `incident.json` or `runs/` may contain these words: `fault`, `inject`,
  `chaos`, `test`, `oom`, `break`, `heldout`, family names, cause labels or variant ids.
- No labels or annotations added to cluster objects except `verdict/commit` (sync) and
  `kubectl.kubernetes.io/restartedAt` (the normal rollout-restart stamp).
- Run ids come from `verdict_common.ids.new_id("run")`. The run → variant mapping lives only in `faults/.runs/`.
- Onset delay is 0–60 s. Within each family, injections are split roughly half `commit` and half `drift`.
- Commit variants always accept `revert_commit`; drift variants always accept `resync_from_git`.
- Held-out files live in `faults/heldout/` (gitignored), with opaque ids `hx-<6 hex>`. Only `faults/heldout.sha256` is committed.
- Every env var, port and path is checked against Online Boutique **v0.10.7** source and manifests.

## Review Focus

1. A held-out id or family name leaking through `heldout.sha256` or a train file → hash file names
   are opaque, and `test_heldout_hash_names_are_opaque` pins it.
2. A `make sync` subprocess deadlocking on the cluster lock the injector already holds → the adapter
   exports `VERDICT_CLUSTER_LOCK_HELD=1`, and `test_sync_called_with_lock_held_env` pins it. P0 must honour the variable.
3. `clear` after a half-finished `inject` (a crash mid-way) → the record is written before the first
   change, and `test_clear_after_partial_inject_restores_snapshot` pins it.
4. Lowering a memory or CPU limit below the current request gets the patch rejected by the API server
   → `resource_ops` lowers the request too, and `test_oom_lowers_request_with_limit` pins it.
5. Leak words hidden in common substrings ("latest" ⊃ "test", "room" ⊃ "oom") causing false alarms,
   or real leaks slipping through → tokenized matching, pinned by `test_find_leaks_tokens`.

---

### Task 1: Core model (done before this plan was written)
**Files:** `faults/{paths,vocab,ops,model,catalog}.py`, `faults/families/_common.py`
**Produces:** `find_leaks(text, extra_terms) -> list[str]`; `apply_ops/applied/set_path/pointer`;
`parse_quantity`; `Variant`, `Component`, `Target`, `GroundTruth`, `RootCause`, `SpecError`;
`load_catalog(include_heldout=True) -> Catalog`; `Change`, `PlanError`, `GetDoc`, `resource_ops`.
- [ ] Tests `faults/tests/test_core.py`: ops round-trip (add/replace/remove, `~1` escapes),
  `parse_quantity("128Mi") == 134217728`, `find_leaks` token and substring cases, plus the allowlisted
  `EXTRA_LATENCY`.

### Task 2: Families
**Files:** `faults/families/{oom,crashloop_env,bad_probe,stuck_rollout,netpol_cascade,latency,configmap_typo,wrong_selector,benign_noise,two_faults}.py`, `faults/families/__init__.py` (`FAMILIES: dict[str, module]`)
**Interfaces:** each module has `LABELS`, `cause_label(params)`, `check_params(params, targets)`, and
`plan(component, target, getdoc) -> list[Change]`.

Params by family. Each value is chosen from these mechanisms, all verified in v0.10.7:
- oom `{memory_limit}`.
- crashloop_env `{mode: remove|rename|set, env, new_name?, value?}`: `remove`/`rename` produce `missing_env_var`; `set` produces `wrong_env_value`. A missing `*_SERVICE_ADDR` panics frontend and checkoutservice. A missing `PRODUCT_CATALOG_SERVICE_ADDR` raises in recommendationservice. A non-numeric adservice `PORT` throws in `Integer.parseInt`.
- bad_probe `{probe, set:{port|path|timing}}`.
- stuck_rollout `{mode: image_tag|requests|paused}`.
- netpol_cascade `{policy_name, pod_selector, from[], ports[]}`, which creates or replaces a policy.
- latency `{mode: extra_latency|cpu_limit}`.
- configmap_typo `{env, value}`: the ConfigMap/key is resolved through the Deployment's `configMapKeyRef`, and the change carries `restart`.
- wrong_selector `{mode: add|set, selector}`.
- benign_noise `{mode: cpu_limit|restart}`: adservice misses the frontend's 100 ms ad deadline, and the frontend swallows the error.
- [ ] `faults/tests/test_families.py`: one plan test per family against fixture manifests
  (`faults/tests/fixtures/manifests`, upstream v0.10.7 with P1's `cartservice-config`), including
  `test_oom_lowers_request_with_limit` and `test_configmap_resolves_backing_key`.

### Task 3: Engine and adapters
**Files:** `faults/{authors,manifests,kube,gitrepo,platform,engine,records}.py`, `faults/__init__.py`
**Produces:** `inject(variant_id, run_id=None, *, platform=None, rng=None) -> InjectionRecord`,
`clear(run_id, *, platform=None) -> None`, `active_runs() -> list[InjectionRecord]`,
`resolved_ground_truth(run_id) -> GroundTruth`.
Flow:
1. Lock, then require `make status` to pass and a clean tree.
2. Refuse if a run is already active.
3. Create the worktree `.worktrees/run` on branch `run/<run_id>` from HEAD.
4. Snapshot the live target objects, then write the record (`state: injecting`).
5. Apply the decoy, wait the onset delay, then apply the distractor and the components (each with
   its stagger), then any later decoy.
6. Record `state: active`, write a run-log line (component `platform`).

`clear`:
1. Restore the drift snapshots. Delete objects that were created by drift and absent at base.
2. Keep the hidden ref `refs/verdict-runs/<run_id>` on the final sha, then `git reset --hard base` on
   the run branch and sync.
3. Restart the deployments that need it, then poll `make status`.
- [ ] `faults/tests/test_engine.py`, with `FakeKube` and `FakePlatform` and a real temporary git
  repo: commit round-trip, drift round-trip, decoy ordering, two-fault stagger,
  `test_clear_after_partial_inject_restores_snapshot`, `test_sync_called_with_lock_held_env`, and
  that `inject` prints only the run id.

### Task 4: Leak test
- [ ] `faults/tests/test_leak.py`: inject every train variant against the fakes and run `find_leaks` (with
  every variant id and cause label as extra terms) over the commit messages, authors, branch-visible
  object YAML after injection and kubectl patch bodies. Render every message template for every
  service. All must come back clean.

### Task 5: Suite content
**Files:** `faults/causes.yaml` (version 1, the 14 labels plus `fix_classes`), `faults/k8s_af.yaml`,
`faults/suite/train/*.yaml`, `faults/ground_truth/*.yaml`, `faults/heldout/**` (private).
- [ ] Varied targets across 11 services. Every service is a held-out target at least once. There are
  easy wins (fast OOM, missing env panic, bad tag), and distractors and decoys are spread around.

### Task 6: validate, held-out protocol, CLI, make
**Files:** `faults/{validate,heldout}.py`, `faults/__main__.py`, `faults/faults.mk`
- [ ] `validate` checks: schema; labels exist; `cause_label(params)` matches the ground truth; fix
  classes exist; commit → revert and drift → resync; `verify_contract` is known; `k8s_af` resolves;
  each family has ≥3 train and ≥2 held-out (falling back to the hash-file count in CI); both methods
  are used per family; distractors are benign and train variants never reference held-out ones;
  held-out ids are opaque; optional `--manifests DIR` cross-check.
- [ ] `heldout-hash` writes one sha256 per file plus `ALL`. `reveal-heldout` checks the hashes,
  copies into `suite/heldout` and `ground_truth`, re-checks, and fails loudly on any mismatch.
- [ ] `faults/tests/test_validate.py` (CI), `faults/tests/test_heldout.py`.

### Task 7: Docs, backup, PR
- [ ] `faults/README.md`: design, rules, how to add a fault, held-out protocol, P0/P1 integration
  assumptions, and a time-to-alert table (pending live). Back up the held-out files to
  `~/verdict-private/heldout-<date>.tar.gz` and record its sha256. Then commit, push, and run `gh pr create`.

### Task 8 (blocked on P1): live round-trips
- [ ] `faults/tests/test_live.py` (`@pytest.mark.live`): inject → expected alert within `timeout_s` →
  clear → `make status` green. Record median time-to-alert in the README.
