"""Fix-test copies ("shadow testing", P7): try a fix on a copy of one service before approval.

Offline half (this package today): validate the agent's patch, decide whether it can be
tested on a copy, and render the copy's objects for namespace `verdict-shadow`. The live
half (apply with `.secrets/shadow.kubeconfig`, synthetic traffic, scoped checks, teardown,
`runs/<incident_id>/fixtest.json`, `verify.shadow.test`) lands once P1 and P3 are merged.
"""
