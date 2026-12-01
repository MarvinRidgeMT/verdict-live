# Handoff: P9 leakage and fairness audit, `anish/audit` (2026-11-30)

Resume on **2026-12-04** (audit), rerun **2026-12-05**. The brief is
`~/Downloads/P9-leakage-fairness-audit.md` (not in the repo): hostile-judge audit, **don't fix
anything**, write `docs/audit.md`, open a PR into `main`, never merge it.

## Status (as of 2026-11-30, evening)

- DONE: **Audit plan** `docs/audit-plan.md`: the brief's checklist (leakage, realism, baseline
  fairness, scoring, stats and pre-registration, safety), each item mapped to a runbook section
  and, where one exists, a script.
- DONE: **Runbook** `docs/audit-runbook.md`: the command for each check, where its evidence goes,
  and what counts as a finding. Updated against P0 (`CLAUDE.md`, contracts, `.gitignore`,
  `scripts/`). External commands checked against official docs on 2026-11-30 (list at the
  bottom of the runbook).
- DONE: **Four scripts** in `audit/`, unit-tested with fakes and temp git repos. None has been
  run against the real system, because the real system doesn't exist yet:
  - `leak_grep.py`: canary scan (strict tokens = ground truth, held-out ids, injector author;
    labels = `faults/causes.yaml`). Exit 1 on a strict hit. Refuses to write its report inside
    the repo.
  - `rbac_diff.py`: `verdict-patcher` vs `baseline-patcher` diff in every namespace, plus the
    `CLAUDE.md` policy for all three service accounts (forbidden and expected rights). Read-only.
  - `prereg_check.py`: pre-registration and held-out hash first committed, and (with `--github`)
    first **pushed**, before the first `tier=baseline` run-log line. Also flags later prereg
    edits that don't touch its `## Deviations` section.
  - `noop_probe.py`: no-op, scale-to-0, delete-alert-rule and raise-threshold "fixes" must all
    fail verify. **Dry run by default**; `--execute` changes the cluster.
- NOT STARTED: the audit itself (`docs/audit.md`). Nothing to audit yet.

## Decisions

- **Scripts live in `audit/`** (new top-level dir), not `scripts/`. Why: P0 owns `scripts/`, and
  the brief says not to write our own versions of P0 files.
- **Tests in `audit/tests/`**, with `audit` added to `testpaths` in `pyproject.toml`. Why: PR #2
  (merged 2026-11-30) moved unit tests next to their package. `audit/` isn't a wheel package, so
  `audit/tests/conftest.py` puts `audit/` on `sys.path`.
- **Evidence stays outside the repo** (`~/verdict-audit-evidence/<date>/`). Why: this repo is
  the GitOps source the agent reads, so committing evidence could itself leak ground truth.
- **`noop_probe.py` doesn't wrap the inject, verify or restore commands in the cluster lock;
  it wraps only its own raw `kubectl` changes.** Why: flock isn't re-entrant. If a make target
  already takes the lock, wrapping it again would wait 30 minutes and fail.
- **`rbac_diff.py` stops at "service account missing"** and skips the `can-i` checks. Why: with
  no service account every answer is "no", which is noise, not evidence.
- **The runner keeps stderr only when a command fails.** Why: kubectl writes warnings to stderr,
  and they must not be parsed as table rows or as the yes/no answer. Found in review, not by a
  test.

## Changes

Branch `anish/audit` (pushed: `adbdd16` plus this session's commits; see `git log origin/main..`).
- `adbdd16` docs: first runbook draft
- `889f8c6` wip: audit plan, runbook update, scripts and tests (committed before merging main)
- `74f7680` merge of `origin/main` (P0 + PR #2 test layout)
- final commit: tests moved to `audit/tests/`, `testpaths`, handoff

Files: `docs/audit-plan.md`, `docs/audit-runbook.md`, `docs/handoffs/anish-audit-2026-11-30.md`,
`audit/{audit_common,leak_grep,rbac_diff,prereg_check,noop_probe}.py`, `audit/tests/*`,
`pyproject.toml` (one word: `audit` in `testpaths`).

PR: draft, opened into `main` at the end of this session (link in the PR list; title
"P9 audit: plan, runbook and scripts (draft)").

## Verification

- `uv run pytest -q`: 77 passed, 2 skipped (live tests). `uv run pytest -q audit`: 36 passed.
- `make lint`: all checks passed; 41 files already formatted.
- Smoke runs on this machine: `--help` on all four scripts works. `leak_grep.py` over `docs/`
  found 0 tokens, as expected (no ground truth yet). `prereg_check.py` reports both files
  "never committed" (true today). The `noop_probe.py` dry run prints the plan and runs nothing.
- `rbac_diff.py` ran **for real (read-only)** against `kind-verdict`, which P1 has since
  created (namespaces `boutique`, `monitoring`, plus system ones). Result: all three service
  accounts missing (as of 2026-11-30; re-check with
  `kubectl get sa -A | grep -E 'verdict|baseline'`).
- UNVERIFIED:
  - Every P1–P8 path and command in the runbook marked `<...>`.
  - The real output format of `make inject` and `make verify`. `noop_probe.py` expects verify to
    print the `contracts/verify.schema.json` document as the last JSON line on stdout.
  - `gh api .../activity --paginate --slurp` against this private repo (only tested with a fake).
  - The L2, L3 and F4 analysis scripts are still pseudocode in the runbook.
  - The T1 synthetic test for stats is a skeleton.
- Not done before the draft PR: `superpowers:requesting-code-review` and `codex-review:code`.
  Per Anish (2026-11-30), reviews happen when we resume on Dec 4.

## Blockers

- **P1–P8 not on `main`.** Unblocked when the fault suite, verdict-read MCP, the eval runner
  with baseline and the gate land. Check with `git log --oneline origin/main`.
- **Held-out specs stay off shared branches until Dec 6** (`CLAUDE.md`), but the audit is on
  Dec 4–5. L4.3 and the held-out half of the leak scan need Anish to supply the specs out of
  band (into `faults/heldout/`, which is git-ignored). Otherwise mark them "not checkable".
- **Service accounts don't exist yet** (P1). Blocks a meaningful `rbac_diff.py` run.

## Next action (Dec 4)

```bash
cd <your anish/audit worktree> && git fetch --prune && git switch anish/audit && git merge origin/main && uv sync && make test
```

Then open `docs/audit-plan.md` and work top to bottom, starting with runbook Step 0 (map the
`<...>` paths into `~/verdict-audit-evidence/2026-12-04/env.sh`). Skills to use on resume:
`zizi-skills:adversarial-review` on `docs/audit.md` before calling it done,
`codex-review:plan` on the audit and `codex-review:code` on any change to `audit/`, and
`data:validate-data` on `results/summary.json`, the run log and the raw results before trusting
any number.

## Skills Review

- ✅ source-driven-development: checked the commands against official docs. Caught GitHub's
  `pushed_at` field (I had `timestamp`), the Jaeger `/api/*` vs `/api/v3/*` stability split, and
  Inspector v2's `--` separator and exit code 5.
- ✅ test-driven-development: wrote tests first and saw them fail on import. All four scripts
  passed on the first run. One test needed a fix after a design change (missing-SA lookups don't
  use `--as`).
- ⚠️ verification: the stderr-merge bug was caught by reading the code, not by a test. A test
  where `can-i` prints a warning to stderr would lock this in.
- ⚠️ requesting-code-review / codex-review: not run yet (deferred to Dec 4 per Anish).
- Environment: P0's test-layout change landed mid-session (PR #2). Re-fetching before the
  handoff caught it. Fetch before writing to shared files.
