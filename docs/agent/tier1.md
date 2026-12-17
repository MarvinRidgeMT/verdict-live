# Tier 1: investigation, exact cause search, Skeptic, stop rules (S2)

Code: `agent/tier1/`. Spec: `docs/specs/S2-tier1-loop.md`. Plan and review decisions (R1–R13): `docs/plans/anish-tier1.md`.

## Flow (`agent.tier1.run`, called by the pipeline)

| Step | Who | What |
|---|---|---|
| Facts | code | evidence.json v1.0 facts (else facts derived from incident.json, each with a run-log line). `class.fault_cause` facts become Decide scores. |
| Investigate | Claude (`claude -p`, read-only verdict-read tools, JSON schema) | Typed hypotheses `{cause_label, target_resource, supporting/contradicting_evidence_ids, predicted_observations}`. One retry on invalid output, then ask_human. Without `.mcp.json` it runs tool-less from the evidence. |
| Check | code (`observe.py`) | Each predicted observation → true/false/unknown against Prometheus / the API server. Errors, missing series and untraced services are `unknown`, never `false`. One `tier1.observe` line each. |
| Search | code (`cause_search.py`) | Every cause set of size 1–3 over ≤ 15 candidates, scored with the spec formula. |
| Conformal | Abhinav's step (`agent.evidence.conformal_set`) or a labelled stub | Set size 1 → proceed (benign → no_action), but only if the cause passes the plausibility floor: not refuted by its own checks, and with cited evidence or a confirmed check. 2–3 → ask_human; empty → ask_human/unknown. If the real step raises, the set is empty (ask_human), never the stub. |
| Skeptic | Claude, adversarial prompt | One typed refuting check, run by code. At most one round. A refutation drops the cause, reruns the search and logs `extra.event = self_correction`. |
| Fix | Claude | Unified diff for the single cause; code validates it (paths, target object, no image/security/RBAC changes, `git apply --check`) and picks the verify contract by label. Tier 1 never applies. |

Every prompt starts with the clock line (elapsed / budget, turns, list-price, last verify). At 80% of any budget no new change is proposed (`wrap_up_no_new_change`). Budget, model and loop errors end in ask_human with the current cause set (`budget_exhausted_no_decision`, `model_error_no_decision`, `loop_error_no_decision`). `UsageLimitError` propagates so the pipeline marks an infrastructure error.

## Scoring
`score(S) = w1·explained + w2·supported − w3·contradicted + w4·obs_true − w5·obs_false − w6·(|S|−1)`, plus `decide_weight · mean(Decide score)`.
- **explained:** the fraction of alerting services covered. A cause covers a service if it sits on it or on something it calls, transitively, through the pinned graph `agent/tier1/service_graph.json` (`python -m agent.tier1.depgraph --write`).
- **supported / contradicted:** distinct cited facts on the cause's call path, divided by the fact count.
- **obs_true / obs_false:** fractions of *decided* checks. A rate or latency check on an already-alerting service restates the alert and counts as unknown.
- **Multi-cause sets:** every member must earn its place. Either it covers an alerting service the others don't, or it is independently confirmed (its own cited evidence plus a confirmed check). Ineligible sets are counted, not ranked.
- **Probabilities:** a softmax over set scores (temperature 0.25); a cause's probability is the mass of the sets containing it. Softmax is relative, hence the absolute floor above.
- **Decide singles:** only taxonomy labels are used; others are ignored and noted. The pipeline also drops a proposal whose label isn't in `causes.yaml`.
- **Checks:** `endpoint_count` uses the EndpointSlice series that `ServiceNoEndpoints` alerts on.
- **Default weights:** `w1=3, w2..w5=1, w6=0.25`. Fit them with `python -m verdict_eval.tier1_fit` on train runs only, which writes a marked `tier1:` block in `agent/config.yaml`.

### Known limits (reviews of 2026-12-01/02; not changed, watch them in the fit)
- **Over-cited symptom:** a symptom cause the model cites more evidence for can outrank a thinly cited upstream cause with no decided checks. The formula is the spec's; the Skeptic and the fit are the guards.
- **Confirmed pairs:** two independently confirmed causes covering the same alerts may outscore either single. The result is a 2-cause set (`ask_human`), which is conservative.
- **Skeptic cap:** the one-round cap applies per Tier 1 run. Rerunning an incident before any write runs the Skeptic again. After a write, the incident guard blocks further changes anyway.
- **Decide-only singles:** a Decide-only candidate gets full `explained` credit with no cited evidence. A strong Decide score on a symptom-level service could outrank an evidence-backed upstream cause whose checks came back `unknown`. In the reviewer's example this produced a 2-cause set (`ask_human`), not a wrong `proceed`.
- **Cited evidence only:** `supported` counts the evidence ids the model chose to cite, so a model that under-cites the true cause weakens it. The reviewer could not make this flip a decision.

### Patch scope
A proposed patch is applied to a temp copy, and every YAML document is compared before and after (`agent/tier1/patch_scope.py`). Only the target object may change, and only under these fields:
- **Deployment:** container `resources`, `env` and probes; `strategy`; `paused`; pod-template labels and annotations. An `image` may change only for `bad_image_tag`, and only its tag.
- **Service:** `selector`.
- **ConfigMap:** `data`.
- **NetworkPolicy:** `ingress`, `egress`, `podSelector` and `policyTypes`.

Env values from Secrets are refused.

## Stop rules (ADD-07, PR #16)
- `fixed` only from a passing verify: the pipeline's receipt check and `verdict_guard.finalize_verdict`, ported to verdict v1.0.
- Wait for recovery and one change per run: the pipeline blocks on apply-and-check with no model turns in between.
- Across runs, `agent/stop_rules/incident_guard.py` keeps `runs/<incident>/write_guard.json`. Under a file lock, the write is claimed (`awaiting_verify`) *before* apply, then settled from the receipt. After a pass, later writes are refused with `incident_resolved`. While a change has no verify result, including after a crash, they are refused with `one_change_per_verify_cycle`.
- Every refusal is a `gate` line with `extra.reason`.

## Run-log lines Tier 1 writes
`tier1.facts`, `tier1.investigate` (validation and mcp_config), `tier1.observe`, `tier1.cause_search` (`extra.decision, top_sets, n_enumerated, n_ineligible, stub, calibrated, members, n_calibration, coverage_interval`), `tier1.skeptic` (`extra.refuted: [{cause, reason}]`, `accepted`, `query`; self-correction events), `tier1.fix`, `gate`. Model calls are logged by `agent/llm.py`. `tier1_search_input.json` in the run dir holds the search input, with no labels.

## For Abhinav
- **Conformal:** `agent.evidence.conformal_set(scores: dict[str, float]) -> set[str]`. Keys are `"<cause_label>@<Kind/namespace/name>"` and values are Tier 1 inclusion probabilities. Calibrate on those, from train runs, and set `conformal_set.calibrated_on_tier1 = True`. Until then the run log says `calibrated: false`, and the coverage level is a target, not a guarantee.
- **Coverage range:** even when calibrated, `coverage_level` is a target averaged over calibration draws. The one frozen calibration of n cases achieves a coverage that follows Beta(k, n+1-k), k = ceil((n+1)(1-alpha)) (Angelopoulos & Bates 2021, arXiv 2107.07511). `agent.tier1.conformal.coverage_interval(n, alpha)` gives its 5th and 95th percentiles (pure Python, exact up to bisection). When the hook exposes `calibration` (with `n` and `alpha`, as `evidence.conformal.agent_hook` does) and `1 - alpha` equals the reported coverage, `ConformalOut` carries `n_calibration` and `coverage_interval`; `tier1.loop` passes them on through `Tier1Result` (not through `cause_search`), the `tier1.cause_search` run-log line records them, and the pipeline writes the optional `verdict.coverage_interval`. The report, postmortem and approval page then say, for example, "target 90%; with 30 calibration cases, actual coverage is likely between 80% and 97%". The stub, an uncalibrated step, a level mismatch or k > n give no range, and only the target is shown.
- **Decide scores:** `class.fault_cause` facts with `value.scores {label: p}` and a Deployment/Service `subject`.
- **`log_pattern` predictions:** these stay `unknown` until log template ids exist.

## For S3 (gate)
Tier 1 returns `agent.types.Proposal` with `verify_contract` set from the cause label. Its patch has already passed the R11 checks; the gate still runs its own floor.

## Running the Dec 3 gate
The runner is `eval/verdict_eval/tier1_gate.py`. It is eval-side because it scores against ground truth.

Run it on an integration worktree that merges PRs #11 (verify), #12 (incident and verdict-read) and #18 (faults). It also needs `make incident-receiver-bg` running and a `claude` login (`claude auth status` must say `loggedIn: true`). Variant ids go on stdin, never on a command line:

```bash
printf 'netpol-catalog-port\n' | uv run python -m verdict_eval.tier1_gate --repeat 3
printf 'two-checkout-env-currency-netpol\n' | uv run python -m verdict_eval.tier1_gate
```

Each run goes through these steps:
1. Inject the fault (P2's API, which takes the cluster lock).
2. Wait for P4's incident.
3. Run `python -m agent ... --approval-policy deny-all`, so nothing is applied.
4. Score the cause set against ground truth: exactly the true causes, plus ask_human for two faults.
5. Clear the fault, even if a step failed.

Scoring compares exact cause keys (label and target object), in the gate and in the weight fit. Results land in `docs/examples/tier1-<n>/` (verdict, run log, search input, `gate.json`) with `tier1-gate-labels.json` for `verdict_eval.tier1_fit`. A pass needs the cascade right in ≥ 2/3 runs and the two-fault run to abstain.

## Checker vs live telemetry
On 2026-12-02 every query kind was sent read-only to the live cluster (healthy, no fault). All 19 checks were decided; none came back unknown. The answers are recorded in `tests/fixtures/telemetry/t1-live-healthy.json` and replayed by `test_recorded_live_healthy_cluster`.

The probe found one bug: Python services name client spans with a leading slash, so the span-name regexes now allow an optional `/`.

## Drift faults: resync and adopt
In about half the train faults, the object differs from Git, or exists only in the cluster. `drift.compare` checks the Git manifest's declared fields against the live object, in code:
- **The cause's fields drifted and Git is correct** → `Proposal(action="resync")`, with no model call. P3 runs `verify resync` (S0's apply.py).
- **The fault is the deployed commit itself** (X1, 2026-12-11) → `Proposal(action="revert")`, with no model call. A fault injected by commit lives on the run branch the cluster deploys (`cluster.manifests_head`), not in the agent's checkout, so the checkout looks healthy and live looks drifted. `agent/tier1/git_fault.py` compares live with the manifest *at `manifests_head`* first: if live differs from it in the cause's fields, it's drift and `resync` fixes it; if live matches it, re-applying Git would change nothing, so Tier 1 reverts the one window commit that wrote the faulty value. The commit must be in the deployed history, land before the first firing alert, change one file and only this object's cause fields in it, and nothing may have changed those fields since. Otherwise the incident goes to a person (`fault_in_git`), never to a no-op resync. With `manifests_head` unknown, the old behaviour stands.
- **The object exists only live** → `action="adopt"`. The model returns the corrected object (`prompts/adopt.md`). Code builds one new file `platform/manifests/boutique/<kind>-<name>.yaml` plus its `kustomization.yaml` line, and checks it against the live object. For a NetworkPolicy, only `ingress` may differ, peers only by `podSelector.matchLabels`, integer ports, no `endPort`. These are the same rules as S3's gate (#33) and P3's apply-and-check (#43).

Live on Sonnet 5.5, both cascade runs that reached the fix step produced an adoption the gate allowed; `docs/examples/tier1-gate-sonnet/` has the details.

## Not done yet
- The live gate run itself (see above). It is blocked on the `claude` login and the integration worktree.
- Fitted weights; the defaults apply until the train runs exist.
- Telemetry recorded *during* a fault (the live fixture is a healthy baseline).
