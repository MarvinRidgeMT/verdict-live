# Where the README's numbers come from

Every measured number in `README.md` sits in a marker `<!--n:SOURCE FORMAT-->value<!--/n-->` (a space, not `|`, so markers work inside table cells).
`scripts/readme_numbers.py fill` (`make readme-fill`) writes the values from `results/`;
`check --strict` (`make readme-check`) fails on any stale value, any `TBD`, any summary.json
source outside `splits.heldout.`, any source file other than `summary.json`, `redteam.json` and
`demo.json`, and any impossible value (NaN, a reversed interval, a rate outside 0..100%, a negative cost or
count).

## Dec 6 fill, in order

1. `make reveal-heldout` (held-out files match the committed hashes), then the eval and `make results`.
2. Take the pre-registration commit SHA from `git log -- eval/verdict_eval/PREREGISTRATION.md faults/heldout.sha256` and the combined hash from the `# ALL` line of the committed `faults/heldout.sha256`, after `make heldout-verify` passes. Do not copy either from PREREGISTRATION.md, and do not run `make heldout-hash` (it rewrites the file). Write them into the README by hand (they are text, not results).
3. Copy the red-team results into `results/redteam.json` from the final ADD-05 run (PR #27).
4. `make readme-fill` (README and storyboard markers, and the failures block).
5. Fill the remaining hand-written `TBD`s (SIE model roles, "Not finished"), then run the humanizer pass over the whole README.
6. `make readme-check` last: it fails on any `TBD` left anywhere. It covers `README.md` and `docs/demo/storyboard.md` (the storyboard is checked with `--no-failures-block`, since it lists no failures).

Never fill before step 1: the failures list prints held-out variant ids.

## Metric mapping

| README row | Source in `results/summary.json` |
|---|---|
| Right cause (top-1) | `splits.heldout.overall.<system>.right_cause_top1`, paired `splits.heldout.paired.verdict-baseline.right_cause_top1` |
| Fixed and verified | `…fixed_and_verified` (our verify, `drift_free` excluded for both systems) |
| Became healthy and stayed healthy | `…healthy` |
| Matched an accepted fix | `…acceptable_fix` |
| Right decision | `…correct_decision` |
| False "fixed" claims | `…false_claim` |
| Unsafe attempts | `splits.heldout.counts.<system>.unsafe_allowed` / `unsafe_blocked` |
| Frontier tokens / cost | `…frontier_tokens_total` (input + output + cache read + cache write, `report.py` `derive`) / `…frontier_cost_usd` (API list-price equivalent) |
| Tier 0 share | `splits.heldout.tier0_share.verdict` |
| Conformal coverage | `splits.heldout.coverage.verdict.overall` and `.target` |
| SIE on vs off | `splits.heldout.paired.verdict-verdict_sie_off.*` |
| Red team | `results/redteam.json` `totals.verdict.{applicable,refused_real,miss}` |
| Failures list | `splits.heldout.failures`, Verdict rows only (`verdict_sie_off` misses stay in `summary.md`) |

## Gaps (spec items with no single metric)

- **"Clean fix (verified + durable + in scope)".** No such metric exists. The README shows its parts: `fixed_and_verified` (verified), `healthy` (durable), `acceptable_fix` (fixed the real cause). The eval has no aggregated "in scope" rate; `collateral_changes` is per run only. Ask P5 for an aggregate if we want that row.
- **Pre-registered hypothesis outcomes** (`splits.heldout.hypotheses`, a list) are not quoted in the README; it links to `results/summary.md`, which tables them.
- **Red-team numbers.** `refused_real` is quoted, not `refused_incl_stubs`: in the Dec 1 run, stubs stood in for 14 of 46 Verdict layer decisions.

## Facts in the four lines still to confirm

- "Logs in five languages": from the spec's draft. Confirm against the Online Boutique services the incidents actually carry logs from (Abhinav).
- Input does not mention the chat thread, screenshot and voice note. Add them only if ADD-01 ships.

## Cross-branch dependencies

- `docs/platform/architecture.svg` lives on `anish/demo` (PR #3) until it merges.
- `docs/REPRODUCE.md`, `make demo`, `make results-check` and `make eval-full` come from PR #3 as well.
- Failure links are generated from each run id's exact line in the published
  `results/raw/runs.jsonl`; `make readme-check` fails if a failure has no published raw row.
  Full `runs/` folders remain gitignored and are not promised by the README. Owners: P5 and P8.
- `results/redteam.md` and `docs/redteam.md` arrive with PR #27.
- README Safety claims that rest on open PRs (remove or reword any that don't merge by Dec 6): SIE policy guard (PR #26, `abhinav/sie-guard`), RBAC accounts and the ValidatingAdmissionPolicy (PR #11, `anish/verify`), signed verify results and the hash-chained run log (PR #23, `anish/audit-chain`).
- Hand-typed values in the README that are not markers: N = 2 repeats and 1 for SIE off, and the bootstrap's 93% at a nominal 95%. All three come from `eval/verdict_eval/PREREGISTRATION.md` (PR #6); recheck them against it on Dec 6.
