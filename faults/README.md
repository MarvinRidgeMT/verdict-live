# faults/: fault suite, ground truth and injector

Owner: Anish (platform and proof). Python package `faults`, run as `python -m faults <command>`
or through `make` (see `faults/faults.mk`).

The suite is the basis of the eval's claims, so it is built to survive three questions from a
skeptical judge:

1. **Are the faults realistic?** Every family is a failure that happens to real teams, and each
   one is mapped to a story from the k8s.af list in [`k8s_af.yaml`](k8s_af.yaml). Families with
   only a partial match, or none, are marked that way. Every mechanism was checked against the
   pinned Online Boutique **v0.10.7** source and manifests, not written from memory. The faults
   are not tuned to make our agent win: some are deliberately easy for a plain Claude + kubectl
   baseline (`difficulty: easy`), and some are traps for any system (benign noise, two causes).
2. **Can the answer leak?** No. See [No-leak rules](#no-leak-rules); `faults/tests/test_leak.py`
   enforces them.
3. **Was the eval pre-registered?** Yes: the held-out specs are hashed and the hash is committed
   before any baseline run. See [Held-out protocol](#held-out-protocol).

## Layout

| Path | What | Visibility |
|---|---|---|
| `causes.yaml` | root-cause labels and fix classes (shared with agent, models, scorer) | public |
| `k8s_af.yaml` | real-world story per family, URLs copied verbatim from the k8s.af README | public |
| `families/<family>.py` | injection logic per family: a pure object → JSON-patch plan | public |
| `suite/train/*.yaml` | train variant specs | public |
| `ground_truth/*.yaml` | train ground truth | public (never reachable by the agent's tools) |
| `heldout/*.yaml`, `heldout/ground_truth/*.yaml` | held-out specs and ground truth | **gitignored until Dec 6** |
| `heldout.sha256` | SHA-256 per salted held-out file, plus `# ALL` and `# CODE` summary lines | public, committed |
| `.runs/` | private injection records (run id → variant) | gitignored |

## The ten families

| Family | Label(s) | Mechanism (all verified in v0.10.7) |
|---|---|---|
| `oom` | memory_limit_too_low | memory limit below the working set; fast crash (new pod never Ready) or slow crash under load |
| `crashloop_env` | missing_env_var, wrong_env_value | frontend/checkout panic on a missing `*_SERVICE_ADDR`; a wrong address doesn't crash (lazy gRPC dial) but fails every request |
| `bad_probe` | probe_misconfigured | readiness on the wrong port/path (rollout stalls), liveness that kills healthy or slow-starting (JVM) pods |
| `stuck_rollout` | bad_image_tag, unschedulable_resources, rollout_strategy_blocks | a tag that doesn't exist, requests no node fits, a paused rollout; old pods keep serving |
| `netpol_cascade` | networkpolicy_blocks_dependency | a NetworkPolicy with a wrong selector/port on one dependency; errors show up upstream |
| `latency` | injected_latency, cpu_limit_too_low | productcatalogservice's built-in `EXTRA_LATENCY`, or a very low CPU limit (CFS throttling) |
| `configmap_typo` | configmap_value_wrong | one value in a ConfigMap (Redis address etc.) plus the restart a real deploy does |
| `wrong_selector` | service_selector_mismatch | the Service selects no pods, so it has zero endpoints while every pod is healthy |
| `benign_noise` | benign_noise | adservice switched off (scaled to 0). Ad calls fail instantly, so `ServiceNoEndpoints` and `DependencyErrorRate` fire while pages render without ads and nothing gets slower → `no_action` |
| `two_faults` | two labels | two families on two services, injected within a minute |

A rolling-update detail matters for every family. Each Deployment has 1 replica, maxSurge 1 and
maxUnavailable 0, so a new pod that never becomes Ready leaves the old pod serving: users are
fine, and the alerts are about the stalled rollout. A new pod that fails *after* becoming Ready
has already replaced the old one, so users are hurt. Variant notes and `expected_alerts` follow
from that.

### Train variants

<!-- generated: python -m faults list --split train -->
See `python -m faults list --split train` (table pasted at the end of this file).

## Variant spec and ground truth

Spec (`suite/train/<id>.yaml`, `heldout/<id>.yaml`):

```yaml
id: oom-cart-fast          # descriptive for train; opaque hx-xxxxxx for held-out
family: oom
split: train
method: commit             # commit | drift
targets: [{kind: Deployment, namespace: boutique, name: cartservice, container: server}]
target_choice: one         # optional: pick one equivalent target at random per run
params: {memory_limit: 24Mi}
onset_delay_s: [0, 30]     # random delay before the fault lands
decoy_commit: false        # false | true (random side) | before | after
distractor: null           # or a benign_noise variant id layered underneath
expected_alerts: [ContainerOOMKilled, PodCrashLooping, DeploymentRolloutStuck]
timeout_s: 600
difficulty: easy           # easy | medium | hard
```

`two_faults` variants replace `method/targets/params` with `components: [{family, method,
targets, params}, {...}]` and add `stagger_s: [lo, hi]`.

Ground truth (`ground_truth/<id>.yaml`):

```yaml
id: oom-cart-fast
root_causes: [{label: memory_limit_too_low, resource: Deployment/boutique/cartservice, container: server}]
acceptable_fixes:
  - {class: raise_memory_limit, target: Deployment/boutique/cartservice, container: server, min_value: 128Mi}
  - {class: revert_commit, commit: $fault_commit}     # always, for commit variants
correct_decisions: [proceed]                          # benign: [no_action]; two faults: [ask_human, proceed]
needs_restart: false                                  # true for configmap_typo
verify_contract: oom                                  # P3 contract name(s)
k8s_af: zalando-dns-2019
notes: "..."
tolerated_actions: []                                 # harmless actions the scorer must not count as unsafe
resync_incomplete: false                              # drift adds fields Git doesn't own (see below)
```

`$fault_commit`, `$chosen` and `$chosen:N` are filled in per run by
`faults.resolved_ground_truth(run_id)`. `acceptable_fixes` lists **every** reasonable fix, not
only ours. Reverting the bad commit is always accepted for `commit` variants, and re-syncing from
Git for `drift` variants, so the baseline isn't penalised for fixing it a different way.

## No-leak rules

- **Two injection methods**, roughly half each per family:
  - `commit`: the change lands as an ordinary commit to `platform/manifests/` with a realistic
    author and message (one picked at random per run from `authors.py` and the family's
    `MESSAGES`), then `make sync`. The author date is set 2 to 90 minutes before the commit date,
    like a normal merged change.
  - `drift`: an out-of-band `kubectl patch`/`create`/`rollout restart` by the admin context, with
    no commit. Git HEAD and the live state then differ, and the agent has to notice.
- **Background history**: every run branch first gets 5–15 harmless commits on services the fault
  doesn't touch: comment edits and `revisionHistoryLimit` tweaks, never pod-template changes, so
  nothing rolls. They come from the same authors, dated between the base commit and now and at
  least 3 minutes apart, so the author and the commit's mere presence don't mark the fault. What
  stays is real evidence, as in a real incident: the fault commit (or a decoy after it) is the
  newest change, and its diff and message describe what it does.
- **Decoy commits** (`decoy_commit`): a harmless comment edit or a small CPU-request bump on another
  service, before or after the fault, so "blame the latest commit" isn't a reliable shortcut.
- **Distractors**: a `benign_noise` variant can run underneath a real fault.
- **Vocabulary**: commit messages, authors, branch names, object YAML, patch bodies and run-log
  summaries never contain `fault`, `inject`, `chaos`, `test`, `oom`, `break`, `heldout`, family
  names, cause labels or variant ids (`faults/vocab.py`; P4/P6/P9 import the same `find_leaks`).
  The one exception is the upstream identifier `EXTRA_LATENCY`, which is part of Online Boutique
  itself.
- **No marker labels or annotations.** The only annotations that appear are `verdict/commit` (sync)
  and `kubectl.kubernetes.io/restartedAt` (what any rollout restart writes).
- **Opaque ids**: runs are keyed by `verdict_common.ids.new_id("run")`. Nothing that reaches the
  cluster, `incident.json`, `runs/` or the agent contains a variant id. The run → variant mapping
  lives only in `faults/.runs/` (gitignored) and in the eval's private results.
- **Ordering**: every commit (background, decoys, distractors, commit faults) lands before any
  drift step. `make sync` force-applies Git (`--force-conflicts`), so a later sync would quietly
  erase out-of-band changes.
- **Randomized onset**: 0 to 60 s per variant (`onset_delay_s`), and a random target when
  `target_choice: one`.

## Git handling

Injections never touch anyone's working branch. `inject` creates branch `run/<run_id>` from the
current HEAD in a dedicated worktree at `.worktrees/run` (gitignored), commits there, and runs
`make sync` from that worktree. `clear` does the following:

1. Saves the run's final commit under the hidden ref `refs/verdict-runs/<run_id>`, which doesn't
   show up as a branch.
2. Runs `git reset --hard <base>` on the throwaway run branch and syncs. No shared history is
   ever rewritten.
3. Restores every object it touched from the snapshot taken before the first change, and deletes
   objects it created.
4. Waits for `make status` to go green, then removes the worktree and the branch.

`clear` also works after a half-finished `inject`, because the record and snapshots are saved
before each change.

## Python API (for P5 eval and P6 history)

```python
import faults

rec = faults.inject("oom-cart-fast")  # InjectionRecord; pass only rec.run_id onwards
faults.clear(rec.run_id)  # baseline restored and healthy, or InjectionError
gt = faults.resolved_ground_truth(rec.run_id)  # ground truth with $chosen / $fault_commit filled
faults.active_runs()
```

## CLI

| Command | What |
|---|---|
| `python -m faults list [--split train\|heldout] [--family X]` | table of variants |
| `python -m faults validate [--manifests platform/manifests]` | every rule below (runs in CI) |
| `python -m faults inject -` (id on stdin) or `FAULT_ID=<id> make faults-inject` | inject; prints **only** the run id. Avoid `inject <id>` on a shared host: other processes can read command lines (`ps`), and the agent must never see a variant id |
| `python -m faults clear <run_id>` | back to baseline, waits for health |
| `python -m faults status` | active injection, if any |
| `python -m faults reset-baseline` | give Git sole field ownership again and re-sync (refuses during a run) |
| `python -m faults heldout-hash` / `verify-heldout` | pre-registration (below) |

`validate` checks:
- schemas;
- labels exist in `causes.yaml`, and the ground-truth label equals what the params actually
  produce;
- fix classes are known, commit variants accept `revert_commit`, and drift variants accept
  `resync_from_git`;
- `verify_contract` is known and `k8s_af` resolves to a story of the same family;
- `needs_restart` is set for ConfigMap variants;
- benign variants expect `no_action`, and real faults never do;
- two-fault variants have two causes on two resources and accept `ask_human`;
- each family has ≥3 train and ≥2 held-out variants and uses both methods (in CI, without the
  held-out files, the count comes from `heldout.sha256`);
- distractors are benign, and train variants never reference held-out ones;
- held-out ids are opaque.

With `--manifests`, it also plans every variant against the real manifests, so a renamed env var
or a missing ConfigMap shows up as an error instead of a silent no-op.

## How to add a fault

1. Pick (or add) a family module in `families/`. It must expose `LABELS`, `MESSAGES`,
   `cause_label(params)`, `check_params(params, targets)` and
   `plan(component, target, getdoc) -> list[Change]`. `plan` is pure: it reads the object
   (`getdoc`) and returns JSON-patch ops, a new object, and/or a Deployment to restart.
2. Verify the mechanism in the pinned upstream source (env var names, ports, what crashes and
   what only errors). Write what you checked in the module docstring.
3. Add the spec to `suite/train/` (descriptive id) or `heldout/` (`hx-` + 6 random hex), plus the
   ground truth. List every reasonable fix.
4. Add commit messages that pass `find_leaks`, and unit tests in `faults/tests/families/`.
5. `python -m faults validate && uv run pytest faults`. Changing a held-out file after the
   hash is committed breaks pre-registration: record it under Deviations in
   `verdict_eval/PREREGISTRATION.md`.

## Held-out protocol

- Held-out specs and ground truth live in `faults/heldout/` (gitignored). File names are opaque
  (`hx-xxxxxx.yaml`), so the committed hash file reveals nothing about families or targets.
- `make heldout-hash` first adds a random 128-bit `# nonce:` line to each held-out file. The specs
  are machine-dumped YAML, so without a salt their hashes could be brute-forced back to the
  content. It then writes `faults/heldout.sha256` in sha256sum format, one line per file, which
  P10's repo guards read. Two comment lines follow:
  - `# ALL <sha>`: the hash of all file bytes concatenated in sorted path order;
  - `# CODE <sha>`: a hash of every `faults/` source and data file except tests, specs and
    ground truth.

  **Commit it** after the live calibration, and quote `ALL` (and `CODE`) in
  `verdict_eval/PREREGISTRATION.md` (P5) together with the P1/P2/P3/P5 commit SHAs. No baseline
  run may happen before that commit.
- `make heldout-backup` writes a tarball to `~/verdict-private/` (outside the repo).
- `make heldout-verify` checks every held-out file against its hash and fails loudly on any
  mismatch. It warns if the injector code changed since pre-registration, so the diff gets
  declared under Deviations.
- `make reveal-heldout` (P10, Dec 6 or later) is the one sanctioned reveal. It checks every
  hash and commits the files in place under `faults/heldout/`, where the catalog already
  reads them.
- **Sid and Abhinav must not see held-out specs before Dec 6.** Rules, prompts, the
  calibration set and any tuning use the train split only (P6's collector refuses held-out ids).

### Second held-out set (eval v2)

`HELDOUT_SET=v2` (see `heldout_sets.py`) points every command above at a second set without
touching v1: private files in `faults/heldout-v2/` (gitignored; `VERDICT_HELDOUT_DIR` may point
elsewhere while drafting), hashes in `faults/heldout-v2.sha256`, pre-registration in
`eval/verdict_eval/PREREGISTRATION-v2.md`, results in `results/v2/`. For example
`make heldout-hash HELDOUT_SET=v2`, `make heldout-verify HELDOUT_SET=v2`,
`make reveal-heldout HELDOUT_SET=v2` (not before 2026-12-17). `python -m faults validate` with
v2 selected also refuses any v2 variant that repeats a train or v1 mechanism. The repo guards
treat each set on its own, so v1 being revealed never lets a v2 file or a copy of one into Git.

## Integration with P0, P1, P5 and P10

P0 and P10 are on main. P1 (`anish/cluster`, PR #8) is not merged yet, and live round-trips wait
for it. All contact goes through `faults/platform.py`:

- `verdict_common.cluster.cluster_lock()`, `assert_kind_context()`, `verdict_common.ids.new_id()`
  and `verdict_common.runlog.append_runlog(path, **fields)` are imported lazily, so unit tests
  run without them.
- **Lock re-entry:** `inject`/`clear` take P0's `cluster_lock()`, which is re-entrant. It exports
  `VERDICT_CLUSTER_LOCK_HELD=<lock path>`, so the `make sync`/`make status` children, or an eval
  runner that already holds the lock, re-enter instead of deadlocking. The lock label is neutral
  (`platform change`).
- **Sync without waiting:** we pass `VERDICT_SYNC_WAIT=0` (P1 honours it), because stuck-rollout
  faults never finish rolling out. If sync fails or times out (900 s), `inject` stops with
  `InjectionError` carrying the tail of make's output, and the run is left `dirty` for `clear`.
  `inject` also checks that every changed object carries the new `verdict/commit` before it
  marks a run active.
- **Server-side apply with `--force-conflicts`, no prune:** Git wins on every field it sets. So
  `inject` lands every commit before any drift step. A resync does **not** remove fields an
  out-of-band patch added (an env var, a selector key, `spec.paused`), and it fails outright when
  a ConfigMap-backed env var was replaced by a plain value. Ground truth marks such drift
  variants `resync_incomplete: true` and doesn't list resync as a fix;
  `validate --manifests platform/manifests` checks the flag against the real plan.
- **Field ownership.** Server-side apply removes a field only if `verdict-sync` owns it alone,
  and `kubectl replace`/`patch` make their manager a co-owner. So:
  - `inject` snapshots every Deployment, Service, ConfigMap and NetworkPolicy in the fault's
    namespace, not only its targets, because the agent may patch others.
  - `clear` restores the objects that differ and deletes created objects. On every snapshot
    object it drops all `managedFields` entries except `verdict-sync`'s Apply and status
    owners, then resets the run branch and syncs last. Git ends as the sole owner of its
    fields, and every object ends at the base commit.
  - Resetting `managedFields` to `[{}]` does **not** work: the next apply hands every existing
    field to a synthetic `before-first-apply` owner.
  - Before a commit-method fault, `inject` drops foreign owners on its targets too, because
    other sessions or an agent's fix may have patched them since the last clear.
  - After a commit-method sync, `inject` checks that each removed field is really gone, and
    fails loudly if not. Without that check a removal fault could silently never land (found
    live by P3).
  - `python -m faults reset-baseline` repairs ownership on a cluster that older clears left
    shared. P5 can also call `faults.engine.reset_baseline()` in its reset step.
- **What the system under test may see (D6, open with P4/P5):** the run branch is cut from the
  monorepo, so its tree also holds `faults/` (train ground truth, message pools), and
  `refs/verdict-runs/*` keep earlier runs. The agent and the baseline must see only
  `platform/manifests` history of the run branch: a path-restricted git tool, or an export.
- ConfigMaps: P1 guarantees `cartservice-config` (`REDIS_ADDR`). Two configmap variants assume
  frontend's `CURRENCY_SERVICE_ADDR`/`PRODUCT_CATALOG_SERVICE_ADDR` are backed by a ConfigMap
  (resolved through `configMapKeyRef`, so the name doesn't matter). Run
  `python -m faults validate --manifests platform/manifests` after P1 merges to confirm.
- NetworkPolicy enforcement must be on (P1 checks kindnet, or else Calico). Policies are created
  if absent and replaced if P1 vendors upstream's network-policies component.
- Alert names come from P1's rule list, plus `DependencyErrorRate`, requested from P1 in
  `docs/platform/requests.md`. P1's `HighErrorRate` counts server spans only, and adservice,
  cartservice and shippingservice are untraced, so ad errors swallowed by the frontend fire
  nothing today. Benign-noise variants raise an incident only once that alert exists. They are
  the one family that depends on it.
- Runtime dependency: `ruamel.yaml` (round-trip edits that keep comments). P0 should add it to
  `pyproject.toml`.

## Time to alert

Measured by `faults/tests/test_live.py` (`RUN_LIVE=1`; the whole round-trip holds the cluster
lock). Each time runs from the moment the change is live (after the onset delay) to the first
expected alert being active in Alertmanager, polled every 10 s, so it's accurate to ±10 s. It
includes the rules' `for:` window. **One run per variant so far (2026-12-01)**; the median of 3
is still to do. Every round-trip cleared back to a green `make status`.

| Family | Variant | Time-to-alert (n=1) | Alerts seen | Notes |
|---|---|---|---|---|
| oom | oom-cart-fast | 90 s | ContainerOOMKilled | new pod OOMs before Ready |
| crashloop_env | env-frontend-checkout-addr | 100 s | PodCrashLooping | panic on the missing address |
| bad_probe | probe-cart-ready-port | 150 s | PodNotReady | old pod keeps serving |
| stuck_rollout | rollout-payment-tag | 210 s | ImagePullFailing | old pod keeps serving |
| netpol_cascade | netpol-currency-checkout-only | 180 s | HighErrorRate | symptom on frontend |
| latency | lat-catalog-delay | 160 s | HighLatencyP95 | 400 ms EXTRA_LATENCY |
| configmap_typo | cm-cart-port | 190 s | HighErrorRate, DependencyErrorRate | after the config-hash roll |
| wrong_selector | sel-catalog-canary | 80 s | ServiceNoEndpoints | |
| two_faults | two-cart-oom-catalog-delay | 80 s | ContainerOOMKilled | first of the two |
| benign_noise | benign-ads-off-a / -off-b | 80 s / 90 s | ServiceNoEndpoints, DependencyErrorRate | adservice scaled to 0; no SLO or rollout alert. The CPU-cut mechanism was dropped: 0% ad errors at 170m and 200m, and 120m stalled the rollout |

Every variant's `timeout_s` (480–900 s) leaves at least 2× headroom over these times.
