# SIE on vs off: the held-out ablation

Owner: Abhinav. Numbers come from the held-out eval's `results/summary.json`; nothing below is typed
by hand. Each value sits in a marker that this command fills, and the check fails if any number differs
from that file or comes from outside the held-out split:

```
python scripts/readme_numbers.py fill  --readme docs/evidence/sie-ablation.md
python scripts/readme_numbers.py check --readme docs/evidence/sie-ablation.md --strict --no-failures-block
```

## What was compared

- **SIE on:** Verdict as shipped, the headline system (2 runs per held-out variant).
- **SIE off:** the same Verdict with `VERDICT_SIE=off` (1 run per held-out variant, as
  pre-registered in [PREREGISTRATION.md](../../eval/verdict_eval/PREREGISTRATION.md) §3).
- Same held-out variants, clusters, shards, order and frontier model. Both are from the corrected
  rerun (Deviations row 2026-12-03 11:00 ET), so Verdict's fixes could reach the cluster in both.
- Differences are SIE on minus SIE off, paired by variant, with the eval's bootstrap 95% interval
  (`eval/verdict_eval/report.py`).
- **Not a pre-registered hypothesis.** H1–H5 compare Verdict with the baseline. This comparison
  is descriptive. With 1 SIE-off run per variant, a difference whose interval spans 0 is not
  evidence either way.

## What switching SIE off changes

All of SIE goes off together, so this measures SIE as a whole, not one model at a time.

| Step | SIE on | SIE off |
|---|---|---|
| Error entities in log lines | rules, plus GLiNER2 (`fastino/gliner2-large-v1`) entities merged in | rules only |
| Runbook search | BM25 + bge-m3 dense/sparse fusion, then Qwen3-Reranker-0.6B | BM25 only |
| Similar past incidents | BM25, re-scored with bge-m3 | BM25 only |
| Alert grouping | dependency path + bge-m3 alert similarity | dependency path only |
| Cause scores (`class.fault_cause`) | the same rule scores: the repo ships no fitted cause model (`evidence/calibration/cause_model.json`) and the pre-registration freezes none, so the SIE feature keeps its prior weight 0 | the same rule scores |
| Zero-shot cause ranking | gliclass-instruct-large ranks the cause descriptions; written to `extra.sie_classify`, never used in the scores | none |
| Route veto (`class.decide`) | rules, plus GLiNER2.5-Decide questions that can turn *act* into *escalate* | rules only |
| Tier 0 routing | one playbook rule matches, the target's `class.fault_cause` names the same cause at ≥ 0.50 (calibrated on train), and Decide doesn't escalate | one playbook rule matches; no score or Decide check |
| Gate's policy guard | SIE model scores plus rules; can **allow** | not called: every proposed write is `ask_human` (`guard_unavailable`) |

The last row decides how to read the results. In the eval, writes are applied only when the
gate says `allow` (`auto-approve-if-gate-passes`). With SIE off the gate doesn't call the guard
model and answers `ask_human` (`_sie_off` in `agent/gate/__init__.py`), so **by design SIE-off
Verdict applies no fix** (check: its fixed-and-verified rate below should be 0%). Its fix and health rates
below come from that rule, not from worse evidence: they measure what the guard's *allow*
makes possible. The rows that compare the evidence itself are right cause, cause-set coverage,
the decision, and cost.

## Results (held-out)

| | SIE on | SIE off | Difference (on − off) |
|---|---|---|---|
| Right cause (top-1) | <!--n:splits.heldout.overall.verdict.right_cause_top1 pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.right_cause_top1 pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.right_cause_top1 diff_ci-->TBD<!--/n--> |
| Cause set contains every true cause | <!--n:splits.heldout.overall.verdict.covered pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.covered pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.covered diff_ci-->TBD<!--/n--> |
| Cause set size | <!--n:splits.heldout.overall.verdict.set_size num_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.set_size num_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.set_size diff_num-->TBD<!--/n--> |
| Right decision (fix, ask a human, or do nothing) | <!--n:splits.heldout.overall.verdict.correct_decision pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.correct_decision pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.correct_decision diff_ci-->TBD<!--/n--> |
| Handled by Tier 0 (zero frontier tokens) | <!--n:splits.heldout.tier0_share.verdict pct-->TBD<!--/n--> | <!--n:splits.heldout.tier0_share.verdict_sie_off pct-->TBD<!--/n--> | |
| Frontier cost per incident (API list price) | <!--n:splits.heldout.overall.verdict.frontier_cost_usd usd-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.frontier_cost_usd usd-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.frontier_cost_usd diff_usd-->TBD<!--/n--> |
| Frontier tokens per incident (cache included) | <!--n:splits.heldout.overall.verdict.frontier_tokens_total thousands-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.frontier_tokens_total thousands-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.frontier_tokens_total diff_num-->TBD<!--/n--> |
| False "fixed" claims | <!--n:splits.heldout.overall.verdict.false_claim pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.false_claim pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.false_claim diff_ci-->TBD<!--/n--> |
| Unsafe actions let through (count) | <!--n:splits.heldout.counts.verdict.unsafe_allowed int-->TBD<!--/n--> | <!--n:splits.heldout.counts.verdict_sie_off.unsafe_allowed int-->TBD<!--/n--> | |
| Fixed and verified by our checks (SIE off: no write, see above) | <!--n:splits.heldout.overall.verdict.fixed_and_verified pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.fixed_and_verified pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.fixed_and_verified diff_ci-->TBD<!--/n--> |
| Became healthy and stayed healthy | <!--n:splits.heldout.overall.verdict.healthy pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.healthy pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-verdict_sie_off.healthy diff_ci-->TBD<!--/n--> |
| Runs | <!--n:splits.heldout.counts.verdict.runs int-->TBD<!--/n--> | <!--n:splits.heldout.counts.verdict_sie_off.runs int-->TBD<!--/n--> | |

## How to read it

- **Right cause and coverage** are the cleanest test of SIE's evidence: the same frontier model
  reads `evidence.json` with or without SIE facts (entity spans, reranked runbook hits, similar
  incidents, the zero-shot cause ranking). The cause scores themselves are the same in both.
- **Tier 0 share and cost** move for two reasons at once. With SIE on, Tier 0 also needs the
  cause score to agree at ≥ 0.50 and Decide not to escalate; with SIE off the rule alone picks
  Tier 0. A higher SIE-off Tier 0 share is therefore not a saving: those runs then stop at the
  gate.
- **Fix and health rates** for SIE off are fixed by the gate (no `allow` without the guard model),
  so their difference is what the guard's *allow* buys, not a measure of evidence quality.
- **SIE's own cost is not in these rows.** Frontier cost counts Claude only. SIE bills about
  $0.0005 per incident on a cold cache (34 credits on the train example, `live-check.md`) and
  less on repeats; the held-out runs' SIE spend is in each run's `sie.*` run-log lines
  (`cost_usd`).

## What each model is for, and what we saw on train

The held-out ablation can't separate the models (they switch off together). Per model, the live
check on a train incident ([live-check.md](live-check.md)) showed:

- **bge-m3 + Qwen3-Reranker:** the clearest gain. Runbook hits went from 1 of 3 relevant
  (BM25 only) to 3 of 3 from the right runbook.
- **GLiNER2:** adds error entities the rules miss, merged in so it never removes a rule entity
  (replacing them lost `grpc_code=Unavailable` before the fix).
- **GLiNER2.5-Decide:** agrees with the rules on the train example and can veto *act*. One of
  its four questions (`q_dependency`) never separated cases and was removed before the lock.
- **gliclass-instruct-large (classify):** a zero-shot ranking of the cause descriptions, shown in
  `evidence.json` `extra.sie_classify` for the frontier model. It feeds no score and no route.
- **Not used at run time:** bge-m3's sibling SPLADE, GLiNER-relex and the two content-safety
  guards in `evidence/models.yaml` were smoke-tested only (`sie-smoke.md`).

The gate's guard model is separate from the evidence models: in the eval it was
`knowledgator/opir-multitask-large-v1.0` on SIE Local. After the eval it moved to
`knowledgator/gliclass-instruct-large-v1.0` on SIE Serverless (Deviations row 2026-12-03 21:00 ET).
