# mcp_read/ (owner: Anish)

Python package `mcp_read`: the read-only MCP server `verdict-read` that the agent (and the baseline, where fair) uses to look at the cluster: pods, events, logs by pointer, metrics, traces, manifests. It runs as the `verdict-reader` service account (get/list/watch only, no secrets), has no write paths, and writes one run-log line per tool call (`component: mcp_read`) so reports can cite each call by `evidence_id`.
