# Tier 1 gate, attempt 1 (2026-12-02 00:45–01:30 EST): invalid, no tools

These three NetworkPolicy-cascade runs ran before the fix in eed6ca1. `claude -p` starts in an empty temp dir, and `.mcp.json` launched verdict-read with a relative `uv run`, so the MCP server never started and the model investigated without tools. The results: 0/3.
- Run 1 named NetworkPolicy and memory causes on cartservice; the Skeptic correctly refuted the NetworkPolicy one against live traffic.
- Run 2 got no incident, because the receiver filed its alerts as updates to run 1's incident.
- Run 3 got `unknown`.

Kept as the record of the bug, not as gate results.
