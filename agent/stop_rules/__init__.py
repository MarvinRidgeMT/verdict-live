"""ADD-07 stop rules: declare only after verify, then stop.

Loop-independent pieces that a Tier 1 loop wires in (see README.md):

- `StopRuleGate`: per-incident write gate (rules 2, 3, 4, 5).
- `Clock` / `render_turn_header`: the clock in every turn's prompt (rule 5).
- `finalize_verdict`: `status` is computed from verify, never taken from the model (rule 1).
- `run_tier1`: reference loop that waits for verify and never times out silently (rules 3, 6).
- `GateLog`: run-log lines for every refusal, component `gate` (rule 7).
"""
