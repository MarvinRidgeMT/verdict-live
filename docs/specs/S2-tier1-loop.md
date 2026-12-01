# S2 — Tier 1: Claude investigation, exact cause search, Skeptic, stop rules (owner: Anish · after S0 · ~1.5 days · Dec 3 gate)

**Where to run:** a new worktree branch `anish/tier1`, from `anish/agent-core` (S0). It can run in parallel with S1. The **Dec 3 team gate** is "Tier 1 gets the NetworkPolicy cascade right in at least 2 of 3 runs".

## Why
Tier 1 is where Verdict differs from plain Claude + kubectl. Instead of one confident guess, it returns a **set of causes** with scores, which Abhinav's conformal calibration turns into a set with a coverage guarantee (target 90%). A set of 1 → proceed; bigger → ask a human. A Skeptic step tries to disprove the top cause before anything is changed. Stop rules from Incident-Arena keep it from declaring "fixed" early or changing things after success.

## How to work: skills and plugins
This prompt is an **approved spec**. Skip brainstorming and design Q&A; ask only if something here is impossible or contradicts the repo or the docs (this overrides any skill that says to brainstorm first).
If these are installed, use them. If one isn't, follow the same practice by hand and say so in your final report.
- `superpowers:using-git-worktrees`: create this prompt's worktree and branch; never work in the main checkout.
- `superpowers:writing-plans`: turn this spec into a plan at `docs/plans/<branch>.md` before coding.
- `codex-review:plan`: send the plan to Codex for an independent check before writing code; fix what it finds first.
- `superpowers:subagent-driven-development` (or `superpowers:executing-plans`): work the plan task by task with a review after each one. `superpowers:dispatching-parallel-agents` only for independent offline pieces; anything that touches the cluster stays serial under `scripts/with-cluster-lock`.
- `superpowers:test-driven-development`: write the failing test first for every module.
- `superpowers:systematic-debugging`: as soon as something fails twice. Find the root cause; don't guess-fix.
- `zizi-skills:source-driven-development` plus the Firecrawl `read-docs` skill / Firecrawl MCP: check every API, flag, model name, field and version against current docs or the pinned source, never memory. Put the source URL in a comment next to any non-obvious value.
- Graphify MCP (if the repo is indexed): `graphify_find`, `graphify_callers`, `graphify_impact` and `graphify_tests_for` before changing shared code (contracts, `agent/llm.py`, `agent/pipeline.py`). If the graph's commit isn't HEAD or the repo isn't indexed, use grep.
- `superpowers:verification-before-completion`: run the command and show the output before ticking any "Done when" item.
- `superpowers:requesting-code-review`, then `codex-review:code` (an independent second-model review) before you finish. Fix what they find, then `superpowers:finishing-a-development-branch`: push and open a PR into `main`; never merge it yourself.
- `superpowers:receiving-code-review`: when acting on review findings, check each one against the code before changing anything; push back on wrong ones with evidence.
- `zizi-skills:handoff`: if you stop early or the session gets long, write `docs/handoffs/<branch>-<date>.md`.
- Repo rules from `CLAUDE.md` apply: cluster-changing commands only through `scripts/with-cluster-lock`; context `kind-verdict` only; a run-log line for every tool or model call that matters to the eval; opaque ids; never read `faults/ground_truth/`, `faults/heldout/` or `faults/.runs/` from agent, evidence or tool code.

**Specific to this prompt:**
- `prompt-design:prompt-design`: for the Tier 1 investigator and Skeptic prompts (role, evidence format, required JSON output, stop rules, clock).
- `data:statistical-analysis`: for checking the cause-search scoring against train runs.
- Firecrawl `read-docs`: `claude -p` options for tool allowlists, MCP config, max turns and structured JSON output.
- `zizi-skills:monitoring`: the predicted-observation checker's PromQL and Jaeger queries, each tested against recorded train telemetry.
- `zizi-skills:adversarial-review`: independent reviewers attack the cause-search scoring (can a symptom-level cause outrank the real upstream one?) before the PR.

## Part A — Investigation (`agent/tier1/investigate.py`)
1. Call Claude through `agent/llm.py` (`claude -p`, Max plan) with: the incident summary, the evidence facts (each with its evidence id), the root-cause taxonomy (`faults/causes.yaml` labels and descriptions only), the service dependency graph (from manifests: which service calls which, via env addresses), and the **verdict-read MCP tools** (read-only). No write tools at this stage.
2. Required output (JSON schema enforced): a list of **hypotheses** `{cause_label, target_resource, supporting_evidence_ids[], contradicting_evidence_ids[], predicted_observations[]}`. `predicted_observations` are **typed** so code can check them: `{kind, ...}` with kind one of `no_traffic{from,to,after}`, `error_rate_above{service,value,after}`, `latency_p95_above{service,ms,after}`, `restarts_rising{deployment}`, `endpoint_count{service,equals}`, `log_pattern{service,template_id}`, `object_field_equals{kind,name,path,value}`. Free-text observations are rejected; one retry on invalid JSON, then `ask_human`.
3. Turn and time budgets from config; the clock is shown each turn (see Part D).

## Part B — Exact cause search (`agent/tier1/cause_search.py`)
With 11 services and a fixed taxonomy, enumerate **every cause set of size 1, 2 and 3** built from the hypotheses (and, for completeness, the top-k single causes from Abhinav's scores even if Claude didn't propose them).
- **Score each set** by code, not the model: how well it explains the observed symptoms through the dependency graph (each alerting service must be explained by a cause on itself or on a dependency it calls), how much evidence supports vs contradicts it, and a size penalty. Each predicted observation is **checked by code** against telemetry and Kubernetes state (true / false / unknown).
- Combine with Abhinav's Decide/class scores into a final score per cause. **Hand the ranked causes and scores to Abhinav's conformal step** (`evidence.conformal_set(scores) -> set`, or the interface he provides; stub with a fixed threshold until it lands).
- Output: the conformal cause set, with scores, coverage level and evidence ids. Set size 1 → `decision: proceed`; size 2–3 → `decision: ask_human`, with the set shown; none plausible → `ask_human` with "unknown".

### Scoring formula (implement exactly, then fit the weights)
For a candidate cause set S:
`score(S) = w1·explained(S) + w2·supported(S) − w3·contradicted(S) + w4·obs_true(S) − w5·obs_false(S) − w6·(|S| − 1)`
- `explained`: fraction of alerting services covered, where a service is covered if a cause in S sits on it or on a service it calls (transitively, via the dependency graph).
- `supported` / `contradicted`: distinct evidence ids for or against, normalised by the total evidence count.
- `obs_true` / `obs_false`: fraction of predicted observations that code confirmed or refuted (`unknown` counts as neither).
- Fit w1–w6 on **train** runs only by grid search, maximising top-1 cause accuracy with a tie-break on smaller sets. Write them to `agent/config.yaml` and freeze them before the pre-registration commit.
- At most 15 candidate causes, so at most 455 sets of size 3: enumerate them all, no heuristics.

## Part C — Skeptic (`agent/tier1/skeptic.py`)
Before proposing a fix for a size-1 set: a second `claude -p` call with a different, adversarial prompt ("find the strongest evidence this cause is wrong; propose one check that would refute it"). Code runs the proposed check through verdict-read. If the check refutes the cause → drop it, rerun the cause search, and log it as a **self-correction** event (judges value this). Cap: one Skeptic round per incident.

## Part D — Fix proposal and stop rules (merges ADD-07)
1. For `proceed`: Claude proposes a patch for the single cause (unified diff against `platform/manifests/`), using runbook hits from Abhinav's search as context. The patch goes to the gate (S3); Tier 1 never applies anything itself.
2. **Stop rules, enforced in code:**
   - "Fixed" is a verify result: only a passing verify (signed, once ADD-06 lands) can set `fixed`. Otherwise `fix_applied_unverified`.
   - Freeze after success: once verify passes, further write requests for the incident are refused (`incident_resolved`).
   - Wait for recovery: after apply, the loop blocks on verify; no model turns in between.
   - One change per verify cycle.
   - A clock in every prompt: elapsed, budget, turns used, last verify status and its age; at 80% of budget, instruct the model to wrap up with a cause set and `ask_human`.
   - Never-declare guard: budget exhausted → `ask_human` with the current set.
   - Every refusal logged with component `gate` and a reason code.

Clock line added to every Tier 1 prompt turn, e.g.:
`[clock] elapsed 212s / 420s · turns 7/12 · list-price $0.41 / $1.50 · last verify: none · at 80% of budget, return your cause set and ask_human`

## Tests (FakeLlm, no cluster)
- Cause search on synthetic graphs: a single upstream cause beats symptom-level causes; two independent faults → a 2-cause set; contradicted hypotheses are dropped.
- The predicted-observation checker against recorded telemetry.
- The Skeptic refutation path changes the answer and logs self-correction.
- Each stop rule (the ADD-07 test list).
- `live` (train faults): the NetworkPolicy cascade 3 times (the Dec 3 gate: right in ≥2/3), and the two-fault variant returns a 2-cause set with `ask_human`. Save runs to `docs/examples/tier1-*`.

## Done when
- [ ] Investigation, exact cause search, Skeptic and stop rules implemented with tests.
- [ ] Conformal hook wired (real or stubbed, labelled).
- [ ] Dec 3 gate met on train cascade runs; two-fault abstain shown.
- [ ] Prompts committed under `agent/tier1/prompts/`; PR opened from `anish/tier1`.

## Report back
Gate results (3 runs), average tokens and list-price $ per Tier 1 incident, how often Skeptic changed the answer, and any interface changes Abhinav needs.
