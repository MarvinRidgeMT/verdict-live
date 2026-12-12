# Tier 0 routing threshold (`routing.tier0_min_class_score`)

**Status (2026-12-01): not calibrated yet. The value in `agent/config.yaml` is still the 0.80 placeholder.** Two inputs are missing:

1. **SIE class scores.** No producer writes the `class.fault_cause` facts that routing compares against the threshold yet. Abhinav owns this; the fact kinds are documented in evidence v1.0 (S0).
2. **Train history.** P6's `ClusterPlatform` is not wired, so `data/history/` has only simulated samples, with no evidence and no scores.

Until both exist:
- With SIE on, Tier 0 never fires: every incident steps to Tier 1 (`sie_missing`).
- With `--sie off` (the rules-only ablation), Tier 0 fires on rules plus the diagnose facts.

The Dec 2 live gate ran with `--sie off`.

## How it is set (when the data exists)
```bash
uv run python -m verdict_eval.tier0_threshold --history data/history --out docs/agent/tier0-threshold.json
```
1. Each train sample is routed exactly as at runtime (`agent.route.route`, threshold 0) to get its rule's cause, target and SIE score.
2. Tier 0 fires at threshold t when that score is ≥ t. A fire is correct when the cause and the target service match the label.
3. **Rule:** pick the lowest t in 0.50–0.99 whose precision is ≥ 95%. A wrong Tier 0 fix is worse than escalating.
4. **Leave-one-variant-out:** for each variant, pick t on the others and score the held-out variant at it. This gives the precision and coverage we report.
5. Copy t into `agent/config.yaml` by hand. Agent code never reads labels.

**Guards:** the tool refuses any path containing `heldout`, `ground_truth` or `.runs`, and any row whose `split` isn't `train`.

## Incident-memory bonus
- On a verified past fix by the same playbook on the same workload and container, routing adds `tier0.memory_bonus` (0.05) to the class score.
- Calibration runs without memory (bonus 0). Report precision with memory hits separately once memory has train entries.
- Memory is filled only from verify-passed train runs and is frozen for held-out evaluation.

## Coverage gaps (by design)
- **ConfigMap and NetworkPolicy faults** (configmap_typo, netpol_cascade), including their drift variants, have no status-field rule, so they always go to Tier 1.
- **Image drift** (an image changed out of band) steps down. Re-syncing an image is an image edit, which admission R2 denies to the agent accounts.
- **Bad image tag by commit** is proposed as a `revert`. Since 2026-12-11 apply sends it to P3 as the reverse diff of the commit (`docs/agent/design.md` 20).
- **Multiple targets** (one commit breaking two Services, or two faulty workloads) always go to Tier 1.

## Precision/coverage curve
_To be filled from `docs/agent/tier0-threshold.json` after the first real calibration run._
