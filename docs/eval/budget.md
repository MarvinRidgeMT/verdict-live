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

All costs here, and in every report table and figure, are the **API list-price equivalent**: tokens priced with `config.yaml` prices. Since 2026-12-01 both systems run on the Max plan through `claude -p` (see "Model route" below), so no run is billed per token. These dollars show what the tokens would cost on an API key and how much of the plan's limits the eval uses. `MAX_USD` caps the same quantity.

`config.yaml` prices are null until Anish fills them, so the tool reports cost as unknown. As a what-if, using the Opus 5.5 list prices in the bundled Claude SDK reference (cached 2026-11-03: input $4, output $20, cache read $0.20 per Mtok; cache write assumed at 1.25 × input = $5; **confirm on the pricing page**) and the `expected_tokens` guesses in config:
- Verdict costs about **$0.36 per run**, Verdict with SIE off about $0.41, and the baseline about **$0.57**.
- N=5 headline + N=3 ablation comes to about $93 + $24; N=3 headline + N=2 ablation to about $56 + $16.

Time is the binding constraint, not money. On the Max plan, the plan's usage limits matter more than money.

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

## Two machines, Sonnet 5.5, API route (2026-12-02)

Decided by Anish on Dec 1 (M1):
- Both systems run `claude-sonnet-5-5` on the `api` route.
- There are 30 held-out variants, 3 per family.
- Time-to-alert comes from `faults/README.md`, measured at n=1.
- The eval runs on two machines, split by variant by `plan-shards`.

| plan | runs | 1 machine | per machine on 2 (from `plan-shards`) | API cost (list = billed) |
|---|---|---|---|---|
| **N=3 headline + N=2 ablation** | 240 | 44.2 h | **A 22.0 h, B 22.2 h** | **~$54** |
| N=3 + N=1 ablation | 210 | 38.9 h | 19.3 h / 19.6 h | ~$48 |
| N=2 + N=1 ablation | 150 | 27.7 h | 13.8 h / 13.9 h | ~$34 |
| N=5 + N=3 ablation | 390 | 71.9 h | 35.7 h / 36.2 h | ~$88 |

**N=3 headline, N=2 ablation is confirmed.** At about 22 h per machine, a start on the evening of Dec 4 finishes on Dec 5. Costing about $54 at Sonnet prices, it fits in the $100 of API credits (the pre-flight keeps 20% in reserve, so $80 usable). `MAX_USD` is $90 for the whole eval, $45 per machine. If the night starts late, cut the ablation to N=1, which saves about 2.6 h per machine, and log it in Deviations. These are model numbers; re-run `budget` after the first real runs replace the `sut_expected_s` guesses. Eval-night commands are in `docs/eval/two-machines.md`.

## Model route: the Max plan via `claude -p` (2026-12-01; superseded on Dec 1 by the API route, now the fallback)

Verdict's Tier 1 and the baseline both call the model through Claude Code headless (`claude -p --output-format stream-json`), signed in to the Max plan with a `claude setup-token` OAuth token. Neither process gets an API key. The exact flags are in `docs/eval/sut-contract.md` §2 and `eval/verdict_eval/claude_route.py`. The API-key path stays as a fallback for both systems together: `run --model-route api`. It needs a new results directory and a Deviations entry.

What changes for the budget:

- **Money:** $0 per token. The list-price-equivalent figures above still apply, as a measure of plan usage.
- **Limits:** the plan has a rolling 5-hour session limit and a weekly limit, plus a separate weekly Fable limit. Anthropic publishes these as multiples of Pro, not as tokens, and may change them. They are shared with everything else on the same account: claude.ai chats and other Claude Code sessions, including the ones we build with. So run the eval on an account nobody is using heavily, or keep `reserve_share` high.
- **Usage limit during a run:** the run is `infra_error` (`infra_reason: usage_limit`) and never scored. The runner waits until the reset time the CLI reports, or 10 → 20 → 40 → 60 min, never more than 5 h at a time. It then continues and re-runs the run in a later pass, at most 6 times each. Expect time lost to waiting if the plan is tight. The pre-flight estimates that time.
- **Two laptops:** each laptop needs its own Max account, because two machines on one account share its limits.

### Pre-flight

`budget` prints it. `run` prints it before a live run and refuses a plan that needs more than a week of usable limit (unless `--ignore-plan-limits` is given). It spreads the plan's list-price-equivalent cost evenly over the expected hours (one cluster, runs back to back). Then it compares the cost per 5-hour window and per week with `model_route.plan.window_capacity_usd` / `weekly_capacity_usd`, minus `reserve_share` (20%). Status:

- `fits`;
- `tight`: over 80% of a usable limit;
- `throttled`: windows fill up, so the eval takes about `extra_hours` longer;
- `exceeds_weekly`;
- `unknown`: capacity not calibrated, or prices null.

With the decided plan (22 held-out variants, N=3 headline + N=2 ablation, about 32.7 h, about $79 at the what-if prices above), demand is about **$12 per 5-hour window** and **$79 for the week**, assuming the eval finishes within 7 days.

### Calibrating the plan's capacity

Anthropic doesn't publish limits in tokens, so measure them once, on the account that will run the eval, before pre-registration:

1. Fill `prices` in `config.yaml`, then export `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` (keep it in 1Password, never in the repo). `python -m verdict_eval validate` checks that the CLI and token are present.
2. Note the session and weekly usage percentages, from claude.ai Settings → Usage or `/usage` in Claude Code.
3. Run the two hand-run baseline transcripts on train faults: `run --systems baseline --split train --n 1 --variants <two ids> --results-dir results/calibration`. Read their list-price-equivalent cost from `runs/<run_id>/score.json` (`frontier_cost_usd`).
4. Note the percentages again. Capacity ≈ cost ÷ (percentage-point increase ÷ 100), once for the window and once for the week. Use a few runs so a 1-point change isn't the whole signal.
5. Write the two numbers into `model_route.plan`, along with which Max tier it is, and re-run `budget`.

Repeat it if Anthropic changes the limits before Dec 7. If the eval would be `throttled`, either accept the extra hours or run the ablation on a second account.

### Open questions

- **Terms:** the docs say `claude setup-token` is for "CI pipelines and scripts" on a subscription. They also say third-party products built on the Agent SDK may not offer claude.ai login. We run Claude Code itself, for our own eval, not a product, but that is our reading, not a ruling. If in doubt, ask Anthropic or use the API fallback.
- **Smoke test:** the stream-json shape was checked only for a not-signed-in error, on 2.1.331. Do one signed-in run before the first real one: the `system/init` event in `claude_init.json` should show `apiKeySource: "none"`, the tools `Bash`, `StructuredOutput` and `mcp__verdict-read__*`, and verdict-read `connected`.
