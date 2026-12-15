# Tighter Tier 1 cause sets from more train runs

Status: **plan, not run** (2026-12-15, branch `anish/conformal-more-history`). This page uses
committed files only. No SIE call, no cluster, no held-out data. Abhinav decides whether to run it
(section 6).

## 1. What is frozen today

| | value | source |
|---|---|---|
| calibration | `evidence/calibration/conformal.json`, sha256 `0cebf97e…406ac0` | PREREGISTRATION.md "Frozen calibrations" (1) |
| score source | `tier1` (Tier 1 `tier1_probs.json`, softmax over set scores, T = 0.25) | `agent/tier1/cause_search.py inclusion_probs` |
| method, alpha | LAC, alpha 0.25 (target 0.75), truth matched at cause + service | prereg "Decisions on train data" 2 |
| n | **38 train runs**, 38 variants (1 run each) | `conformal.json` `n`, `notes.variants` |
| q_hat | 0.678 (a key goes into the set if p >= 0.322) | `conformal.json` |
| in-sample result | coverage 0.789, unknown 2.6% (1 run), mean set size 1.35, 26 singletons | prereg H4 |

**Samples per family.** The train suite has 39 variants: 4 in each of 9 families and 3 in
`two_faults`. The batch has one run per variant except one, so 38 runs. Most likely the lost run
is the `stuck_rollout` variant that alerts too late; the per-run list isn't committed, so this
is an inference. That leaves **3 or 4 calibration runs per family**.

**Set sizes** (worked out from the totals above, since no per-run file is committed): of 37
answered runs, 26 sets of 1, about 9 of 2, about 2 of 3, and 1 "unknown". Only a singleton can
auto-fix (`cause_search.decide`), so **26/38 = 68%** of train runs qualify.

**How q_hat is computed** (`evidence/conformal.py`): the nonconformity score is
`max over true keys of (1 - p(key))`. Then `q_hat` = the `ceil((n+1)(1-alpha))`-th smallest
score. For n = 38 that is the **30th of 38**, the 0.789 empirical quantile. Then
`set = {k : 1 - p_k <= q_hat}`. An empty set, or one larger than 3, means "unknown" (ask a human).

## 2. What more train runs can and cannot do

More runs from the same 39 variants do **not** make Tier 1's scores any sharper. They do two things:

1. **Less finite-sample slack.** The rank sits at the 0.789 quantile now, 3.9 points above 0.75.
   With more runs it moves toward 0.75. A lower quantile means a lower `q_hat`, a higher
   probability cutoff and slightly smaller sets. The coverage given up is slack above the target.
2. **Less variance in q_hat.** Given the calibration, the coverage of a new exchangeable incident
   is Beta(k, n+1−k). The quantile level that q_hat lands on has the same distribution. On train,
   the curve is steep just above the current rank: alpha 0.2 (rank 32 of 38, level 0.84) put 47%
   of sets over the size cap. So the real risk at n = 38 is a refit landing past that point, not
   the mean set size.

`make calibrate-more-history-estimate` (exact binomial math, no scores needed):

| runs | rank | in-sample level (slack) | expected coverage | sd | 90% range | P(level ≥ 0.84 "cliff") |
|---|---|---|---|---|---|---|
| 38 (now) | 30 | 0.789 (+3.9 pp) | 0.769 | 0.067 | 0.652–0.871 | **14%** |
| 76 (2×) | 58 | 0.763 (+1.3 pp) | 0.753 | 0.049 | 0.669–0.830 | **2.9%** |
| 152 (4×) | 115 | 0.757 (+0.7 pp) | 0.752 | 0.035 | 0.693–0.807 | **0.3%** |

**The catch: repeats are not new variants.** The guarantee that matters is for *unseen*
(held-out) variants. Tier 1 is close to deterministic on a given variant, so repeats are
correlated. With m runs per variant and intra-variant correlation rho, the effective n is
n / (1 + (m−1)·rho):

| runs | rho 0 | rho 0.5 | rho 0.9 |
|---|---|---|---|
| 76 (m = 2) | 76 → sd 0.049, cliff 2.9% | 51 → sd 0.060, cliff 5.5% | 40 → sd 0.066, cliff 9.5% |
| 152 (m = 4) | 152 → sd 0.035, cliff 0.3% | 61 → sd 0.054, cliff 5.5% | 41 → sd 0.065, cliff 10.9% |

At rho 0.9, 4× the runs barely beats today (cliff risk 14% → 11%). The variant count (39) caps
what repeats can buy. New train *variants* are worth more per run than repeats.

**Set-size estimate (rough; no per-run scores are committed).** In the current sample the
expected q_hat moves down by about one order statistic, from the 30th toward the 29th. The only
sets that change are those with a member whose `1 - p` lies between those two scores. That is at
most 1 or 2 of the 11 multi-member sets. Expected: **mean set size 1.35 → about 1.30–1.33,
singletons 68% → 68–71% (0 or 1 more run in 38), in-sample coverage 0.789 → about 0.76.** Part
of the new singletons are runs that were covered only by their second member, which then
auto-fix the wrong cause. The bigger and surer gain is stability: today 1 refit in 7 lands past
the cliff, against 1 in 35 (2×) or 1 in 300 (4×) if repeats were independent.

**Get the real numbers for free first.** On the Mac, the frozen batch's `tier1_probs.json`
files are still in the batch folder named in `conformal.json` `notes.runs`. The variant
bootstrap in step 0 below resamples them at n = 38, 76 and 152 and gives q_hat, coverage, mean
set size and singleton rate with 5–95% ranges, with no SIE and no cluster. It works on symlinks
under `.cache/`, so it never writes to the batch folder. Do this before spending anything.

## 3. Cost

`make calibrate-more-history N=<runs>` (dry run) prices SIE from `evidence/prices.yaml` with the
token profile of a live Tier 1 incident (`docs/examples/live-netpol-ask-human/runlog.jsonl`: 6
calls, $0.00054 billed) plus 3 guard calls. That is about $0.0012 per run at list price, × 5
safety margin. If `EXISTING_RUNS` is given, it uses the run logs' measured mean when that is
higher.

| N new runs | total n | SIE calls | **SIE est. (×5)** | Claude est. ($0.10/run) | cluster hours, 1 slot (976 s/run) |
|---|---|---|---|---|---|
| 38 | 76 (2×) | 342 | **$0.22** | $3.80 | 10.3 |
| 114 | 152 (4×) | 1,026 | **$0.66** | $11.40 | 30.9 |
| 380 | 418 (11×) | 3,420 | $2.21 | $38.00 | 103 |

**The $500 of SIE credits doesn't limit this.** Even 11× uses under 0.5% of it. What limits it
is cluster time (about 16 min per gate round trip: receiver window and alert tail) and Claude
spend. Use slots (`CMH_SLOTS`, `docs/platform/multi-cluster.md`) to cut the hours. The target
refuses (exit 4) when ledger spent + estimate > `SIE_MAX_USD` (default $15). It also stops
mid-batch before the cap, because at the cap `evidence/sie.py` falls back to rules, which would
quietly change the score source halfway through.

## 4. The exact Mac command

```bash
cd ~/verdict-live && git fetch && git switch anish/conformal-more-history && uv sync
B=<frozen batch dir: conformal.json notes.runs, minus /runs>   # results/tier1-real-merged

# 0. free: bootstrap set size / coverage at 1x, 2x, 4x on the frozen batch's real scores
make calibrate-more-history-estimate EXISTING_RUNS=$B/runs EXISTING_LABELS=$B/tier1-gate-labels.json

# 1. dry run: schedule (train suite only), SIE calls and cost, refusal past SIE_MAX_USD
SIE_MAX_USD=25 make calibrate-more-history N=114 EXISTING_RUNS=$B/runs

# 2. live: same agent commit and config as the frozen batch, receiver up, claude signed in
make incident-receiver-bg
SIE_MAX_USD=25 make calibrate-more-history N=114 DRY_RUN=0 \
    EXISTING_RUNS=$B/runs EXISTING_LABELS=$B/tier1-gate-labels.json
# interrupted? re-run the same line: `plan` refuses an existing plan, so run the last two steps:
#   uv run python -m verdict_eval.conformal_more run --out .cache/conformal-more-history/n114
#   uv run python -m verdict_eval.conformal_more fit --out ... --existing-runs ... --existing-labels ...
```

What the live run does: variants come only from the train suite directory. Each is loaded under
the held-out read guard and must say `split: train`. Ids are sent to `tier1_gate` on stdin, one
run at a time, with `deny-all` (nothing is applied). The gate takes the cluster lock for each
round trip, with a 660 s cooldown between runs, and the SIE ledger is checked before each run.
Then the frozen batch and the new runs are pooled (every label row must be `train`), truth is
exported at cause + service, and two calibrations are written to
`.cache/conformal-more-history/n114/`: `conformal.json` (pooled, plain rank) and
`conformal-variant-weighted.json` (each variant one vote). Each comes with its `.sha256`, next
to `fit-report.json`. Nothing under `evidence/calibration/` or `guard/` is written. A second fit
into the same folder refuses.

## 5. Pre-registration lines (PREREGISTRATION-v2)

This is a new calibration, so it needs a new pre-registration before any held-out run uses it.
`PREREGISTRATION.md` and its lock stay as they are. Fill in the values from `fit-report.json`:

Frozen calibrations (1), replacing the v1 row:

> (1) Tier 1 conformal set, `evidence/calibration/conformal.json` (`score_source: tier1`), LAC,
> α = 0.25, cause + service match, fit on **<n> train runs over <V> train variants** (the v1 batch
> of 38 runs plus <N> runs from `make calibrate-more-history`, commit `<code_sha from plan.json>`),
> **<pooled | variant-weighted>** quantile, `q_hat` <q>, sha256 `<sha256>`, train coverage <c>,
> mean set size <s>, unknown <u>. v1: n 38, `q_hat` 0.678, sha256 `0cebf97e…406ac0`.

Deviations row:

> | <date> | **Tier 1 conformal recalibrated on more train runs.** <N> new train runs (variants from
> the train suite only, `deny-all`, same agent commit/config as the v1 batch: `<sha>`) pooled with
> the v1 batch's 38; q_hat 0.678 → <q>; sha256 `0cebf97e…` → `<sha256>`; <pooled | variant-weighted>
> quantile; SIE spend $<x> (ledger). Held-out data never entered the fit. | A finite-sample rank on 38
> runs sat 3.9 pp above target, and its level varied ±0.07 between refits. | Yes: v1 held-out results
> were known. Any v2 claim uses a fresh held-out split or says this. |

Only after that: copy the chosen file over `evidence/calibration/conformal.json` with its
`.sha256`, in a reviewed PR that cites this row.

## 6. Decisions for Abhinav

1. **Run it at all?** Look at the step 0 bootstrap first. If the 4× set size and singleton rate
   come out within noise of today's, the only gain is stability.
2. **Repeats or new variants?** Repeats of the 39 variants are cheap but correlated. New train
   variants (faults/, Anish) add real diversity. Recommendation: N = 114 repeats now, and new
   variants if the bootstrap shows rho near 1.
3. **Pooled or variant-weighted quantile?** The weighted one targets coverage of a *new variant*
   (it fits a held-out split better) and is more conservative. With balanced repeats the two
   barely differ.
4. **Same score source?** The pool is exchangeable only if the new runs use the v1 batch's agent
   commit/config (weights w1–w6, temperature, model, evidence with SIE on). Otherwise refit on new
   runs only (`fit` without `--existing-*`).
5. **Held-out claim.** Held-out results were seen in v1, so a recalibrated set is a v2 claim and
   needs a fresh held-out split, or a statement that the split was reused.
