# Architecture diagram (first draft, 2026-11-30)

![Verdict Live architecture](./architecture.svg)

**What it shows:** the path from an alert in the kind cluster to a verified (or reverted) fix, plus the evaluation harness that scores Verdict against the plain-Claude baseline.

**Why this layout:** top to bottom follows the order an incident moves through the system (cluster → incident → agent → fix path). The evaluation harness sits in its own column on the right because it drives the system from outside and must stay independent of it. The two side lines are the only ways the agent touches the cluster: reading through the read-only MCP (dashed blue, right) and writing through `make sync` (orange, left).

**Colours mean something:** blue is observability and read-only access, orange is anything that changes the cluster, purple is the agent and models, green and red are the verify outcomes, grey is evaluation. Dashed lines are read-only.

**Assumptions (check as the branches land):** component and service-account names follow `CLAUDE.md` and the P0–P9 briefs. The incident receiver port (9095), the escalation rule from Tier 0 to Tier 1 and the approval-page details may change when P1, P4 and Sid's work merges.

**Editing:** the SVG is hand-written (no renderer needed). Edit it directly and keep it about 840px wide.
