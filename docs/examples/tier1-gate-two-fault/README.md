# Tier 1 Dec 3 gate: two faults, 1 run (2026-12-02 02:17–02:21 EST)

Train variant: two independent faults, checkoutservice missing an env var and a NetworkPolicy blocking currencyservice.

**Result: right.**
- Tier 1's conformal set was exactly the two true causes: `missing_env_var` on `Deployment/boutique/checkoutservice` and `networkpolicy_blocks_dependency` on `NetworkPolicy/boutique/currencyservice`.
- The decision was `ask_human` ("2 causes in the conformal set: a human decides"). This was Tier 1's own decision; it did not come from `deny-all`.
- No Skeptic or fix ran, as designed for a set of size 2.
- 3 verdict-read calls; 31,625 frontier tokens; $0.050 list price.

Caveat: under the default (unfitted) weights, the pair beat the best single cause only narrowly (final 3.317 vs 3.200), and the conformal step is still the labelled stub. The train-run weight fit and Abhinav's calibration should widen that margin.
