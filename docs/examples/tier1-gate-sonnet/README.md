# Tier 1 Dec 3 gate on the pre-registered model: Sonnet 5.5 (2026-12-02 10:53–11:49 EST)

`claude-sonnet-5-5`, as pre-registered, run on the Max-plan route (`VERDICT_MODEL_ROUTE=plan`). The `api` route needs the eval harness's key. All runs used approval `deny-all`, so nothing was applied.

| Run | Variant | Cause set | Right | Fix | Gate | Frontier tokens | List price |
|---|---|---|---|---|---|---|---|
| tier1-1 | NetworkPolicy cascade | networkpolicy_blocks_dependency @ NetworkPolicy/productcatalogservice | yes | **adopt** (policy exists only live; checked "adoption ok") | allowed | 52,000 | $0.083 |
| tier1-2 | NetworkPolicy cascade | same | yes | none: 80% wrap-up reached after 14 tool calls | refused `wrap_up_no_new_change` | 103,189 | $0.071 |
| tier1-3 | NetworkPolicy cascade | same | yes | **adopt** | allowed | 110,096 | $0.091 |
| tier1-4 | two faults | missing_env_var @ checkoutservice + networkpolicy_blocks_dependency @ currencyservice | yes | none: 2-cause set → ask_human | n/a | 35,100 | $0.032 |

**Gate: met.** The cascade was right 3/3; the two-fault variant abstained with both causes.

**Bug this run confirmed fixed.** An earlier Sonnet attempt (not saved) lost one run: the Skeptic refuted the true cause with a `no_traffic` check whose window reached back before the fault, so pre-fault traffic leaked in. Fixed in 074ec54, which judges the last 2 minutes.

**Open:**
- **Budget tuning.** One run in three spent 80% of the 420 s budget on investigation before the fix step.
- **Adopt applies.** It needs P3's PR #43 merged; then approval `auto-approve-if-gate-passes` can carry it to verify.
