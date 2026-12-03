# Running the held-out eval on two machines

**Dec 3 plan: five shards.** `a1`, `a2`, `a3` are three cluster slots on Anish's Mac (`docs/platform/multi-cluster.md`; run every command inside that slot's worktree), `b` is Sid's PC, `c` is Sid's Mac. Each shard runs whole families (`eval/shards/family-map-7.json`), with headline N=2 and ablation N=1. The rules are pre-registered in `eval/verdict_eval/PREREGISTRATION.md` §7. The slowest shard takes about 10.5 h, 15 h pessimistic (`docs/eval/budget.md`, "Five shards"). The steps below were written for two machines. Read **A** as "Anish's Mac (each slot `a1`–`a3`)" and **B** as "each of Sid's machines (`b`, `c`)". Use `eval/shards/heldout-7.json:<shard>` wherever they say `eval/shards/heldout-2.json:<A|B>`. Results land in `machine-<shard>/`.

**Make the plan** (Anish's Mac, held-out files present, before the pre-registration commit):

```bash
uv run python -m verdict_eval plan-shards --split heldout --family-map eval/shards/family-map-7.json --seed 20261207 --out eval/shards/heldout-7.json
```

```bash
uv run python -m verdict_eval prereg-lock --shard eval/shards/heldout-7.json
```

Every command runs from the repo root of a clean checkout of the **pre-registration commit**. `<set>` below is the run-set name, `heldout-2026-12-04`.

## 1. Before eval night (both machines)

1. **Same code.**

   ```bash
   git fetch origin && git checkout <pre-registration SHA>
   ```

   ```bash
   uv sync
   ```

   `git status` must be clean. A dirty tree fails `check-machines`.
2. **Cluster.** Bring it up with `make cluster-up` (pinned images, `platform/VERSIONS.md`), then check `make status` is green. Then run `make kubeconfigs`. It writes `.secrets/{reader,patcher,baseline}.kubeconfig`, and verdict-read refuses to start without the reader's file, so every run would stop as `mcp_unavailable`. Their tokens last **24 h**, so run it again right before each run in step 4 (below).
3. **API key.** In the Anthropic Console (same org for both keys), create a key for this machine and save it as `.secrets/anthropic-eval.key`, mode 600. The eval reads the key from this file only; an exported `ANTHROPIC_API_KEY` is ignored. `.secrets/` is git-ignored and blocked by the guards. Never paste the key into chat or a file anywhere else.
4. **Check the setup.**

   ```bash
   uv run python -m verdict_eval validate
   ```

   ```bash
   uv run python -m verdict_eval budget --split heldout
   ```

   `validate` must say OK. `budget` must report `plan limits pre-flight: FITS` (the eval's list-price cost against the $100 of credits).

## 2. Held-out files to machine B (Anish → Sid, off Git)

The held-out files live only in `faults/heldout/` (git-ignored) until the Dec 6 reveal. Never commit, push, upload or paste them.

On **A**:

```bash
make heldout-verify
```

```bash
make heldout-backup
```

```bash
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -in ~/verdict-private/heldout-<stamp>.tar.gz -out ~/verdict-private/heldout.tar.gz.enc
```

Send `heldout.tar.gz.enc` by AirDrop, or hand it over on a USB stick. Give Sid the passphrase another way (in person or by phone), never in the same channel as the file.

On **B**:

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in ~/Downloads/heldout.tar.gz.enc -out /tmp/heldout.tar.gz
```

```bash
tar -xzf /tmp/heldout.tar.gz -C faults && rm /tmp/heldout.tar.gz ~/Downloads/heldout.tar.gz.enc
```

```bash
make heldout-verify
```

`make heldout-verify` must pass on both machines: it checks every file against the committed `faults/heldout.sha256`.

## 3. Compare the machines before starting

On both machines:

```bash
scripts/machine-manifest.sh --split heldout --shard eval/shards/heldout-7.json > ~/manifest-$(hostname -s).json
```

Sid sends his file to Anish. Anish compares them, ignoring time and host:

```bash
diff <(jq -S 'del(.recorded_at, .host)' ~/manifest-A.json) <(jq -S 'del(.recorded_at, .host)' ~/manifest-B.json)
```

The diff must be empty. Fix any difference (images, tool versions, commit) before starting. The same check runs on the real results later (step 6).

## 4. Eval night

Keep the laptop awake and plugged in. The runs are long, so start them in a terminal that survives (tmux, or the Terminal app kept open), wrapped in `caffeinate -i`.

Refresh the 24-hour kubeconfig tokens **right before each of the two runs** (`validate` fails if they're more than 2 h old):

```bash
make kubeconfigs && uv run python -m verdict_eval validate
```

**Machine A**, headline then ablation:

```bash
caffeinate -i uv run python -m verdict_eval run --split heldout --systems verdict,baseline --shard eval/shards/heldout-7.json:a1 --results-dir results/heldout-2026-12-04
```

```bash
caffeinate -i uv run python -m verdict_eval run --split heldout --systems verdict --sie off --n 1 --shard eval/shards/heldout-7.json:a1 --results-dir results/heldout-ablation-2026-12-04
```

**Every other shard** (`a2`, `a3` in their slot worktrees, `b`, `c`): the same two commands with its own shard name in place of `a1`.

If a run stops (Ctrl-C, crash or reboot), run `make kubeconfigs` again, then repeat the same command with `--resume` added; finished runs are kept, and the resume records its own manifest (`machine/resume-<time>.json`) next to the first start. A run stopped by an API rate limit is retried later on its own and is not scored.

A held-out run refuses to start when:
- `config.yaml`, `agent/config.yaml`, `PREREGISTRATION.md`, the shard plan, the baseline prompt or `faults/heldout.sha256` differ from `eval/verdict_eval/prereg.lock.json`;
- this machine's held-out check fails;
- the systems or `--n` aren't the pre-registered ones: `verdict,baseline` with N=2, or `verdict --sie off` with N=1.

## 5. Results from B to A

On **B** (and likewise on Sid's Mac with `machine-c`), once both of its runs have finished:

```bash
uv run python -m verdict_eval pack results/heldout-2026-12-04/machine-b --out ~/eval-transfer
```

```bash
uv run python -m verdict_eval pack results/heldout-ablation-2026-12-04/machine-b --out ~/eval-transfer
```

`pack` refuses to write the tarball if anything inside trips the repo guards (held-out files or their hashes, secrets, ground-truth paths) or contains this machine's API key or OAuth token. Send both `.tar.gz` files and their `.sha256` files to A by AirDrop. Also send the hash itself another way (read it out, or a separate message), since a sidecar that travels with the tarball can be swapped with it. Anish checks that it matches the `.sha256` file before unpacking.

On **A**, for each tarball:

```bash
uv run python -m verdict_eval unpack ~/Downloads/heldout-2026-12-04-machine-b.tar.gz --dest .
```

`unpack` checks the outer `.sha256` and every file against the inner listing. It writes only under `results/` and `runs/`, refuses unsafe paths, and won't overwrite different files.

## 6. Check, merge, report (machine A)

```bash
uv run python -m verdict_eval check-machines results/heldout-2026-12-04/machine-a1 $SLOT2/results/heldout-2026-12-04/machine-a2 $SLOT3/results/heldout-2026-12-04/machine-a3 results/heldout-2026-12-04/machine-b results/heldout-2026-12-04/machine-c
```

```bash
uv run python -m verdict_eval merge results/heldout-2026-12-04/machine-a1 $SLOT2/results/heldout-2026-12-04/machine-a2 $SLOT3/results/heldout-2026-12-04/machine-a3 results/heldout-2026-12-04/machine-b results/heldout-2026-12-04/machine-c --out results/heldout-2026-12-04/merged
```

```bash
uv run python -m verdict_eval report --results-dir results/heldout-2026-12-04/merged
```

`$SLOT2` and `$SLOT3` are the slot worktrees (`.claude/worktrees/cluster-2`, `cluster-3`); the main checkout is slot `a1`. Repeat for `heldout-ablation-2026-12-04`.

- `check-machines` must print `machines equivalent`. Warnings about CPU or RAM are fine. It also fails when both machines are broken the same way: a held-out check that isn't `ok`, a version or image that wasn't recorded, or a fixture run. Any other difference means the two halves weren't run the same way. Don't score it: log it in Deviations and decide what to re-run. If the difference *is* a documented deviation (e.g. `prereg_sha256` after a Deviations entry and re-lock), pass `--accept prereg_sha256` to both `check-machines` and `merge`; it then shows as a warning.
- `merge` runs the same check itself and refuses machines that aren't equivalent. It writes `missing.json` with two lists:
  - `missing`: planned runs with no result. The merge fails on these. Finish them (`--resume`), or, only if they can't be run, pass `--allow-missing` and report them as not run.
  - `excluded_only`: planned runs whose every attempt was excluded (infra errors, a usage limit after the retry cap). The report counts these as not run.
- Run `data:validate-data` on the merged results before sharing them.

## 7. If a machine dies

The other machine finishes that machine's variants.

1. If the dead machine's result set can still be packed, unpack it on the surviving machine first (step 5).
2. Run the dead machine's shard there with `--resume`, for example on A:

   ```bash
   caffeinate -i uv run python -m verdict_eval run --split heldout --systems verdict,baseline --shard eval/shards/heldout-7.json:b --results-dir results/heldout-2026-12-04 --resume
   ```

   This continues shard b's plan in `results/heldout-2026-12-04/machine-b`, with its finished runs kept. If nothing could be recovered, leave out `--resume`.
3. Add a Deviations entry to `PREREGISTRATION.md`: what moved, when, and why. Run `uv run python -m verdict_eval prereg-lock --shard eval/shards/heldout-7.json` so held-out runs accept the edited file, and commit both together.

## 8. Dec 6 reveal

Anish runs `make reveal-heldout` on A, on or after Dec 6. It commits `faults/heldout/` in place, with a marker, after checking every hash. Review the commit, then push.

Before pulling the reveal, Sid deletes his private copy and the archive, so Git doesn't refuse the pull over untracked files:

```bash
rm -rf faults/heldout
```

```bash
rm -f ~/verdict-private/heldout*
```

After the pull, `make heldout-verify` should pass on the committed files.
