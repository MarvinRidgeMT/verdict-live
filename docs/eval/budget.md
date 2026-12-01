# Eval time and cost budget (Part F)

Generated with `uv run python -m verdict_eval budget --split heldout --n 5 --systems verdict,baseline` on 2026-11-30 (`--dry-run` prints the same table after a fixture run). These are **model numbers, not measurements.**
- Held-out size: P2's minimum, 2 variants × 10 families = 20 variants.
- Time-to-alert: a guess per family (`timing.time_to_alert_s`) until P2 records it in `faults/README.md`.
- Per-run seconds: reset 75 + snapshot 10 + inject 15 + onset 25 + time-to-alert ~147 + settle 30 + system (Verdict 240 / baseline 330) + verify window 120 + overhead 20 + clear 90. That gives **13.4 min for Verdict and 14.9 min for the baseline**. One cluster runs one incident at a time.

## As specified, and the spec's reductions (cumulative)

| option | runs | headline h (worst case) | ablation h | total h |
|---|---|---|---|---|
| A: as specified (N=5 headline + N=5 ablation) | 300 | 45.2 (86.1) | 21.4 | 66.6 |
| B: verify window 120 s → 60 s | 300 | 41.9 (79.4) | 19.7 | 61.6 |
| C: B + settle 15 s, grace 60 s, faster reset/clear | 300 | 37.7 (71.9) | 17.6 | 55.3 |
| D: C + 2 held-out variants for non-demo families | 300 | 37.7 (71.9) | 17.6 | 55.3 (already at P2's minimum of 2) |
| E: D + ablation N=3 | 260 | 37.7 (71.9) | 10.6 | 48.3 |

The head-to-head alone is about **4× the ~10 h target**, even with every listed reduction.

## Choosing N

The intervals are clustered by variant, so the effective sample size is the number of variants (about 20), not the number of runs. Repeats only average out run-to-run noise within a variant. Lowering N costs much less precision than dropping variants.

With option C timings:

| headline N | headline h | ablation N | ablation h | total, 1 laptop | 2 laptops | 3 laptops |
|---|---|---|---|---|---|---|
| 5 | 37.7 | 3 | 10.6 | 48.3 | 24.1 | 16.1 |
| 3 | 22.6 | 2 | 7.0 | 29.7 | 14.8 | 9.9 |
| 2 | 15.1 | 2 | 7.0 | 22.1 | 11.1 | 7.4 |
| 2 | 15.1 | 1 | 3.5 | 18.6 | 9.3 | 6.2 |

If P1 shortens the Prometheus alert `for:` durations for eval by about 60 s, every row drops by roughly 9%.

## Cost

`config.yaml` prices are null until Anish fills them, so the tool reports cost as unknown. As a what-if, using the Opus 5.5 list prices in the bundled Claude SDK reference (cached 2026-11-03: input $4, output $20, cache read $0.20 per Mtok; cache write assumed at 1.25 × input = $5; **confirm on the pricing page**) and the `expected_tokens` guesses in config:
- Verdict costs about **$0.36 per run**, Verdict with SIE off about $0.41, and the baseline about **$0.57**.
- N=5 headline + N=3 ablation comes to about $93 + $24; N=3 headline + N=2 ablation to about $56 + $16.

Time is the binding constraint, not money.

## Update 2026-12-01: P2 has 22 held-out variants

P2's offline wave produced 22 held-out variants, not 20. The family split below is assumed: 3 each for oom and netpol_cascade, 2 for the rest. With option C timings and the same what-if prices:

| headline N | headline h | ablation N | ablation h | total, 1 laptop | 2 laptops | frontier $ |
|---|---|---|---|---|---|---|
| 5 | 41.6 | 3 | 11.7 | 53.3 | 26.6 | ~$129 |
| 3 | 25.0 | 2 | 7.8 | 32.7 | 16.4 | ~$79 |
| 3 | 25.0 | 1 | 3.9 | 28.9 | 14.4 | ~$70 |
| 2 | 16.6 | 1 | 3.9 | 20.5 | 10.3 | ~$50 |

`budget` reads the real catalog automatically once `faults/` is on main, so this table goes stale when that lands.

## Decision (2026-12-01)

Anish chose the proposal below: **headline N=3, ablation N=2, option C windows** (verify 60 s / 300 s, settle 15 s, incident grace 60 s). These are now the values in `config.yaml` and `PREREGISTRATION.md`. With 22 held-out variants that is about 25 h for the head-to-head plus about 7.8 h for the ablation: about 32.7 h on one laptop, or about 16.4 h on two. If time runs short, cutting the ablation to N=1 saves about 3.9 h. Any change after the pre-registration commit goes in its Deviations section.

## Proposal (for pre-registration)

1. Option C timings: verify window 60 s / timeout 300 s, settle 15 s, incident grace 60 s.
2. **Headline N=3** on all 22 held-out variants (about 25 h on one laptop, about 12.5 h on two).
3. **Ablation N=1–2** on held-out Verdict only (3.9–7.8 h).
4. If a second machine with a kind cluster is available, split the plan by variant across machines. This needs held-out files on each machine and per-machine results merged before `report`. It's the only way to keep N=5 for the headline.
5. Ask P1 to shorten alert `for:` durations for eval.

Re-run `budget` after P2 records real time-to-alert values and after the first few live runs, since measured system times replace the guesses.
