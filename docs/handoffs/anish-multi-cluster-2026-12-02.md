# Handoff: three cluster slots on machine A (M2), 2026-12-02

Branch `anish/multi-cluster`. Design and safety rules: `docs/platform/multi-cluster.md`. Slots as left tonight:

| Slot | Machine | Worktree | Cluster / context | Frontend | Receiver | Lock |
|---|---|---|---|---|---|---|
| 1 | `machine-a1` | `.claude/worktrees/live-gate-main` (drives the Tier 1 batch) | `verdict` / `kind-verdict` | :8080 | :9095 | `/tmp/verdict-cluster.lock` |
| 2 | `machine-a2` | `.claude/worktrees/cluster-2` (branch `slot/cluster-2`) | `verdict-2` / `kind-verdict-2` | :8180 | :9195 | `/tmp/verdict-cluster-verdict-2.lock` |
| 3 | `machine-a3` | `.claude/worktrees/cluster-3` (branch `slot/cluster-3`) | `verdict-3` / `kind-verdict-3` | :8280 | :9295 | `/tmp/verdict-cluster-verdict-3.lock` |

`make cluster-slots` (from any checkout of this branch) lists them with receiver health and lock holders. All commands below run from the repo's main directory, `~/verdict-live`, unless a `cd` says otherwise. Variant ids only ever go through files and stdin, never a command line.

## 0. Keep the slots' code current

Slots 2 and 3 were cut from this branch. After it merges (or to pick up any later fix, e.g. the `restartedAt` hand-back in #64, already merged here), for each slot:

```bash
cd ~/verdict-live/.claude/worktrees/cluster-2 && git fetch -q origin && git merge --no-edit origin/main && uv sync -q && make incident-receiver-stop incident-receiver-bg
```

(`cluster-3` the same.) Merge, don't reset: the slot branch carries its own fault commits and reverts.

## (a) Move the remaining Tier 1 train variants onto slots 2–3 now

Slot 1's batch (`tier1_gate --out results/tier1-train --cooldown 240 < results/t1-train-rest.txt`) takes the lock once per variant and saves labels after each. Stop it only **between** variants (lock file empty = cooldown), then split what is left three ways.

1. Stop slot 1's batch in its cooldown (waits for the current variant to finish and save). Match the
   slot's own venv path: every slot runs the same `tier1_gate` arguments, so a pattern without the
   path would also interrupt the other slots, possibly mid-variant while they hold their own lock.

   ```bash
   until [ ! -s /tmp/verdict-cluster.lock ]; do sleep 5; done; pkill -INT -f "$HOME/verdict-live/.claude/worktrees/live-gate-main/.venv/bin/python -m verdict_eval.tier1_gate"
   ```

   To stop slot *n* later, wait on `/tmp/verdict-cluster-verdict-<n>.lock` and match `.claude/worktrees/cluster-<n>/.venv/bin/python`.

2. Write the remaining variants to a file (prints only a count):

   ```bash
   cd ~/verdict-live/.claude/worktrees/live-gate-main && uv run python -c 'import json,pathlib as p; d={v["variant"] for v in json.loads(p.Path("results/tier1-train/tier1-gate-labels.json").read_text()).values()}; r=[v for v in p.Path("results/t1-train-rest.txt").read_text().split() if v not in d]; p.Path("results/t1-train-remaining.txt").write_text("".join(v+"\n" for v in r)); print(len(r), "remaining")'
   ```

3. Split into three shard files (round-robin) and hand two of them to the slots:

   ```bash
   cd ~/verdict-live/.claude/worktrees/live-gate-main && uv run python -m verdict_eval.tier1_shards split --shards 3 --out-dir results/t1-shards < results/t1-train-remaining.txt && cp results/t1-shards/shard-2.txt ../cluster-2/results/t1-shard.txt && cp results/t1-shards/shard-3.txt ../cluster-3/results/t1-shard.txt
   ```

   `tier1_shards` is on this branch; until slot 1's checkout has it, run step 3 from `~/verdict-live/.claude/worktrees/cluster-2` with `../live-gate-main/results/t1-train-remaining.txt` as input and `--out-dir ../live-gate-main/results/t1-shards`.

4. Restart slot 1 on shard 1 (same command as before, new input file):

   ```bash
   cd ~/verdict-live/.claude/worktrees/live-gate-main && export PATH="$PWD/.tools/bin:$PATH" VERDICT_LOCK_TIMEOUT_S=21600 PYTHONUNBUFFERED=1 ANTHROPIC_API_KEY="$(cat .secrets/anthropic-eval.key)" && nohup caffeinate -i uv run python -m verdict_eval.tier1_gate --out results/tier1-train --cooldown 240 < results/t1-shards/shard-1.txt >> results/tier1-train.log 2>&1 &
   ```

5. Start slots 2 and 3 (tokens are 24 h, so refresh them first; each slot has its own `.secrets/`, `runs/`, `results/`):

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && make kubeconfigs && export PATH="$PWD/.tools/bin:$PATH" VERDICT_LOCK_TIMEOUT_S=21600 PYTHONUNBUFFERED=1 ANTHROPIC_API_KEY="$(cat .secrets/anthropic-eval.key)" && nohup caffeinate -i uv run python -m verdict_eval.tier1_gate --out results/tier1-train --cooldown 240 < results/t1-shard.txt >> results/tier1-train.log 2>&1 &
   ```

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-3 && make kubeconfigs && export PATH="$PWD/.tools/bin:$PATH" VERDICT_LOCK_TIMEOUT_S=21600 PYTHONUNBUFFERED=1 ANTHROPIC_API_KEY="$(cat .secrets/anthropic-eval.key)" && nohup caffeinate -i uv run python -m verdict_eval.tier1_gate --out results/tier1-train --cooldown 240 < results/t1-shard.txt >> results/tier1-train.log 2>&1 &
   ```

6. When all three finish, merge labels and runs, then calibrate and fit as usual:

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && uv run python -m verdict_eval.tier1_shards merge --slot ../live-gate-main:results/tier1-train --slot .:results/tier1-train --slot ../cluster-3:results/tier1-train --out results/tier1-train-merged
   ```

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && make evidence-calibrate-tier1 EV_RUNS=results/tier1-train-merged/runs EV_LABELS=results/tier1-train-merged/tier1-gate-labels.json
   ```

   `merge` refuses a run id with two different labels or present in two slots' `runs/`.

## (b) Held-out eval shards on all slots, after pre-registration

Each slot is one eval machine; with Sid's Mac that is four machines (`A` = a1, `B` = a2, `C` = a3, `D` = Sid). Weights are measured relative speed (see "Measured" in `docs/platform/multi-cluster.md`; 1.0 = no slowdown).

1. Plan (at pre-registration, committed with it). Keep families on one machine if the timing comparison says fault timing depends on the slot (`--by-family`):

   ```bash
   uv run python -m verdict_eval plan-shards --split heldout --machines 4 --weights 1,1,1,1 --seed 20261207 --out eval/shards/heldout-4.json
   ```

2. Every slot on the pre-registration commit, clean tree (the slot branch only holds fault commits, so moving it is safe):

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && git fetch -q origin && git switch -C slot/cluster-2 <prereg SHA> && uv sync -q && make incident-receiver-stop incident-receiver-bg
   ```

   (Same for `cluster-3`, and `git checkout <prereg SHA>` in slot 1's checkout.)

3. Held-out files, local copy only (git-ignored, never committed or uploaded), then verify in each slot:

   ```bash
   cp -Rp ~/verdict-live/.claude/worktrees/live-gate-main/faults/heldout ~/verdict-live/.claude/worktrees/cluster-2/faults/ && cd ~/verdict-live/.claude/worktrees/cluster-2 && make heldout-verify
   ```

4. Same setup on every machine, compared before starting:

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && make kubeconfigs && uv run python -m verdict_eval validate && scripts/machine-manifest.sh --split heldout --shard eval/shards/heldout-4.json > ~/manifest-a2.json
   ```

   ```bash
   diff <(jq -S 'del(.recorded_at, .host)' ~/manifest-a1.json) <(jq -S 'del(.recorded_at, .host)' ~/manifest-a2.json)
   ```

   Take manifests on idle slots: during an incident `git_sha` is the fault commit.

5. Run (slot 2 shown; slot 1 uses `:A`, slot 3 `:C`, Sid `:D`). `MAX_USD` is split per machine automatically:

   ```bash
   cd ~/verdict-live/.claude/worktrees/cluster-2 && make kubeconfigs && caffeinate -i uv run python -m verdict_eval run --split heldout --systems verdict,baseline --shard eval/shards/heldout-4.json:B --results-dir results/heldout-2026-12-04
   ```

6. Afterwards: `uv run python -m verdict_eval check-machines <each slot's results dir>`; the report shows time metrics per machine, so slot contention is visible.

## Open

- `evidence/logs.py` still pins `--context kind-verdict` (Abhinav's directory; request filed in `docs/platform/requests.md`).
- A 4th slot: not added (see the RAM numbers in `docs/platform/multi-cluster.md`).
- `make e2e AGENT=real` on any slot: see the practice-incident result in `docs/platform/multi-cluster.md`.
