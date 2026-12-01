# CI and repo guards (owner: Anish)

Three people and many Claude Code sessions push to one repo until Dec 7. CI stops us breaking each other's contracts. The guards make sure the two things that would embarrass us on judging day can't happen: **held-out faults or ground truth in Git before the reveal** (that breaks pre-registration) and **secrets in Git** (the repo goes public before submission).

## For teammates (once)

```bash
make hooks
```

- Branch as `<name>/<topic>` (for example `sid/agent-loop`), open a PR into `main`, merge when **fast-ci** is green.
- Run `make ci` before pushing if you want the CI answer locally.

## Badge (for Sid's README)

```markdown
[![ci](https://github.com/MarvinRidgeMT/verdict-live/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MarvinRidgeMT/verdict-live/actions/workflows/ci.yml)
```

While the repo is private, the badge only renders for people signed in with access. It works for everyone once the repo is public.

## What runs where

| Check | pre-commit (`make hooks`) | `make ci` | fast CI (every push and PR) | e2e (nightly, manual) |
|---|---|---|---|---|
| ruff check + format | staged `.py` | yes | yes | |
| pytest (no `live` tests) | | yes | yes | |
| contracts: `contracts/examples/` + every `samples/` and `fixtures/` JSON | | yes | yes | |
| faults: `python -m faults validate` + faults leak test | | yes | yes | |
| manifests: `kustomize build platform/manifests` → `kubeconform -strict` | | yes | yes | |
| guards: held-out, held-out hash, secret paths, ground-truth paths, large files | staged files | tree + full history | tree + full history | |
| secrets: gitleaks | staged diff | full history | full history | |
| kind stack up → OOM train variant → incident.json → verify | | | | yes (see [e2e](#e2e)) |

Every fast-CI step calls `scripts/ci/run.sh <step>`, the same script `make ci` runs, so local and CI results match. A step whose code doesn't exist yet prints a notice and passes (for example `SKIP manifests: no platform/manifests/kustomization.yaml yet (P1)`), so nobody fixes CI for code that isn't there. The workflow job is called **fast-ci**; that's the required status check for `main`.

Typical fast-CI time: about 20 seconds of job time on `ubuntu-latest` (2 vCPU / 8 GB while the repo is private; first run measured at 19 s), well under the 5-minute target. `make ci` locally takes about 6 s after the first run. Every check step runs even if an earlier one failed, so one run shows every problem.

Pinned tools (gitleaks 8.30.1, kubeconform 0.8.0, kustomize 5.8.3) are downloaded by `scripts/ci/tools.sh` into `.tools/bin` (git-ignored). Each download is checked against the sha256 committed in that script, and the install refuses on a mismatch.

## Contracts

`scripts/ci/contracts_check.py` validates every `*.json` / `*.jsonl` in `contracts/examples/` and in any `samples/` or `fixtures/` folder. The schema comes from the first token of the file name (split on `.`, `_`, `-`): `verdict.json`, `verdict_oom.json` and `verdict-2.json` all use `contracts/verdict.schema.json`. In `.jsonl` files every line is checked. Files with no matching schema (for example `evidence.json` until there's an evidence contract) are listed as skipped, not failed. To keep a deliberately invalid fixture for a negative test, start its name with `invalid` or `bad`, which matches no schema.

## Guards

Code: `scripts/guards/` (library `guardlib.py`, CLI `check.py`, `secrets.sh`, `reveal_heldout.py`), gitleaks config `.gitleaks.toml`.

| Guard | Fails when |
|---|---|
| `heldout` | any file under `faults/heldout/`, any held-out ground truth (a path component under `faults/` starting with `heldout`, for example `faults/ground_truth/heldout/…`) or fault run state (`faults/.runs/`) is committed, outside the reveal |
| `heldout-hash` | any non-empty file anywhere has a sha256 listed in `faults/heldout.sha256` (copies under other names), outside the reveal |
| `secret-path` | `.env`, `.env.*` (except `.env.example` / `.sample` / `.template`), `*.kubeconfig`, `kubeconfig`, or anything under `.secrets/` |
| `gt-path` | code or config outside the allowlist mentions `faults/ground_truth`, `faults/heldout`, `faults/.runs`, `faults.ground_truth`, `Path("faults") / "ground_truth"`, or a bare `"ground_truth"` / `"heldout"` / `".runs"` string. Allowlisted: `faults/`, `eval/` (`verdict_eval`), `tests/` and any `tests/` dir or `test_*.py`, `docs/`, Markdown, Makefiles, `.github/`, the guards themselves |
| `large-file` | any file over 5 MiB (5,242,880 bytes). History data and run folders belong in archives, not Git |
| gitleaks | default rules plus `sk-ant-…` keys, SIE / Superlinked keys and tokens, kubeconfig `token:` and `client-key-data:`, and the `.env` / `*.kubeconfig` / `.secrets/` paths. Inline `gitleaks:allow` comments are ignored on purpose |

CI checks the **full history** reachable from the commit, not only the tree. The repo goes public, so a held-out file committed and then deleted would still be readable. If a guard fails on a commit in your branch, deleting the file in a new commit isn't enough. Rewrite your branch (`git rebase`, drop or amend the commit) before it merges. If it already reached `main`, tell Anish at once; a leaked held-out file means re-drawing the held-out set.

False positive? Don't work around it. Ask Anish to change the allowlist in `scripts/guards/guardlib.py` or `.gitleaks.toml` (CODEOWNERS sends those PRs to him).

### `faults/heldout.sha256` format (for P2)

`sha256sum` output, one line per held-out file, repo-relative paths, `#` comments allowed:

```
3f9a…c0de  faults/heldout/oom/variant-b.yaml
```

Paths without `faults/` are read as relative to `faults/heldout/`. Commit this file early: it's the pre-registration, and it's what the hash guard uses to catch copies.

### The reveal commit (Dec 6 or later only)

```bash
make reveal-heldout
```

`scripts/guards/reveal_heldout.py` refuses unless all of these hold: today is on or after 2026-12-06, nothing else is staged, every file listed in `faults/heldout.sha256` is on disk with exactly the registered hash, and no unregistered file is in `faults/heldout/`. It then writes the marker `faults/heldout/REVEALED`, force-adds `faults/heldout/` (it's git-ignored), and commits with `VERDICT_REVEAL_HELDOUT=1` so the pre-commit guard lets it through. CI lets it through because the commit's tree carries the marker and every held-out file's hash is in the manifest. It doesn't push: review the commit, then push and open the PR.

**Nobody else should bypass a guard.** Setting `VERDICT_REVEAL_HELDOUT=1` by hand, adding the marker by hand or using `git commit --no-verify` defeats pre-registration, which is the whole proof story. CI checks the full history anyway, so a bypassed commit still fails `fast-ci` and can't merge. The one bypass is the reveal above, run by Anish, on or after Dec 6.

## e2e

`.github/workflows/e2e.yml` runs nightly at 07:17 UTC and on demand (Actions → e2e → Run workflow, profile `auto` / `full` / `lite`). It never gets API keys: no agent or baseline calls, no frontier spend.

**RAM decision.** GitHub's runner docs (checked 2026-11-30, https://docs.github.com/en/actions/reference/runners/github-hosted-runners) list `ubuntu-latest` at **2 vCPU / 8 GB RAM for private repos** and **4 vCPU / 16 GB for public repos**. Our stack is budgeted at about 8 GB, the Docker Desktop limit on the laptop (see `docs/platform/ram.md` from P1). An 8 GB runner leaves roughly 6.5 GB after the OS and runner agent, which isn't enough for the full stack plus an injected OOM fault. So `scripts/ci/e2e.sh` reads `/proc/meminfo`:

- **15 GiB or more (public repo):** full run. `make cluster-up` → `make status` → inject one OOM **train** variant → wait for a new `runs/**/incident.json` (10 min max) → clear the fault → verify.
- **Less (private repo, today):** lite run. `VERDICT_PROFILE=lite make cluster-up && make status`, then stop. P1: please honour `VERDICT_PROFILE=lite` with a trimmed profile (for example no Jaeger and a smaller Prometheus retention); until then it builds the normal stack, which may not fit.

Measured on 2026-12-01: the private-repo runner reports 7 GiB in `/proc/meminfo` and picks `lite` (run https://github.com/MarvinRidgeMT/verdict-live/actions/runs/46572171355).

So until the repo goes public, nightly e2e is a smoke test of cluster bring-up, not the OOM loop. The job summary says exactly which stages ran and which were skipped. Today `make cluster-up` is still a P0 stub, so the job reports "e2e did not run" instead of pretending.

Interfaces e2e expects (override with env vars in the workflow if yours differ):

| Stage | Default command | Override |
|---|---|---|
| inject | `make inject FAMILY=oom VARIANT=train` (P2) | `E2E_INJECT_CMD` |
| incident | writes `runs/<id>/incident.json` (P4) | `E2E_INCIDENT_TIMEOUT` |
| clear | `make clear-faults` (P2) | `E2E_CLEAR_CMD` |
| verify | `make verify` (verify session) | `E2E_VERIFY_CMD` |

After the run, `scripts/ci/scrub_runs.py` deletes kubeconfigs, `.env` and binary files from `runs/` and redacts keys and tokens. gitleaks then scans the result, and `runs/` is uploaded as an artifact (7 days) only if that scan is clean. `e2e.sh` refuses to run outside CI (`CI=true`): on the laptop, only the P1 session builds the cluster.
