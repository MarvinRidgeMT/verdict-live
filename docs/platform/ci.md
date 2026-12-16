# CI and repo guards (owner: Anish)

Three people and many Claude Code sessions push to one repo until Dec 7. CI stops us breaking each other's contracts. The guards make sure the two things that would embarrass us on judging day can't happen: **held-out faults or ground truth in Git before the reveal** (that breaks pre-registration) and **secrets in Git** (the repo goes public before submission).

## For teammates (once)

```bash
make hooks
```

- Branch as `<name>/<topic>` (for example `sid/agent-loop`), open a PR into `main`, merge when **fast-ci** is green.
- Run `make ci` before pushing if you want the CI answer locally.
- The hooks are the only thing that *stops* a held-out file or a key before it leaves your machine; CI only *detects* it after the push. The first commit after `make hooks` downloads gitleaks (needs network once).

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

Pinned tools (gitleaks 8.30.1, kubeconform 0.8.0, kustomize 5.8.3) are downloaded by `scripts/ci/tools.sh` into `.tools/bin` (git-ignored). Each download is checked against the sha256 committed in that script, and the install refuses on a mismatch. CI doesn't cache `.tools`, so every run re-verifies. Every action is pinned to a full commit SHA, and the CRD schemas kubeconform uses come from a pinned `datreeio/CRDs-catalog` commit. gitleaks runs with git colours forced off: with `color.diff=always` it silently scans nothing (reproduced here; gitleaks#2284).

## Contracts

`scripts/ci/contracts_check.py` validates every `*.json` / `*.jsonl` in `contracts/examples/` and in any `samples/` or `fixtures/` folder. The schema comes from the first token of the file name (split on `.`, `_`, `-`): `verdict.json`, `verdict_oom.json` and `verdict-2.json` all use `contracts/verdict.schema.json`. In `.jsonl` files every line is checked. Files with no matching schema (for example `evidence.json` until there's an evidence contract) are listed as skipped, not failed. To keep a deliberately invalid fixture for a negative test, start its name with `invalid` or `bad`, which matches no schema.

## Guards

Code: `scripts/guards/` (library `guardlib.py`, CLI `check.py`, `secrets.sh`, `reveal_heldout.py`), gitleaks config `.gitleaks.toml`.

| Guard | Fails when |
|---|---|
| `heldout` | outside the reveal: anything under a directory in `faults/` whose name says held-out (`heldout`, `held-out`, `held_out`, any case: `faults/heldout/…`, `faults/ground_truth/heldout/…`), a data file under `faults/` named that way (`faults/ground_truth/oom_heldout.json`; Python modules like `faults/heldout.py` are code and allowed), or fault run state (`faults/.runs/`) |
| `heldout-hash` | outside the reveal: any non-empty file anywhere whose sha256 is in `faults/heldout.sha256`, in its current *or any earlier* version (dropping a line doesn't un-hide a copy) |
| `secret-path` | `.env`, `.env.*` (except `.example` / `.sample` / `.template`), `.envrc`, `*.kubeconfig`, `kubeconfig`, `kubeconfig*.yaml`, or anything under a `.secrets/` dir at any depth |
| `gt-path` | code or config outside the allowlist uses a protected path: `faults/ground_truth`, `faults/heldout`, `faults/.runs`, `faults.ground_truth` (import), `Path("faults") / "ground_truth"`, `"faults" + "/ground_truth"`, `root / "ground_truth"`, `join(base, "heldout")`, `"../ground_truth/x"`, a glob over `faults/*`, or a **symlink** whose target reaches them. Plain words are fine: `{"split": "heldout"}` is eval vocabulary, not a path. Scanned: code, config, Dockerfiles, Makefiles outside `platform/` and `scripts/`, shebang scripts. Allowlisted: `faults/`, `eval/` and `verdict_eval/`, `audit/` (the leakage audit), `tests/` dirs and `test_*.py`, `docs/`, Markdown, root `Makefile` and `pyproject.toml`, `platform/*.mk`, `scripts/ci/`, `scripts/guards/`, `.github/` |
| `large-file` | any file over 5 MiB (5,242,880 bytes); media under `verdict_demo/console/site/media/` and `docs/design/shots/` (mp4, webm, webp, jpg, png) over 8 MiB. History data and run folders belong in archives, not Git |
| gitleaks | default rules plus `sk-ant-…` keys, SIE / Superlinked keys and tokens, kubeconfig `token:` and `client-key-data:`, and the `.env` / `*.kubeconfig` / `.secrets/` paths. Inline `gitleaks:allow` comments are ignored on purpose |

CI checks the **full history** reachable from the commit (paths read NUL-safe, symlinks by target, the reveal date against the commit date), not only the tree. The repo goes public, so a held-out file committed and then deleted would still be readable.

**Anything pushed counts as leaked.** Rewriting a branch doesn't remove commits from GitHub: an open PR keeps them under `refs/pull/N/head` forever, and those go public with the repo. So if CI flags a held-out file or a key on a pushed commit: for a key, revoke and rotate it now; for held-out content, tell Anish, who re-draws that part of the held-out set. Then rewrite the branch so it can merge. Only an unpushed commit can simply be amended.

Before the repo goes public, Anish runs `make prepublic-scan`: it fetches every branch and PR ref and runs the guards and gitleaks over all of them (`check.py history --all`, `secrets.sh history --all`). Its first run, on 2026-12-01, found 9 false positives on teammates' branches; they're fixed and pinned as regression tests in `tests/test_guards.py`, and it now passes on all 103 commits.

False positive? Don't work around it. Ask Anish to change the allowlist in `scripts/guards/guardlib.py` or `.gitleaks.toml` (CODEOWNERS sends those PRs to him).

### `faults/heldout.sha256` format (for P2)

`sha256sum` output, one line per held-out file, repo-relative paths, `#` comments allowed:

```
3f9a…c0de  faults/heldout/oom/variant-b.yaml
```

Paths without `faults/` are read as relative to `faults/heldout/`. Commit this file early: it's the pre-registration, and it's what the hash guard uses to catch copies.

**Rule for P2:** keep held-out variants *and* held-out ground truth under `faults/heldout/` (git-ignored), or at least under a directory named `heldout` (`faults/ground_truth/heldout/`, which is *not* git-ignored, so the guard is what stops it), and list **every** such file in `faults/heldout.sha256`. The reveal refuses if any held-out-named file under `faults/` is missing from the manifest.

### The reveal commit (Dec 3 or later only)

```bash
make reveal-heldout
```

`scripts/guards/reveal_heldout.py` refuses unless all of these hold: today is on or after 2026-12-03, nothing else is staged, every file listed in `faults/heldout.sha256` is on disk with exactly the registered hash, and no unregistered held-out-named file is anywhere under `faults/`. It then writes the marker `faults/heldout/REVEALED`, force-adds `faults/heldout/` and every registered path, and commits with `VERDICT_REVEAL_HELDOUT=1` so the pre-commit guard lets it through. CI lets it through because the commit's tree carries the marker, its commit date is on or after Dec 3, and every held-out file sits at exactly its registered path with its registered hash. After the reveal the marker is tracked, so later commits (CI and pre-commit) treat held-out content as public. It doesn't push: review the commit, then push and open the PR.

**Nobody else should bypass a guard.** Setting `VERDICT_REVEAL_HELDOUT=1` by hand, adding the marker by hand or using `git commit --no-verify` defeats pre-registration, which is the whole proof story. CI checks the full history anyway, so a bypassed commit still fails `fast-ci` and can't merge. The one bypass is the reveal above, run by Anish, on or after Dec 3. (`VERDICT_GUARD_TODAY` exists only for tests and is ignored inside GitHub Actions.)

The weak spot is the guards themselves: a PR runs *its own* copy of `scripts/guards/`, `.gitleaks.toml` and the workflow, so a PR that loosens them could turn its own check green. The push ruleset "lock CI guards" therefore rejects any push, on any branch, that touches those files; changing one means Anish disables the ruleset, pushes, and re-enables it (`docs/platform/repo-settings.md`, section 2). `faults/heldout.sha256` joins the lock once P2 has committed it; until then, review any diff to it by eye.

## e2e

`.github/workflows/e2e.yml` runs nightly at 07:17 UTC and on demand (Actions → e2e → Run workflow, profile `auto` / `full` / `lite`). It never gets API keys: no agent or baseline calls, no frontier spend.

**RAM decision.** GitHub's runner docs (checked 2026-11-30, https://docs.github.com/en/actions/reference/runners/github-hosted-runners) list `ubuntu-latest` at **2 vCPU / 8 GB RAM for private repos** and **4 vCPU / 16 GB for public repos**. Our stack is budgeted at about 8 GB, the Docker Desktop limit on the laptop (see `docs/platform/ram.md` from P1). An 8 GB runner leaves roughly 6.5 GB after the OS and runner agent, which isn't enough for the full stack plus an injected OOM fault. So `scripts/ci/e2e.sh` reads `/proc/meminfo`:

- **15 GiB or more (public repo):** full run. `make cluster-up` → `make status` → inject one OOM **train** variant → wait for a new `runs/**/incident.json` (10 min max) → clear the fault → verify.
- **Less than 15 GiB:** lite run. `VERDICT_PROFILE=lite make cluster-up && make status`, then stop. The runner exposes only two allocatable CPUs; the lite sync transform caps existing workload CPU requests at 20m so every pod can schedule. Runtime limits and committed manifests are unchanged, and normal demo/evaluation runs do not use the transform.

Measured on 2026-12-01: the private-repo runner reports 7 GiB in `/proc/meminfo` and picks `lite` (run https://github.com/MarvinRidgeMT/verdict-live/actions/runs/46572171355).

On a small runner, nightly e2e is a smoke test of cluster bring-up, not the OOM loop. The job summary says exactly which stages ran and which were skipped. On a public 16 GiB runner, `auto` selects the full OOM path.

Interfaces e2e expects (override with env vars in the workflow if yours differ):

| Stage | Default command | Override |
|---|---|---|
| inject | `make inject FAMILY=oom VARIANT=train` (P2) | `E2E_INJECT_CMD` |
| incident | writes `runs/<id>/incident.json` (P4) | `E2E_INCIDENT_TIMEOUT` |
| clear | `make clear-faults` (P2) | `E2E_CLEAR_CMD` |
| verify | `make verify` (verify session) | `E2E_VERIFY_CMD` |

After the run, `scripts/ci/scrub_runs.py` deletes kubeconfigs, `.env`, symlinks and binary files from `runs/` and redacts keys and tokens. Then gitleaks (with our config) and the held-out / ground-truth guards scan the result, and `runs/` is uploaded as an artifact (7 days) only if both are clean. Artifacts of a public repo are downloadable by anyone signed in to GitHub. `e2e.sh` refuses to run outside CI (`CI=true`): on the laptop, only the P1 session builds the cluster.
