# S2 Tier 1 (investigation, exact cause search, Skeptic, stop rules): implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Tier 1 step that turns an incident plus evidence into a conformal **cause set** (proceed / ask_human), with a code-checked Skeptic round, a fix proposal for the gate, and the ADD-07 stop rules enforced in code.

**Architecture:** Claude (through the S0 model client) proposes typed hypotheses using read-only verdict-read tools. Everything after that is code: an observation checker turns each predicted observation into true/false/unknown against Prometheus/Kubernetes, an exact search scores every cause set of size 1 to 3 with the fixed formula, the posterior inclusion probability of each cause goes to Abhinav's conformal step (a labelled stub until it lands), and the stop rules come from `agent/stop_rules` (ADD-07, PR #16, merged into this branch).

**Tech Stack:** Python 3.12 (uv), pydantic v2 (output schema and validation), pyyaml, jsonschema, pytest; `claude -p --output-format json --json-schema` via `agent/llm.py` (S0).

**Spec:** `docs/specs/S2-tier1-loop.md` (copy of the approved prompt; it travels with this plan).

## Context and dependencies (checked 2026-12-01)

| Needs | Where it is | How this plan handles it |
|---|---|---|
| S0 `agent/llm.py` (`run_claude`, `LlmResult`, `FakeLlm`), `agent/config.yaml`, `agent/pipeline.py` | S0 session is running; branch `anish/agent-core` not pushed yet | Tier 1 codes against a `LlmClient` Protocol in `agent/tier1/llm_port.py` that mirrors S0's spec signature. Task 8 rebases onto `anish/agent-core` and swaps the port for the real client. Nothing outside `agent/tier1/` changes before that. |
| ADD-07 stop rules | `sid/stop-rules` (PR #16) | Merged into `anish/tier1` (commit e1fb1c6). Reused as-is; extended only where noted. |
| Cause taxonomy `faults/causes.yaml` | `anish/faults` (PR #18) | Loaded by path at runtime; tests use a fixture copy. Only `label` and `description` reach the prompt. |
| verdict-read tools | `anish/incident` (PR #12) | Investigation and Skeptic get them through `--mcp-config` (read tools only). The observation checker uses `mcp_read.prom` / `mcp_read.kube` directly (P4 docs say wrappers should, for parity), behind a `Telemetry` Protocol, so unit tests need neither. |
| Abhinav's Decide/class scores + `conformal_set` | no branch yet | `agent/tier1/conformal.py`: uses `evidence.conformal_set` if importable, else a threshold stub with `stub: true` in the output and the run log. |
| Live gate (cascade 3x, two-fault) | needs S0 + PRs #11, #12, #18 + cluster | Task 9, on a scratch integration worktree, serial under `scripts/with-cluster-lock`. |

Evidence ids: P4 emits `ev-<12 hex>` (the contract's `new_id("ev")`); S0's spec writes `ev_<hex>`. Tier 1 accepts both (`^ev[-_][0-9a-f]{4,}$`) and never mints ids in its own format except through `verdict_common.ids.new_id("ev")`.

## Global Constraints

- Only `agent/llm.py` calls Claude. Tier 1 never imports `anthropic` and never shells out to `claude`.
- No write tools during investigation or Skeptic: `allowed_tools` contains only verdict-read tool names (`mcp__verdict-read__*` read tools listed explicitly, no wildcard).
- Agent code never reads `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/`, `faults/suite/`. Weight fitting (Task 7) lives in `eval/verdict_eval/` and is the only code that joins runs with labels.
- Every tool or model call that matters for eval writes a run-log line (`verdict_common.runlog.append_runlog`, or `GateLog.event`), with an `evidence_id`.
- Cluster-changing commands only through `scripts/with-cluster-lock`; context `kind-verdict` only. Never put fault names in a lock label or command line.
- Scoring formula exactly: `score(S) = w1·explained(S) + w2·supported(S) − w3·contradicted(S) + w4·obs_true(S) − w5·obs_false(S) − w6·(|S| − 1)`.
- At most 15 candidate causes; enumerate all sets of size 1, 2, 3 (≤ 15 + 105 + 455 = 575). No heuristics, no pruning.
- Predicted observation kinds (exact): `no_traffic{from,to,after}`, `error_rate_above{service,value,after}`, `latency_p95_above{service,ms,after}`, `restarts_rising{deployment}`, `endpoint_count{service,equals}`, `log_pattern{service,template_id}`, `object_field_equals{kind,name,path,value}`. Free text rejected.
- Invalid model JSON: one retry, then `ask_human`.
- Skeptic: at most one round per incident; a refutation drops the cause, reruns the search, logs `event: self_correction`.
- Decision: conformal set size 1 → `proceed`; 2–3 → `ask_human` with the set; empty / nothing plausible → `ask_human` with `unknown`.
- Tier 1 never applies a change. It returns a unified diff against `platform/manifests/` for the gate (S3).
- Defaults (S0 spec): `max_turns: {tier1_investigate: 12, skeptic: 4, fix: 6}`, `budget: {tier1_seconds: 420, tier1_list_usd: 1.50}`; wrap-up at 80%.
- Clock line in every Tier 1 prompt, e.g. `[clock] elapsed 212s / 420s · turns 7/12 · list-price $0.41 / $1.50 · last verify: none · at 80% of budget, return your cause set and ask_human`.
- Code style: frozen dataclasses / pydantic models, functions < 50 lines, files < 400 lines, ruff clean (line length 100).

## Review Focus

1. The model names a target that is not a known service or resource (typo, other namespace) → the cause explains nothing and still scores; no crash. Test in Task 3.
2. Prometheus or the API server is down or times out → that observation is `unknown`, never `false`, and the run continues. Test in Task 2.
3. The model cites evidence ids that are not in the evidence facts → ignored for scoring and counted in the run-log `extra.unknown_evidence_ids`. Test in Task 3.
4. The same `(cause_label, target)` comes from two hypotheses, or from a hypothesis and the Decide top-k → one candidate whose evidence and observations are merged. Test in Task 3.
5. More than 15 distinct candidates → deterministic cap: hypotheses in model order first, then Decide singles by score, ties by label/target. Test in Task 3.

---

## Revisions after the independent plan review (round 1, 2026-12-01)

Codex hit its usage limit (until 5:49 PM), so round 1 was a fresh Opus reviewer; Codex reviews the revised plan when it is back. Each finding was checked against the code first. These rules override anything below that disagrees.

- **R1 (critical) claude -p isolation.** Every Tier 1 call runs in a fresh empty temp cwd with `--tools ""` (no built-in tools), `--strict-mcp-config` + an MCP config holding only verdict-read, `--allowedTools` = the explicit read-tool list, `--disable-slash-commands`, `--no-session-persistence`, `--max-budget-usd` = remaining list-price budget, and a subprocess timeout = remaining seconds. `--bare` is not used (it refuses OAuth/Max). This belongs in S0's `run_claude`; the requirement was sent to the S0 session. Tier 1 passes `timeout_s`/`max_budget_usd`. A `live` test asks the model to read a sentinel file in the repo and asserts it can't (Task 8).
- **R2 verdict draft.** Until S0's v1.0: `cause` = bare label, the target goes in a claim, `score` = inclusion probability (0..1), evidence ids filtered to the schema's `^ev-[0-9a-f]{12}$`. A test validates a real draft against `contracts/verdict.schema.json`.
- **R3 observation checker.** The error-ratio numerator is `(sum(rate(err)) or vector(0))`, and a zero denominator (NaN) → unknown. Missing object → unknown. Missing path → false only if its parent path exists, else unknown. Deployment names in regexes have `.` escaped as `[.]`. The fixture is renamed to an opaque name.
- **R4 scoring (formula unchanged).** `obs_true/obs_false` are fractions of *decided* observations (unknown counts as neither, and is out of the denominator). An `error_rate_above`/`latency_p95_above` on a service that already has a firing alert restates the alert → treated as unknown. `log_pattern` is unknown until the template index exists. Candidate label `unknown` is never enumerated.
- **R5 minimal sets.** A set of size > 1 is *eligible* only if every member explains at least one alerting service that no other member explains (parsimonious cover). All sets are still enumerated and scored; ineligible ones are logged and not ranked. This stops a redundant symptom cause from riding along with the true one when evidence is sparse.
- **R6 relevance.** A cited fact counts toward `supported`/`contradicted` only if it has no service, or its service is the candidate's service or a caller of it (direct or transitive).
- **R7 decision source.** The conformal set alone decides: size 1 → proceed (or `no_action` if the label is `benign_noise`), 2–3 → ask_human, empty → ask_human/unknown. The fix targets the single conformal member. Coverage is reported as `uncalibrated` (run-log `extra.calibrated=false`) until Abhinav calibrates on Tier 1 inclusion probabilities from train runs (a request for him goes in the PR). Default weights: `w1=3.0, w2=1.0, w3=1.0, w4=1.0, w5=1.0, w6=0.25`, so a newly explained alert (3/n) beats the size penalty for n ≤ 11.
- **R8 graph.** It is pinned: `agent/tier1/service_graph.json` is generated from known-good manifests (`python -m agent.tier1.depgraph --write`), and a test checks it equals the graph built from the fixture manifests. The runtime loads the JSON, so a faulted ConfigMap commit can't remove the edge it broke. For a NetworkPolicy whose name isn't a service, `service_of` resolves the live object's `podSelector.matchLabels.app` through `Telemetry.get_object`.
- **R9 Decide.** `DecideScore(cause_label, target | None, score)`. Entries without a target are used only as the `decide_score` of hypothesis candidates with that label, never as candidates.
- **R10 Skeptic.** A refutation counts only if (a) the check's kind is in the per-label `REFUTERS` table (e.g. NetworkPolicy block: `no_traffic`, `object_field_equals` on the policy; selector mismatch: `endpoint_count`; OOM: `restarts_rising`, `object_field_equals`), (b) its subject is the cause's service, target object or a direct caller, and (c) the result is decided. If the post-correction top cause has no decided `true` observation, decision = ask_human. Test: an irrelevant check leaves the cause standing.
- **R11 injection and patch scope.** Facts are rendered inside a `<evidence>` block marked untrusted data, with control and zero-width characters stripped. `validate_patch` also requires: every touched file holds the target object (kind+name) in the current tree; `FixOutput.target_resource` == the cause target; no changes to `image`, `securityContext`, `privileged`, `serviceAccountName`, `hostNetwork`, or RBAC kinds.
- **R12 clock.** The clock line is rendered into each `claude -p` call's prompt (investigate, Skeptic, fix). Turns inside one call are bounded by `--max-turns`, the timeout and `--max-budget-usd`, since a headless call can't take a new header between its internal turns. The gate's `wrap_up` comes from `Tier1Clock` (time, turns *or* list-price).
- **R13.** Task 9 runs are `@pytest.mark.live` tests (`agent/tier1/tests/test_gate_live.py`) as well as recorded examples.

## File structure

```
agent/tier1/
  __init__.py
  model.py          # pydantic: Observation union, Hypothesis, InvestigationOutput, SkepticOutput, FixOutput; frozen dataclasses Candidate, ScoredSet, CauseSetResult
  taxonomy.py       # load causes.yaml -> labels + descriptions only
  depgraph.py       # service dependency graph from platform/manifests (env *_ADDR, REDIS_ADDR), target -> service
  evidence_facts.py # EvidenceFact; facts from evidence.json or derived from incident.json
  observe.py        # Telemetry Protocol, PromQL builders, check(obs) -> "true"|"false"|"unknown"; RecordedTelemetry; LiveTelemetry (mcp_read)
  cause_search.py   # candidates, enumerate sets, score formula, inclusion probabilities, decision
  conformal.py      # conformal_set hook (real or labelled stub)
  settings.py       # Tier1Settings: weights, budgets, max turns, stub threshold; reads agent/config.yaml `tier1:` if present
  clock.py          # Tier1Clock: ADD-07 Clock + list-price spend; render the spec's clock line
  llm_port.py       # LlmClient Protocol + LlmResult mirror (removed in Task 8 in favour of agent.llm)
  prompts/investigate.md, prompts/skeptic.md, prompts/fix.md
  prompts.py        # render prompts (taxonomy, graph, facts, clock)
  investigate.py    # Part A
  skeptic.py        # Part C
  fix.py            # Part D.1: patch proposal + diff path validation
  loop.py           # run_tier1(): A -> B -> C -> D, stop rules, never-declare guard, verdict draft
  tests/            # unit tests, fixtures/
eval/verdict_eval/tier1_fit.py   # Task 7: grid search on train runs (reads labels; eval-only)
docs/agent/tier1.md              # how it works, interfaces for Abhinav and S3
```

---

### Task 1: Types, taxonomy and dependency graph

**Files:** Create `agent/tier1/{__init__,model,taxonomy,depgraph}.py`, `agent/tier1/tests/test_model.py`, `test_depgraph.py`, `agent/tier1/tests/fixtures/causes.yaml` (copy of PR #18's file), `fixtures/manifests/` (copy of `platform/manifests/boutique/*.yaml`).

**Interfaces (produces):**
- `model.Observation` = pydantic discriminated union on `kind` over the 7 kinds; field names exactly as in the spec (`from` is aliased: field `from_`, alias `"from"`). `after` is an RFC 3339 string. `extra="forbid"`.
- `model.Hypothesis(cause_label: str, target_resource: str, supporting_evidence_ids: list[str], contradicting_evidence_ids: list[str], predicted_observations: list[Observation])`; `target_resource` pattern `^[A-Za-z]+/[a-z0-9-]+/[a-z0-9.-]+$` (Kind/namespace/name).
- `model.InvestigationOutput(hypotheses: list[Hypothesis])` (1..8 items); `model.investigation_json_schema() -> dict` (pydantic `model_json_schema`, refs inlined for `--json-schema`).
- `taxonomy.load_taxonomy(path: Path) -> tuple[CauseInfo, ...]`, `CauseInfo(label, description)`; `taxonomy.labels(...) -> frozenset[str]`.
- `depgraph.DepGraph.from_manifests(dir: Path) -> DepGraph`; `.calls(svc) -> frozenset[str]`; `.deps(svc) -> frozenset[str]` (transitive, excludes svc); `.services -> frozenset[str]`; `.service_of(target_resource: str) -> str | None` (Deployment/Service/Endpoints → name; NetworkPolicy → its `podSelector.matchLabels.app` if the manifest exists, else the name if it is a service; ConfigMap → `None` unless one Deployment consumes it); `.to_prompt() -> str`.

- [ ] Step 1: tests: `test_observation_rejects_free_text` (`{"kind":"note","text":"x"}` fails), `test_observation_kinds_roundtrip` (all 7 kinds parse and dump with `from` key), `test_hypothesis_unknown_label_rejected_by_validate_labels`, `test_graph_frontend_calls` (frontend calls ⊇ {productcatalogservice, currencyservice, cartservice, recommendationservice, shippingservice, checkoutservice, adservice}), `test_graph_transitive` (`"redis-cart" in g.deps("frontend")`), `test_service_of_networkpolicy` (`NetworkPolicy/boutique/productcatalogservice` → `productcatalogservice`), `test_service_of_unknown_is_none`.
- [ ] Step 2: run `uv run pytest agent/tier1/tests -q`, expect import failures.
- [ ] Step 3: implement. Address parsing: env names ending `_ADDR` with value `host:port` → host; ignore `COLLECTOR_SERVICE_ADDR` and hosts that are not boutique services (shoppingassistantservice is not deployed).
- [ ] Step 4: tests pass; `uv run ruff check agent/tier1`.
- [ ] Step 5: commit `feat(tier1): typed hypotheses, taxonomy and service graph`.

### Task 2: Predicted-observation checker

**Files:** Create `agent/tier1/observe.py`, `agent/tier1/tests/test_observe.py`, `fixtures/telemetry/*.json` (recorded answers).

**Interfaces:**
- `Verdict = Literal["true", "false", "unknown"]`.
- `class Telemetry(Protocol)`: `prom_instant(promql: str) -> list[dict] | float | None` (None = backend error), `get_object(kind: str, name: str, namespace: str) -> dict | None`, `now() -> datetime`.
- `observe.promql_for(obs, now) -> str | None` (None for kinds not answered by Prometheus).
- `observe.check(obs: Observation, t: Telemetry) -> CheckResult(verdict, detail: str, query: str | None)`.
- `observe.RecordedTelemetry(path: Path)`: replays `{promql: answer}` and `{"Kind/ns/name": object}` from JSON; unknown query → None.
- `observe.LiveTelemetry(prom: mcp_read.prom client, kube: mcp_read.kube client)`: wired in Task 8 (import guarded; unit tests never import mcp_read).

Queries (window = `now - after`, rounded up to whole seconds, min 60 s, max 6 h to respect verdict-read's guard; `after` in the future → `unknown`):
- `error_rate_above`: `sum(rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR",service_name="S"}[W])) / sum(rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER",service_name="S"}[W]))` > value. Services without spans (cartservice, shippingservice, adservice, redis-cart) use the caller-side client-span form from `DependencyErrorRate`.
- `latency_p95_above`: `histogram_quantile(0.95, sum by (le) (rate(traces_span_metrics_duration_milliseconds_bucket{span_kind="SPAN_KIND_SERVER",service_name="S"}[W])))` > ms.
- `no_traffic{from,to}`: `sum(rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_CLIENT",service_name="FROM",span_name=~"hipstershop[.]<Grpc>/.*",status_code!="STATUS_CODE_ERROR"}[W]))` == 0 → true; > 0 → false; `<Grpc>` from a fixed map (productcatalogservice → ProductCatalogService, …); `to` without a gRPC name (redis-cart) → unknown.
- `restarts_rising`: `sum(increase(kube_pod_container_status_restarts_total{namespace="boutique",pod=~"D-[a-z0-9]+-[a-z0-9]+"}[W]))` > 0, with W = 10 min (no `after`).
- `endpoint_count`: Prometheus ready-endpoint count as in `ServiceNoEndpoints`; absent series → 0.
- `object_field_equals`: `get_object` then dotted path with `[i]` and `[name=x]` list selectors; missing path → false; object missing → false; backend error → unknown. Values compared as strings after YAML scalar normalisation.
- `log_pattern`: unknown until Abhinav's template ids exist (documented; `detail="no log template index"`).
Empty vector for a ratio → unknown (no traffic, not a zero error rate).

- [ ] Step 1: tests, one per kind true/false from `fixtures/telemetry/cascade.json` (recorded from a train cascade incident: frontend error rate 0.31, productcatalogservice server error rate 0, frontend→productcatalog OK calls 0), plus `test_backend_down_is_unknown` (Telemetry returning None), `test_future_after_is_unknown`, `test_empty_ratio_is_unknown`, `test_object_path_list_selector` (`spec.template.spec.containers[name=server].resources.limits.memory`).
- [ ] Step 2: fail; Step 3: implement; Step 4: pass.
- [ ] Step 5: commit `feat(tier1): code-checked predicted observations`.

### Task 3: Exact cause search, conformal hook, settings

**Files:** Create `agent/tier1/{cause_search,conformal,settings,evidence_facts}.py`, tests `test_cause_search.py`, `test_conformal.py`.

**Interfaces:**
- `evidence_facts.EvidenceFact(evidence_id, text, service: str | None)`; `facts_from_incident(incident: dict, log: GateLog) -> list[EvidenceFact]` (alerts, not-ready pods, warning events; one run-log line each with a fresh `new_id("ev")`); `facts_from_evidence_json(doc: dict) -> list[EvidenceFact]` (Abhinav's format; tolerant: needs `evidence_id` + `text`).
- `cause_search.Candidate(cause_label, target, service: str | None, supporting: frozenset[str], contradicting: frozenset[str], checks: tuple[CheckResult, ...], decide_score: float | None, source: Literal["hypothesis","decide"])`.
- `cause_search.build_candidates(hypotheses, checks: dict[int, list[CheckResult]], decide: list[DecideScore], facts, graph, top_k: int, cap: int = 15) -> tuple[list[Candidate], list[str]]` (second item: dropped/ignored notes, incl. unknown evidence ids).
- `cause_search.score_set(S: tuple[Candidate, ...], alerting: frozenset[str], n_evidence: int, graph, w: Weights) -> SetScore(total, explained, supported, contradicted, obs_true, obs_false, size)`.
- `cause_search.search(candidates, alerting, n_evidence, graph, w, decide_weight) -> list[ScoredSet]` sorted by `final` desc, ties: smaller set, then labels.
- `cause_search.inclusion_probs(sets: list[ScoredSet], temperature: float) -> dict[CauseKey, float]` (softmax over `final`, summed per cause).
- `cause_search.decide(conformal: ConformalOut) -> CauseSetResult(decision, causes: tuple[ScoredCause, ...], coverage_level, stub: bool, best_set, evidence_ids)`.
- `conformal.conformal_set(probs: dict[CauseKey, float], coverage: float) -> ConformalOut(members, coverage_level, stub)`; real path `from evidence import conformal_set as real` (ImportError → stub: members = causes with prob ≥ `settings.stub_threshold` (0.30), at most 3).
- `settings.Weights(w1..w6)`, `settings.Tier1Settings` (weights default `w1=2.0, w2=1.0, w3=1.0, w4=1.0, w5=1.0, w6=0.5`, `decide_weight=0.5`, `temperature=0.25`, `top_k_decide=3`, `coverage=0.90`, turns/budget defaults from Global Constraints); `load_settings(config_path: Path | None) -> Tier1Settings` reads an optional `tier1:` section.

Definitions (exact):
- `final(S) = score(S) + decide_weight · mean(decide_score of c ∈ S, missing = 0)`.
- `explained(S)` = |{a ∈ alerting : ∃c ∈ S, c.service == a or c.service ∈ graph.deps(a)}| / |alerting|; alerting = `service` labels of firing alerts; `0.0` if alerting is empty.
- `supported/contradicted` = |∪ ids over S ∩ known fact ids| / n_evidence (0 if n_evidence == 0).
- `obs_true/obs_false` = counts over all checks of S / total checks of S (0 if none); `unknown` counts in the denominator only.
- Drop rule (the spec's "contradicted hypotheses are dropped"): a hypothesis candidate is removed before enumeration when `len(contradicting) > len(supporting)` and `obs_false > obs_true`. Logged as a note.
- Nothing plausible: the best set's `explained == 0` or the conformal set is empty → `ask_human`, cause `unknown`.

- [ ] Step 1: tests on synthetic graphs (`a→b→c`, plus `d→c`):
  - `test_upstream_beats_symptom`: alerts on a and d; candidates (wrong_env_value, a), (networkpolicy_blocks_dependency, c); best set == {c}; decision proceed.
  - `test_two_independent_faults_give_two_set`: alerts on a and x (x isolated), causes on c and x with support → best set size 2; decision ask_human; both in conformal set.
  - `test_contradicted_hypothesis_dropped`.
  - `test_enumerates_all_sets`: 15 candidates → 575 scored sets.
  - Review Focus 1, 3, 4, 5 tests (`test_unknown_target_explains_nothing`, `test_unknown_evidence_ids_ignored`, `test_duplicate_candidates_merged`, `test_cap_is_deterministic`).
  - `test_conformal_stub_labelled` (stub true, members ≤ 3) and `test_conformal_uses_real_when_importable` (monkeypatched module).
- [ ] Step 2: fail; Step 3: implement (itertools.combinations; pure functions); Step 4: pass.
- [ ] Step 5: commit `feat(tier1): exact cause-set search with conformal hook`.

### Task 4: Clock, LLM port, prompts and investigation (Part A)

**Files:** Create `agent/tier1/{clock,llm_port,prompts,investigate}.py`, `agent/tier1/prompts/{investigate,skeptic,fix}.md`, tests `test_clock.py`, `test_investigate.py`, `fixtures/llm/*.json`.

Use `prompt-design:prompt-design` for the three prompts: role, evidence format (`[ev-…] text`), the taxonomy, the graph, the required JSON, stop rules, the clock.

**Interfaces:**
- `llm_port.LlmResult` (S0 fields: `text, json, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, latency_ms, cost_usd_list_equiv, num_turns, session_id, ok, error`); `LlmClient.run_claude(prompt, system, allowed_tools, mcp_config, max_turns, json_schema=None, component: str = ...) -> LlmResult`; `ScriptedLlm(responses: list[LlmResult])` for tests (records calls).
- `clock.Tier1Clock(settings, now=time.monotonic)`: wraps `agent.stop_rules.clock.Clock`; `.spend(usd)`, `.tick_turns(n)`, `.line(last_verify) -> str` (exact format in Global Constraints; adds the wrap-up sentence only at ≥ 80% of time, turns or list-price), `.exhausted -> bool`, `.wrap_up -> bool`.
- `investigate.investigate(ctx: Tier1Context, llm: LlmClient, clock: Tier1Clock) -> InvestigationOutput | AskHuman(reason)`; `Tier1Context(incident, facts, taxonomy, graph, settings, run_id, incident_id, gatelog, mcp_config: Path | None, read_tools: tuple[str, ...])`.
- Validation: `InvestigationOutput.model_validate(result.json)`, then labels ∈ taxonomy and evidence ids format; on failure one retry with the validation error appended (≤ 500 chars), then `AskHuman("invalid_model_output")`. Each attempt is one model call (logged by the client) plus a `tier1.investigate` validation line.

- [ ] Step 1: tests: `test_clock_line_format` (fixed `now`, 212 s, 7/12 turns, $0.41 → exact string from Global Constraints), `test_clock_wrap_up_at_80pct_cost`, `test_investigate_valid_first_try`, `test_investigate_retry_then_ok`, `test_investigate_two_invalid_ask_human`, `test_investigate_only_read_tools` (allowed_tools ⊆ read tools, no `patch`/`apply`), `test_prompt_has_no_fix_class_or_ground_truth` (prompt text contains descriptions, not `fix_class`, and no `faults/` path), `test_clock_line_in_prompt`.
- [ ] Step 2: fail; Step 3: implement; Step 4: pass.
- [ ] Step 5: commit `feat(tier1): investigation prompt, clock and validated output`.

### Task 5: Skeptic (Part C)

**Files:** Create `agent/tier1/skeptic.py`, `tests/test_skeptic.py`.

**Interfaces:**
- `model.SkepticOutput(strongest_counter_evidence_ids: list[str], argument: str (≤ 600 chars), refuting_check: Observation, refutes_if: Literal["true","false"])`.
- `skeptic.challenge(ctx, llm, clock, cause: ScoredCause, telemetry: Telemetry) -> SkepticOutcome(refuted: bool, check: CheckResult | None, evidence_id: str)`. The check is run by `observe.check`; `unknown` never refutes. Invalid JSON → one retry → `refuted=False` with a note (the Skeptic failing must not change the answer).
- In `loop.py` (Task 6): when refuted, drop that candidate, rerun `search`, log `GateLog.event("tier1.skeptic", ..., extra={"event": "self_correction", "dropped": label/target, "new_top": ...})`; at most one round (`SkepticBudget` flag in the loop).

- [ ] Step 1: tests: `test_skeptic_refutes_changes_answer` (two candidates, top refuted by a recorded check → new top is the other; one self_correction line in the run log), `test_skeptic_unknown_does_not_refute`, `test_skeptic_invalid_output_keeps_answer`, `test_only_one_skeptic_round`.
- [ ] Step 2–4: fail, implement, pass. Step 5: commit `feat(tier1): Skeptic with code-run refuting check`.

### Task 6: Fix proposal and the Tier 1 loop with stop rules (Part D)

**Files:** Create `agent/tier1/{fix,loop}.py`, tests `test_fix.py`, `test_loop.py`; modify `agent/stop_rules/reasons.py` only to **add** codes if needed (never rename).

**Interfaces:**
- `model.FixOutput(patch: str, target_resource: str, rationale: str)`; `fix.propose(ctx, llm, clock, cause, runbook_hits: list[str]) -> FixProposal | AskHuman`; `fix.validate_patch(patch: str, manifests_root: Path) -> list[str]` (problems: a header path outside `platform/manifests/`, `..`, absolute paths, binary or rename/delete hunks, empty diff; `git apply --check` against a temp copy of the tree).
- `loop.run_tier1(ctx, llm, telemetry, *, apply_fn: Callable[[FixProposal], ApplyResult] | None, verify_fn: Callable[[str], dict] | None, runbook_hits=()) -> Tier1Outcome(verdict_draft: dict, result: CauseSetResult, fix: FixProposal | None, self_corrected: bool)`.
  - Order: clock → investigate → checks → search → conformal → (size 1) Skeptic → (still size 1) fix proposal.
  - Writes go only through `StopRuleGate.check("apply_fix", ...)` with `write_tools={"apply_fix"}`; refused → `GateLog.refusal` (component `gate`, reason code) and the loop stops.
  - After `apply_fn` returns applied: `gate.record_write()`, then block on `verify_fn(incident_id)` with no model call in between, then `gate.record_verify(VerifyRecord.from_result(...))`.
  - `fixed` only through `finalize_verdict` (ADD-07 rule 1); verify fail → `fix_applied_unverified` path is ADD-07's status; one change per verify cycle; a second write after a pass → `incident_resolved` refusal.
  - Exhausted clock at any phase boundary or a model/infra error → `escalation_verdict` with the current cause set (never-declare guard).
  - When `apply_fn` is None (pipeline owns apply, S3), the outcome carries the fix and the decision `proceed`; the stop rules for apply/verify are exposed as `Tier1WriteGuard` (thin wrapper over StopRuleGate + GateLog) for S3 to call.
- Verdict draft adapter `loop.to_verdict_draft(result, fix, incident_id) -> dict` in one function, matching the current `verdict.schema.json` (v0.1 `cause` field as `label@Kind/ns/name`) and switched to S0's v1.0 fields in Task 8.

- [ ] Step 1: tests (the ADD-07 list, through `run_tier1`): `test_fixed_only_after_verify_pass`, `test_freeze_after_success_refuses_second_write` (reason `incident_resolved`), `test_blocks_on_verify_no_model_turn_between` (ScriptedLlm call count unchanged across apply→verify), `test_one_change_per_verify_cycle`, `test_clock_in_every_prompt` (every recorded prompt contains `[clock]`), `test_wrap_up_returns_ask_human`, `test_budget_exhausted_escalates`, `test_every_refusal_logged_component_gate`, `test_patch_outside_manifests_rejected`, `test_full_happy_path_fake_llm` (cascade fixture → proceed → patch to NetworkPolicy → verify pass → status fixed), `test_two_fault_fixture_ask_human_size2`.
- [ ] Step 2–4: fail, implement, pass; `uv run pytest agent -q` all green (ADD-07's 73 tests too).
- [ ] Step 5: commit `feat(tier1): fix proposal and loop with stop rules`.

### Task 7: Fit the weights on train runs

Use `data:statistical-analysis`.

**Files:** Create `eval/verdict_eval/tier1_fit.py`, `eval/verdict_eval/tests/test_tier1_fit.py`.

**Interfaces:** `run_tier1` saves `tier1_search_input.json` in the run dir (candidates with checks, alerting services, n_evidence; no labels). `tier1_fit.load_examples(runs: list[Path], labels: dict[run_id, set[CauseKey]]) -> list[Example]` (labels from the eval records of **train** runs only; refuses a run whose variant split isn't `train`). `tier1_fit.grid_search(examples, grid) -> FitResult(weights, top1_acc, mean_set_size, n)`; objective: top-1 cause accuracy (best set contains a true cause and, for single-fault runs, equals it), tie-break smaller mean set size, then lexicographic weights. Grid: w1 ∈ {1,2,3}, w2..w5 ∈ {0, 0.5, 1, 2}, w6 ∈ {0.25, 0.5, 1}. `python -m verdict_eval.tier1_fit --runs <dir> --write agent/config.yaml` writes `tier1.weights` + `tier1.fit: {n, top1_acc, date}`.

- [ ] Step 1: tests: synthetic examples where only w1 > w2 recovers truth → fit finds it; `test_refuses_heldout_runs`; `test_writes_config_section` (other keys preserved).
- [ ] Step 2–4. Step 5: commit `feat(eval): fit Tier 1 search weights on train runs`.
- [ ] Step 6 (after Task 9 runs exist): run the fit on all train Tier 1 runs, report n and accuracy honestly (small n is a stated limitation), commit the frozen weights before the pre-registration commit.

### Task 8: Rebase onto S0 and wire into the pipeline

- [ ] Step 1: when `origin/anish/agent-core` exists: `git rebase` (or merge) it in; resolve `agent/__init__.py` and `pyproject.toml`.
- [ ] Step 2: replace `llm_port` with `agent.llm` (keep `ScriptedLlm` only if S0's `FakeLlm` lacks call recording); move `Tier1Settings` defaults into `agent/config.yaml` `tier1:`; switch `to_verdict_draft` to the v1.0 verdict fields.
- [ ] Step 3: replace the pipeline's Tier 1 stub with `run_tier1`; `LiveTelemetry` from `mcp_read`; facts from `agent.evidence`.
- [ ] Step 4: `uv run pytest -q` green; `uv run ruff check .`; commit `feat(tier1): wire into the agent pipeline`.

### Task 9: Live gate and examples

Serial, under `scripts/with-cluster-lock`, on a scratch integration worktree that merges `anish/tier1` with PRs #11, #12, #18 (never pushed).

- [ ] Step 1: NetworkPolicy cascade train variant, 3 runs; record per run: cause set, decision, right/wrong, tokens, list-price $, Skeptic outcome. Gate: right in ≥ 2/3.
- [ ] Step 2: the two-fault train variant: expect a 2-cause set and `ask_human`.
- [ ] Step 3: save each run (verdict, run log, tier1_search_input) to `docs/examples/tier1-<n>/` with fault names scrubbed from paths.
- [ ] Step 4: `docs/agent/tier1.md` (flow, scoring, interfaces Abhinav and S3 need); commit.

### Task 10: Reviews and PR

- [ ] `zizi-skills:adversarial-review` on the scoring (can a symptom-level cause outrank the upstream one?), `superpowers:requesting-code-review`, `codex-review:code`; fix confirmed findings (`superpowers:receiving-code-review`).
- [ ] Push `anish/tier1`, open a PR into `main` noting it contains PR #16 until that merges.
