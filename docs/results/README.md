# Results of the pre-registered held-out evaluation (2026-12-03)

Two final reports exist. Read the **corrected** one as the headline result; the **original** is kept because it was the first complete run and the corrected one builds on it.

| Report | Folder | What it is |
|---|---|---|
| **Corrected** (headline) | [`corrected-2026-12-03/`](corrected-2026-12-03/) | Verdict's rows from the afternoon rerun at `6685dd2` (harness fixed), plus the baseline's rows from the original night run at `46f17ae`. |
| Original | [`original-2026-12-03/`](original-2026-12-03/) | The night run at `46f17ae`, Verdict and baseline, with the harness bug described below. |

Each report has `headline/` (the pre-registered head-to-head) and `ablation/` (SIE off). Each folder holds `summary.md` (read this first), `summary.json`, `per_run.csv`, `per_family.csv`, `machines.json`, `missing.json` and `figures/`.

## Why there are two

At `46f17ae` the eval runner started Verdict with `KUBECONFIG` pointing at the patcher kubeconfig, which holds only the `verdict-patcher` context. Verdict's write path (`verify` apply and resync) needs the admin context of its cluster slot, so **no Verdict change ever reached the cluster**: every patch ended `apply_failed` and every resync `verify_setup`. Verdict's decisions, causes and gate results were unaffected; its fixes were never applied. The baseline does not call `verify` and was unaffected.

The fix is commit `bc894c6` (PR #81): the runner now wraps the verify commands with the admin `KUBECONFIG`, as `make e2e` already did. Writes still go `--as patcher`; RBAC is unchanged. No file under `agent/`, `evidence/`, `verify/` or any locked config changed. Verdict's held-out runs (headline and SIE-off ablation) were then run again at `6685dd2`.

## What is mixed in the corrected report

- **Baseline rows** are the original night-run rows from `46f17ae`, kept as they were (the bug did not touch them).
- **Verdict rows** are the new rows from `6685dd2`, tagged `deviation-2026-12-03-1100` and `code_sha` in the raw data. Extra attempts for runs that ended in `infra_error` follow the 03:30 rule.

So the two systems were not run in one session. The pre-registered plan, variants, budgets and scoring are identical for both.

## Deviation rows that apply

All are in `eval/verdict_eval/PREREGISTRATION.md`, section 8:

- 2026-12-03 03:30 ET: rebalancing and extra infra-error reruns (the rule used for extra attempts).
- 2026-12-03 11:00 ET: the harness fix; Verdict rerun, baseline rows kept.
- 2026-12-03 12:15 ET: first rerun attempt archived unscored; restarted on 4 slots.
- 2026-12-03 19:00 ET: how the rerun finished (seven slots, extra attempts, result set).
- 2026-12-03 21:00 ET: guard model and thresholds changed after the eval finished; every result here used the locked guard.
- 2026-12-03 23:30 ET: held-out reveal moved from Dec 6 to Dec 3. No held-out run remains, so it cannot affect any result.
- 2026-12-03 (injector code changed after hashing): held-out files still match their hashes.

## Where the tools read it

- `results/` (`summary.json`, `summary.md`, `per_run.csv`, `per_family.csv`, `figures/`) is rebuilt by `make results` offline from `results/raw/`; `make results-check` fails if the rebuild differs. `make readme-fill` reads `results/summary.json`.
- `results/raw/runs.jsonl` and `manifest.jsonl` hold the corrected headline rows (Verdict `6685dd2` plus baseline `46f17ae`) **and** the corrected SIE-off ablation rows. The README needs the paired Verdict vs SIE-off numbers in `results/summary.json`, and the report only computes them from one rows file. Adding the ablation rows changes nothing for Verdict or the baseline (checked: every `verdict` and `baseline` number is identical to the standalone headline report); it only adds `verdict_sie_off` entries and its failures to `failures`.
- So `results/summary.json` (144 scored runs) is the headline plus ablation; the standalone headline-only report (116 scored runs) is `docs/results/corrected-2026-12-03/headline/`.
- The standalone corrected ablation, exactly as reported, is `results/ablation/` (with its own `raw/`) and `docs/results/corrected-2026-12-03/ablation/`.
- `raw/` is not duplicated under `docs/results/`. The original report's raw rows are not published.
