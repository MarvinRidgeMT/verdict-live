# Tier 1: traffic checks don't refute a Service selector mismatch (2026-12-13)

## Live evidence

Train variant `sel-catalog-canary` on the Mac (a Git commit changes `productcatalogservice`'s
Service selector). Tier 1 found the right cause, `service_selector_mismatch` on
`Service/boutique/productcatalogservice`, score 0.81, the only member of the cause set. It still
decided `ask_human`, because `tier1.cause_search` said "single cause is refuted by its own checks".
The investigator's predictions, as code checked them:

| Prediction | Result |
|---|---|
| `endpoint_count` productcatalogservice = 0 | true (0 endpoints) |
| `no_traffic` frontend → productcatalogservice | false (10.5 calls/s of non-error client calls over the 120 s window) |
| `no_traffic` (second caller) → productcatalogservice | false (1.6 calls/s) |
| `restarts_rising` | false |

`_below_floor` stops a lone cause when it has more `false` checks than `true` ones: 3 against 1.
Another run of the same variant passed because Claude chose different predictions.

## Why traffic keeps flowing

A selector change removes the Service's endpoints but touches no pod. The callers' gRPC clients
hold long-lived connections to the pod IPs they already resolved, and kube-proxy/conntrack keep
established flows, so calls keep succeeding until a pod or a connection restarts. The
`wrong_selector` family doesn't roll any pod (`faults/families/wrong_selector.py`: "every pod
stays Running and Ready"). So `no_traffic` comes out false whether or not the selector is the
cause. It can't tell the two apart, so it isn't a valid check for this label (review rule R10).
`restarts_rising` can't tell them apart either, because nothing restarts.

## What was wrong in the code

R10 was enforced only for the Skeptic (`skeptic.REFUTERS`, `check_is_relevant`). A Skeptic check
that isn't a valid refuter for the label is rejected (`accepted=False`), never run, and its
reason is logged. The investigator's own predictions had no such filter. `cause_search` treated
only alert restatements (R4) as `unknown`, so every other prediction counted for or against the
cause in `obs_true`/`obs_false`, `_dropped` and `_below_floor`. The same gap was in `REFUTERS`
itself, which listed `no_traffic` for `service_selector_mismatch`.

## Change

- `agent/tier1/cause_search.py`: a new table, `NON_DISCRIMINATING = {"service_selector_mismatch":
  {"no_traffic", "restarts_rising"}}`. In `_from_hypothesis`, a prediction of one of these kinds
  for that label becomes `unknown` ("`<kind>` does not discriminate `<label>`"), the same way an
  alert restatement does. It keeps its query and stays in the run log and in
  `tier1_search_input.json`. It counts neither for nor against the cause, in both directions: a
  `no_traffic` that happens to be true is no confirmation either.
- `agent/tier1/skeptic.py`: `REFUTERS["service_selector_mismatch"]` drops `no_traffic`. It keeps
  `endpoint_count` and `object_field_equals` on the Service itself.
- Other labels are unchanged. Only `service_selector_mismatch` removes the endpoints of an
  existing Service while its pods stay up. `probe_misconfigured` (readiness) stalls the rollout
  while the old pod keeps serving, and the `stuck_rollout` labels keep their old pods.
- `networkpolicy_blocks_dependency` is unchanged. `faults/families/netpol_cascade.py` notes that
  kindnet, like most iptables/nftables CNIs, checks only *new* connections, so established ones
  survive a new policy. That is the same long-lived-connection effect. The family therefore
  rolls the guarded Deployment, the callers reconnect, and `no_traffic` does discriminate for
  faults injected that way. If a real policy change ever arrives without a pod restart,
  `no_traffic` false could wrongly refute it too. That case isn't in the suite, so it is left
  alone.

## Tests

`agent/tier1/tests/test_cause_search.py`:
- The live case: a lone selector cause with `endpoint_count` true, two `no_traffic` false and
  `restarts_rising` false proceeds, with `obs_true` 1.0.
- A true `no_traffic` doesn't confirm a selector cause either.
- `endpoint_count` false or an object check that comes out false still refutes it.
- `no_traffic` false still refutes `networkpolicy_blocks_dependency`, `wrong_env_value` and
  `configmap_value_wrong`, and `restarts_rising` false still refutes `memory_limit_too_low` and
  `probe_misconfigured`.
- The table is pinned and uses taxonomy labels only.

`agent/tier1/tests/test_skeptic.py`:
- A Skeptic `no_traffic` check on a selector cause is not accepted and never runs.
- `endpoint_count` still refutes, and the Service object check is still relevant.
- The whole `REFUTERS` table is pinned (only this entry changed), and no refuter is a
  non-discriminating kind.

## Calibration impact

No code hash covers `agent/tier1/`. `faults/heldout.sha256` `# CODE` hashes `faults/`, the guard's
`code_version` hashes `guard/` and `verify/shadow/`, and `prereg.lock.json` hashes configs, the
pre-registration, the held-out hashes, the prompt and the shard plan. So nothing has to be
regenerated to load. However, the frozen Tier 1 conformal set (`evidence/calibration/conformal.json`,
`q_hat` 0.678) and the cause-search weights were fit on the Dec 2 train batch with the old
counting. A run whose selector cause carried these predictions now gets a higher `obs_true`
(w4 = 1.0, w5 = 0.0), so its Tier 1 probabilities can differ from what the calibration saw.
Recorded `tier1_search_input.json` files keep the old verdicts, so a refit on them would not see
the change. This is a change to the system after pre-registration and needs an entry under
Deviations before any run that uses it is reported.
