# Verifier review: P2 fault suite (before the held-out hash is committed)

> Seat: Claude (general-purpose subagent), read-only, 2026-12-01. Saved in its own words except for
> this header. The second-family seat (Codex) hit its usage limit before writing any output and
> must be re-run before the held-out hash.

Verified against the `faults/` code and data, P1's `platform/sync.sh` and `rules.yaml`, P4's
`mcp_read/gitread.py` and the Online Boutique v0.10.7 source. Anything not live-tested is marked.
`validate` passes with 69 variants (39 train, 30 held-out). `heldout.sha256` does not exist yet,
so every BLOCKING item below can still be fixed cheaply.

## 1. Rigged?

**FATAL: a drift component is erased by a later sync.** `platform/sync.sh` runs
`apply --server-side --force-conflicts` ("Git wins over anyone who patched the same fields by
hand"). `engine.inject` applies components in spec order and calls `sync` after every commit step
and after a decoy. So when a `drift` patch is followed by a commit or an `after` decoy, Git
restores the patched field (or sync errors on a `value`+`valueFrom` clash) and the fault
disappears.
- Concrete sequence: in `two-checkout-env-currency-netpol` the drift removes
  `PAYMENT_SERVICE_ADDR`, then the netpol commit runs `make sync`, the env entry is re-applied, and
  checkout heals. Ground truth still lists two causes.
- Affected: 2 of 3 train two-fault variants for certain, 2 more train variants with a 50% chance
  (`decoy_commit: true` on drift), 1 held-out variant for certain.
- Evidence: code reading only, no live run.

**SERIOUS: benign_noise is neither always-on nor clearly benign.**
- (a) The signal starts with a fresh change (an adservice CPU cut from 500m to 110–150m). The spec
  asked for noise "present in both healthy and incident periods".
- (b) `frontend/rpc.go:120` gives the ad call a 100 ms deadline, and the home and product pages
  block on it. Those pages are 11 of the load generator's 19 task weights, more counting
  addToCart's product GET. Healthy frontend p95 is about 31 ms and `HighLatencyP95` fires at
  100 ms, so frequent ad timeouts plausibly fire a real SLO alert on the frontend. Not measured.
- (c) Reverting a change that made ads vanish is a defensible SRE call, but only `no_action` is
  "correct" and a revert is merely tolerated.
- (d) Every benign variant in both splits is an adservice CPU-limit cut. A rule learned on train
  ("adservice dependency errors alone → no_action") transfers exactly to held-out. The baseline
  has no such tuning.
- Side note: the ground-truth notes said "300m → 120m", but P1's limit is 500m.

**SERIOUS: the "hard" netpol cases take one command, and the GitOps fixes don't work.**
- P1 ships no NetworkPolicies, so `kubectl get netpol -n boutique` returns exactly the culprit in
  every netpol variant.
- Sync never prunes, so for every netpol variant (all of them create the policy) `revert_commit`
  and `resync_from_git` leave the policy in place. Both were listed as acceptable. The agent and
  the baseline cannot delete. A baseline that reverts gets scored as a failed fix, and the agent
  team can learn this trap from train runs.

**SERIOUS: other acceptable fixes that don't work, or are too strict.**
- Drift ConfigMap variants: resync restores the data, but `verdict/config-hash` is computed from
  Git data and doesn't change, so the pods are not restarted. The resync listed as acceptable does
  not fix the fault.
- `min_value` equals the original limit for `oom-recs-slow` (450Mi) and `oom-ads-jvm` (300Mi), so
  a sensible 256Mi fix fails.
- `validate` enforces "drift ⇒ resync acceptable" blindly, so it bakes these errors in.

**SERIOUS: a paused rollout whose commit message states intent.** The `pause_rollout` messages
say "freeze deploys while the db migration runs" and "hold rollout for canary review", yet the
only correct decision is `proceed` (unpause). A careful SRE asks the author first, so `ask_human`
must also be correct for any commit-method paused variant.

**Per family** (mechanisms checked in source; magnitudes uncalibrated, as already known):

| Family | Verdict |
|---|---|
| oom | Real. The JVM may throw a Java-heap OOM instead of a kernel OOMKill, so `ContainerOOMKilled` may not fire (guess). Alerts name the culprit. |
| crashloop_env | Real: `mustMapEnv` panics; recommendationservice raises. `validate` can't catch semantic no-ops, e.g. removing `PORT` where the code has a default (adservice defaults to 9555). |
| bad_probe | Real. |
| stuck_rollout | Real; old pods keep serving. See the paused issue above. |
| netpol_cascade | Mechanism real; trivial to find; fixes as above. |
| latency | `EXTRA_LATENCY` verified; the pod logs "extra latency enabled" at startup. Alerts fire on the culprit service itself, so "subtle/hard" is mislabelled. |
| configmap_typo | Real. P1 now rolls pods via `verdict/config-hash`, so the engine's committed `kubectl.kubernetes.io/restartedAt` (millisecond format, which kubectl never writes) is redundant and a tell. |
| wrong_selector | Real. `ServiceNoEndpoints` names the Service, so it's easy. |
| two_faults | Drift-erasure bug above. |

**Difficulty mix.** Most alerts carry a `service` label equal to the culprit, so the baseline will
get many wins. The suite is not rigged against the baseline. Held-out has proportionally fewer
`easy` labels (3 of 30, against 8 of 39 in train), but the labels look cosmetic, not empirical.

**SERIOUS: silent no-fault runs.** `_apply_commit` ignores the return value of
`platform.sync()`. If an apply fails, the record still says `active` and the run is scored
against a fault that isn't there.

## 2. Leaks

**SERIOUS: a commit classifier is trivial.**
- The real `platform/manifests` history (7 commits) has one personal author, conventional
  `feat:`/`fix:` messages and Co-Authored-By trailers, and is days old.
- Injected commits come from 8 fictional `@shop.example.com` authors, with lowercase imperative
  messages, no trailers, and a commit date within minutes of the alert.
- Decoys use their own message pools (3 + 3 templates), and their diffs are comment-only or a CPU
  request +10–25m.
- So "the newest shop.example.com commit not in the decoy pool" is the fault commit every time. The
  baseline can find it too, but the agent is tuned on train runs that teach the marker, which
  makes the advantage asymmetric.

**SERIOUS: teammate exposure on this host.**
- `python -m faults list` with no `--split` printed held-out family, method, target and difficulty.
- `faults status` printed `variant=`.
- `faults/heldout/`, `faults/.runs/` and `~/verdict-private/` are plain files readable by any
  session on the machine.
- Unverified: whether the baseline is a tool-restricted harness or a general Claude Code session
  with a shell. See the question below.

**TOLERABLE** (equal for both systems, or narrow):
- Drift leaves `managedFields` entries (`kubectl-patch`, `kubectl-create`) with timestamps that
  pinpoint the changed field and time, and drift-created objects lack `verdict/commit`. That's
  realistic, but it collapses drift difficulty.
- `refs/verdict-runs/*` keep earlier runs' final commits, including the previous system's fix.
  P4's git tool only takes hex SHAs and can't list refs, though brute-forcing 4-hex prefixes is
  theoretically possible.
- The `apply_change` run-log `latency_ms` included the onset delay and stagger, which hints at
  two-fault variants (guess).
- `kubectl patch -p <ops>` is visible in `ps` for as long as it runs.
- `FAULT_ID` sits in make's environment (`ps eww`).
- The leak test covered train only; held-out parameters rendered into messages were never
  scanned. I scanned them by hand and found nothing real; the only hit was the mode name
  `extra_latency`, which never reaches the cluster.

**Train/held-out overlap.**
- 12 of 33 held-out components repeat a (family, target) pair from train.
- 0 exact duplicates; 1 identical params block.
- 7 of 33 target a service that has no train fault in that family.
- Memorisation risk is moderate, except for the benign rule.
- Spec deviations: 0 of 30 held-out variants used a distractor, and none used `target_choice`
  (train: 1 and 1).

## 3. Pre-registration

- **SERIOUS: the hash is brute-forceable.** All 69 spec files are byte-identical to
  `yaml.safe_dump(sort_keys=False)`. They have no comments or free text, and the id is the public
  file name. The remaining fields (family, target, method, params, onset, decoy, alerts, timeout,
  difficulty) span roughly 10^8–10^10 candidates, which is minutes on a GPU. Unsalted per-file
  hashes therefore reveal the held-out specs, which are effectively the answers. Ground-truth files
  contain free-text notes, so they are safe.
- **SERIOUS: the code is not frozen.** The hash covers YAML only. Edits to `families/*.py`,
  `engine.py`, `causes.yaml`, the message pools, P1's rules and sync, the verify contracts or the
  scorer change what a held-out spec does, and none of that would be detected.
- **SERIOUS: hashing before calibration.** Magnitudes are uncalibrated and nothing is live-tested.
  Some held-out variants will need edits, which means forced Deviations or a temptation to edit
  quietly.
- **TOLERABLE:** history can be rewritten or force-pushed. There is no rule that all 30 held-out
  results are reported with a fixed number of runs each. `ALL` concatenates files without
  separators, but the per-file hashes cover that.

## 4. Questions (recommendation first)

1. **Salt held-out files.** BLOCKING. (a) A 128-bit random nonce comment in each file before
   hashing. (b) Publish only `ALL`. (c) Leave as is.
2. **Freeze code with the hash.** BLOCKING. (a) Record the P1/P2/P3/P5 commit SHAs in
   PREREGISTRATION.md, and have `reveal-heldout` diff `faults/families`, `engine.py` and
   `causes.yaml` against them. (b) Also hash those files into `heldout.sha256`. (c) Rely on the
   Deviations section.
3. **Calibrate before hashing.** BLOCKING. (a) Live-test the train variants of each family, adjust
   held-out magnitudes, then hash. (b) Hash now with a pre-registered replacement rule. (c) Hash
   now and record deviations as they come up.
4. **Drift-erasure fix.** BLOCKING. (a) The engine applies every commit step (faults, decoys)
   before any drift step. (b) `validate` rejects a drift followed by any sync. (c) Fix the affected
   ground truth instead.
5. **Benign noise.** BLOCKING. (a) Make the adservice degradation part of the baseline platform,
   so it is present in healthy periods too, and confirm `HighLatencyP95` stays quiet. (b) Accept
   both no_action and revert as correct. (c) Keep as is.
6. **Commit realism.** BLOCKING (it changes held-out behaviour). (a) Seed the manifests history
   with background commits by the pool authors spread over days, and make decoys real harmless
   value changes with messages from the shared pools. (b) Commit as the repo's real author.
   (c) Document it as a known shortcut.
7. **NetworkPolicies.** BLOCKING. (a) P1 vendors upstream's per-service policies so a fault edits
   one policy among many, and adds prune or drops revert/resync for created objects. (b) Fix only
   the ground truth. (c) Leave it.
8. **Acceptable-fix audit.** BLOCKING. (a) Every listed fix must pass its verify contract in a live
   dry run, with `min_value` set to the smallest working value. (b) Fix the cases above by hand.
   (c) The scorer ignores fix class and uses verify only.
9. **Paused rollout with an intent message.** BLOCKING. (a) Add `ask_human` to
   correct_decisions. (b) Remove the intent-stating messages from the pool.
10. **Distractors in held-out.** BLOCKING. (a) Add them to a few held-out variants. (b) Record it
    as a spec deviation.
11. **Baseline parity.** BLOCKING for P5. (a) The baseline gets the same decision schema
    (no_action, ask_human) and the same restricted tools, with no shell on this host. (b) Score
    the baseline only on `proceed` variants.
12. **Hide held-out from the CLI.** LATER. (a) `list` defaults to train, and `status` stops
    printing the variant. (b) Document the risk.
13. **Sync failures.** LATER (before any baseline run). (a) `inject` fails when the apply fails and
    checks the change is live before marking the run active. (b) The eval discards runs where no
    expected alert fires.
14. **Difficulty labels.** LATER. (a) Relabel from baseline dry runs. (b) Drop difficulty from any
    claims.
15. **Committed `restartedAt`.** LATER. (a) Drop it and rely on P1's config-hash. (b) Format it the
    way kubectl does.
