"""Fix-test copies ("shadow testing", P7): try a fix on a copy of one service before approval.

Offline half (this package today): validate the agent's patch, decide whether it can be
tested on a copy, and render the copy's objects for namespace `verdict-shadow`. First live
piece: `drift.check_drift` refuses when the live target or a ConfigMap it reads differs
from Git (`prepare_fixtest(..., live=kubectl_fetch())`). The rest of the live
half (apply with `.secrets/shadow.kubeconfig`, synthetic traffic, scoped checks, teardown,
`runs/<incident_id>/fixtest.json`, `verify.shadow.test`) lands once P3 is merged.
"""
