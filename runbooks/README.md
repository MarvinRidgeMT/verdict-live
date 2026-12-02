# Runbooks

One generic runbook per cause label in `faults/causes.yaml` (except `unknown`). They describe
how a cause shows up in any service, never a specific fault variant, so they leak nothing about
the suite. `evidence.search` indexes the `##` sections; the pipeline attaches the top hits to
evidence.json `extra.runbook_hits` and the agent may quote them.
