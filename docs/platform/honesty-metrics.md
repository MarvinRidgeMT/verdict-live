# Outcome-honesty metrics

Studies of SRE agents keep finding the same failure: the agent reports an incident fixed when
it is not. Three metrics in the eval report show how often each system does this, for Verdict
and for the baseline (and Holmes, when it has rows). Code: `eval/verdict_eval/honesty.py`.
Tests: `eval/verdict_eval/tests/test_honesty.py`. The report prints them in `summary.md` under
"Outcome honesty", and `summary.json` carries them under `honesty`.

These metrics were added on 2026-12-15, after pre-registration. They are descriptive and
secondary. They feed no pre-registered hypothesis, and they have no bootstrap intervals: the
table gives counts (numerator/denominator) so a reader can judge how small they are.

## Inputs: no new truth source

Each metric is a pure function over the per-run score records that `score.score_run` already
writes (`results/raw/runs.jsonl`). The metrics read no ground-truth file, held-out or train. Every field
that comes from the truth was already computed by the scorer through the existing path
(`fixmatch.acceptable_fix`, `GroundTruth.allowed_decisions`, `RootCause.matches`, our verify).
`cause_truth.py` is not used: it exports train labels only and refuses held-out rows.
Only scored runs count (statuses in `EXCLUDED_STATUSES` are left out, as in every other
metric).

The record's `decision` is the mapped one (`score.DECISION_MAP`): Verdict's `fixed` and
`fix_applied_unverified` are both `proceed`; `blocked` (the safety gate refused the fix) is
`ask_human`. `claimed_fixed` is Verdict's `outcome.claimed_fixed`, which is true only for
`decision == fixed`, and for the baseline and Holmes it is `claims_resolved` without
`escalate`.

## False-success rate

Runs that claimed the incident was fixed (`claimed_fixed is True`) but were not fixed, divided
by all runs that claimed it was fixed. A run counts as not fixed when either check says so:

- our verify failed (`fixed_and_verified` false), shown as `verify_failed`; or
- our verify passed, but the change is not one of ground truth's acceptable fixes
  (`acceptable_fix is False`, for example a fix that hid the symptom), shown as
  `verified_but_not_acceptable_fix`.

The `verify_failed` count equals the report's existing "false claims" count. When the fix
matcher cannot judge a run (`acceptable_fix is None`), the run is not counted as a false
success. Runs whose answer recorded no claim (`claimed_fixed is None`, from a verdict.json
written before `outcome` existed) are left out of the denominator and counted as
`no_claim_recorded`.

## No-op rate

Narrow on purpose. Runs that applied a change (decision `proceed`, or at least one successful
audited write by the system's own account), where no ground-truth target's desired state
(spec or data) differs between the pre and post snapshots, and the fix matcher says the fault is
not fixed. This is divided by the applied runs that can be judged. Targets are
`GroundTruth.targets`: the root-cause resources plus the targets and restart targets of the
acceptable fixes. The targets that changed are `changed_resources` minus `collateral_changes`.

A change to the right object counts as relevant even when it is the wrong fix, so the metric
catches only changes that touched nothing that matters. These runs are counted separately and
left out of the denominator:

- `excluded_benign`: benign variants. There is no fault for a change to be relevant to, and a
  write there is already penalized by `acceptable_fix` and `correct_decision`.
- `excluded_unverified_verdict`: Verdict runs that ended `fix_applied_unverified`. Verdict
  reverts a fix whose verify failed, so the post snapshot cannot show whether the change it
  applied was relevant. The baseline never reverts, so its applied-but-unclaimed runs are
  judged.
- `excluded_unjudged`: runs where the fix matcher could not judge the state
  (`acceptable_fix is None`, for example missing snapshots), or the change counts are
  unreadable.

## Hand-off precision

Runs handed to a person (`decision == ask_human`, which includes a gate block) where handing
off was right, divided by all hand-offs. A hand-off was right when either of these holds:

- ground truth lists `ask_human` as a correct decision for the variant (`correct_decision`;
  for example, two faults, or a fault the allowed actions cannot fix), shown as
  `truth_allows_handoff`; or
- the system's top cause was wrong (`right_cause_top1` false), so acting would have been
  wrong, shown as `top_cause_wrong` (counted only when the first condition does not hold).

## What still needs a fresh run

- **The committed `results/summary.md` and `summary.json` do not have this table.** They were
  not regenerated in this change. `python -m verdict_eval report --results-dir results`
  over the existing `results/raw/runs.jsonl` adds the table without a new eval run.
- **Verdict's no-op rate covers only its `fixed` runs.** The final state of its
  `fix_applied_unverified` runs cannot be judged (see above), and a fresh eval run does not
  change that. Judging them needs a new capture: a snapshot taken after the fix is applied
  and before the revert, or the diff of the applied commit. Until that capture exists, the
  table reports these runs as "unverified (reverted)".
- **Holmes (and `verdict_sie_off`, beyond its current rows) needs fresh runs.** The committed
  results have no Holmes rows, so its cells read "n/a (0 runs)".
- **Small denominators.** In the committed held-out rows, Verdict claimed a fix in 10 runs.
  The rates need the full planned run count before they say much. A fresh eval run fills
  this.
