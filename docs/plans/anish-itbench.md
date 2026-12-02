# ITBench-AA external test (ADD-10) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Score Verdict and the plain-Claude baseline on the 40 public ITBench-AA SRE snapshots, offline, with the benchmark's own metric (average precision at full recall).

**Architecture:** Each snapshot (TSV/JSON files) is indexed once into SQLite. Offline backends implement the same reader interfaces `mcp_read.tools.Backends` expects (kube, prom, jaeger, git), so the unchanged `mcp_read.server.build_server` serves the same 11 verdict-read tools from snapshot data, with the clock frozen at the snapshot's end. An adapter builds an `incident.json`-shaped object from the snapshot. A deterministic scorer reads the ground truth from a separate folder the tools never see.

**Tech Stack:** Python 3.12 (uv), stdlib `sqlite3`/`csv`, `pyyaml`, `jsonschema`, `mcp` (FastMCP, via PR #12), pytest.

**Spec:** `~/Downloads/10-itbench-external-test.md` (ADD-10). Decision 2026-12-01 (Anish): offline prep only now; the Verdict and baseline runs (Task 10) wait for the Dec 4 gate and for Sid's agent.

## Global Constraints

- Dataset `ArtificialAnalysis/ITBench-AA`, config `sre`, revision `76df38a82288f75ba9e41dc8c515033332497473`, license CC-BY-4.0 (cite IBM's ITBench paper). Upstream `itbench-hub/ITBench` is Apache-2.0.
- Data lives in `data/itbench/<rev>/snapshots/sre/Scenario-N/` (gitignored). Ground truth (`ground_truth.yaml`, `sre/data.jsonl`) lives only in `data/itbench/<rev>/ground_truth/`. No tool, index, adapter or server code imports `verdict_eval.itbench.gt` or opens anything under `ground_truth/`.
- Metric (Artificial Analysis / HF blog): per repeat, score = TP/(TP+FP) if every ground-truth root cause is found, else 0. Headline = mean over tasks × 3 repeats. Root causes are `groups` with `root_cause: true`; an entity matching any group in the same `aliases` list counts; each alias list counts once for recall (IBM `itbench_evaluations/prompts/entity_correctness.py`).
- Entity format: `namespace/Kind/name` (IBM SRE agent prompt). Agent output: `{"entities":[{"name","contributing_factor",...}]}`; only `contributing_factor: true` entities are scored.
- Published scores used LLM-normalized matching and the Stirrup harness (shell over the snapshot, 100-turn cap). Ours is deterministic regex matching through verdict-read tools: context only, never "we beat model X".
- Incident and agent-facing ids are opaque (`new_id("inc")`); the `inc-… → Scenario-N` map is written only to the run directory, never shown to an agent.
- Every tool call writes a run-log line (already done by `mcp_read.calllog.logged_call`). Model runs use a `MAX_USD` guard.
- No tuning on these tasks: the system is frozen before the first scored run; any change after looking means rerun everything and say so.

## Review Focus

- A scenario directory that also contains `ground_truth.yaml` (someone copies the raw download): the index and tools must still refuse to read it. → canary leak test in Task 7.
- Ground truth in the other YAML shape (`apiVersion: itbench.io/v1`, `kind: GroundTruth`, fields under `spec:`): must load identically. → Task 2 test `test_loads_wrapped_spec_shape`.
- Huge files (450 MB traces, multi-line quoted `status_message`): indexing must stream, not load into memory, and keep multi-line fields intact. → Task 5 test `test_multiline_quoted_field`.
- Agent asks for a PromQL form the offline engine can't evaluate (e.g. `rate(...)`, `histogram_quantile`): a clear error naming the supported subset, not a wrong number. → Task 6 test `test_unsupported_promql_is_explained`.
- Agent output with duplicate entities, malformed names, or no `contributing_factor: true`: duplicates count once, malformed names are false positives, empty scores 0. → Task 3 tests.

---

### Task 1: License, data download and dataset notes

**Files:**
- Modify: `.gitignore` (add `data/itbench/`)
- Create: `docs/eval/itbench.md`

- [ ] **Step 1:** Download answers and snapshots into separate folders:
  `uvx --from huggingface_hub hf download ArtificialAnalysis/ITBench-AA --repo-type dataset --revision <rev> --include "sre/*/ground_truth.yaml" --include "sre/data.jsonl" --local-dir data/itbench/<rev>/ground_truth`, then the same with `--include "sre/*" --exclude "*/ground_truth.yaml" --exclude "sre/data.jsonl" --local-dir data/itbench/<rev>/snapshots`.
- [ ] **Step 2:** Verify: 40 `ground_truth.yaml` files; 40 scenario dirs under snapshots; `find data/itbench/<rev>/snapshots -name 'ground_truth*'` prints nothing; total size printed.
- [ ] **Step 3:** Write `docs/eval/itbench.md`: revision hash, license and citation, source URLs, file layout and columns per file, the answer separation, the metric definition with sources, and the comparability caveat.
- [ ] **Step 4:** Commit `docs: ITBench-AA license, revision and layout`.

### Task 2: Ground-truth loader

**Files:**
- Create: `eval/verdict_eval/itbench/__init__.py`, `eval/verdict_eval/itbench/gt.py`
- Test: `eval/verdict_eval/tests/test_itbench_gt.py`

**Interfaces:**
- Produces: `Group(id: str, kind: str, namespace: str | None, filters: tuple[str, ...], root_cause: bool)` (frozen dataclass); `GroundTruth(scenario: str, groups: dict[str, Group], root_cause_units: tuple[frozenset[str], ...])` where each unit is the set of group ids in one alias component that contains at least one root-cause group; `load_ground_truth(path: Path, scenario: str) -> GroundTruth`; `load_all(gt_dir: Path) -> dict[str, GroundTruth]` (keyed `Scenario-N`).

- [ ] **Step 1: Failing tests** (inline YAML fixtures, no real data):
  - `test_root_cause_unit_includes_aliases`: groups A(root), B, C; aliases `[[A,B]]` → `root_cause_units == (frozenset({"A","B"}),)`.
  - `test_two_root_causes_in_one_alias_list_count_once`: A(root), B(root), aliases `[[A,B]]` → one unit.
  - `test_unaliased_root_causes_are_separate_units`: A(root), B(root), no aliases → two units.
  - `test_loads_wrapped_spec_shape`: same content under `apiVersion/kind: GroundTruth/spec:` loads equal to the flat shape.
  - `test_missing_groups_raises`: no `groups` → `ValueError`.
- [ ] **Step 2:** Run `uv run pytest eval/verdict_eval/tests/test_itbench_gt.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement; alias components by union-find over `aliases` lists.
- [ ] **Step 4:** Run → PASS. Also `load_all` on the real download → 40 entries, each with ≥1 unit (print the count, not the content).
- [ ] **Step 5:** Commit `feat(itbench): ground-truth loader`.

### Task 3: Scorer and aggregate with intervals

**Files:**
- Create: `eval/verdict_eval/itbench/scorer.py`
- Test: `eval/verdict_eval/tests/test_itbench_scorer.py`

**Interfaces:**
- Consumes: `GroundTruth`, `Group` (Task 2).
- Produces: `Entity(namespace: str, kind: str, name: str)`; `parse_entity(text: str) -> Entity | None`; `predicted_entities(agent_output: dict) -> list[str]` (contributing_factor true, de-duplicated, order kept); `RepeatScore(scenario, repeat, precision, recall, score, tp, fp, matched_units, unmatched)`; `score_repeat(gt: GroundTruth, agent_output: dict, repeat: int, lenient: bool = False) -> RepeatScore`; `aggregate(scores: list[RepeatScore], n_boot: int = 10_000, seed: int = 0) -> dict` with `mean`, `ci95` (task-level cluster bootstrap: resample tasks, keep their repeats), `n_tasks`, `n_repeats`, `per_task`.
- Matching: kind compared case-insensitively; namespace must equal the group's when the group has one; name must `re.fullmatch` one of the group's filters. `lenient=True` (sensitivity only): kinds Pod/Deployment/ReplicaSet/StatefulSet/DaemonSet/Service are interchangeable and filters use `re.match`.

- [ ] **Step 1: Failing tests** (hand-made GT from Task 2 helpers):
  - `test_all_found_score_is_precision`: units {A},{B}; predicted matches A, B, plus one stray → score 2/3, recall 1.
  - `test_missing_one_root_cause_scores_zero`: predicted matches only A of {A},{B} → score 0.0, precision 1.0.
  - `test_alias_match_counts`: unit {A,B}, predicted matches B only → score 1.0.
  - `test_two_entities_same_unit_both_tp`: predicted matches A and alias B of the same unit → tp 2, fp 0, score 1.0.
  - `test_duplicates_count_once`, `test_malformed_name_is_false_positive`, `test_no_contributing_factor_scores_zero`, `test_contributing_false_ignored`.
  - `test_kind_mismatch_strict_vs_lenient`: GT Pod `load-generator-.*`; predicted `otel-demo/Deployment/load-generator` → strict 0, lenient 1.
  - `test_aggregate_mean_and_ci`: 2 tasks × 3 repeats with known scores → exact mean; CI contains mean and is within [0,1]; same seed → same CI.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(itbench): precision-at-full-recall scorer with bootstrap intervals`.

### Task 4: Bring in verdict-read (PR #12) and a settable clock

**Files:**
- Merge: `origin/anish/incident` into `anish/itbench` (resolve conflicts keeping both sides; PR description says it depends on #12).
- Modify: `mcp_read/timeutil.py` (add `frozen_clock`), `mcp_read/jaeger.py` (`now_s()` → `now_utc().timestamp()`)
- Test: `mcp_read/tests/test_timeutil_clock.py`

**Interfaces:**
- Produces: `frozen_clock(at: datetime) -> ContextManager[None]`; inside it `timeutil.now_utc()` and `jaeger.now_s()` return `at`; outside, real time.

- [ ] **Step 1:** Merge; run `uv run pytest mcp_read -q` → green (baseline).
- [ ] **Step 2: Failing test** `test_frozen_clock_overrides_now_and_restores` (asserts both functions inside and outside the block, including after an exception).
- [ ] **Step 3:** Implement with a module-level override that `now_utc()` consults (tools import the function by name, so the override must live inside it).
- [ ] **Step 4:** `uv run pytest mcp_read -q` → all green.
- [ ] **Step 5:** Commit `feat(mcp_read): frozen_clock for offline replays`.

### Task 5: Snapshot index

**Files:**
- Create: `eval/verdict_eval/itbench/snapshot.py`
- Test: `eval/verdict_eval/tests/test_itbench_snapshot.py`, fixture builder `eval/verdict_eval/tests/itbench_fixtures.py` (writes a tiny scenario dir with every file type, including a `ground_truth.yaml` holding a canary string)

**Interfaces:**
- Produces: `Snapshot` with `Snapshot.open(scenario_dir: Path, cache_dir: Path) -> Snapshot` (builds `<cache_dir>/<sha of dir path>.sqlite` once, reuses it); attributes `start: datetime`, `end: datetime` (first/last alert file time), `namespace: str` (`otel-demo`); `query(sql: str, params: tuple) -> list[sqlite3.Row]` for the backends. Tables: `objects(ts, kind, namespace, name, body)`, `events(...)` (all TSV columns), `logs(...)`, `spans(...)`, `metrics(metric_name, ts, value, labels_json)`, `alerts(ts, body)`.
- Only these inputs are read: `alerts/*.json`, `k8s_objects_raw.tsv`, `k8s_events_raw.tsv`, `otel_logs_raw.tsv`, `otel_traces_raw.tsv`, `metrics/*.tsv`. Any other file is ignored; a path whose name starts with `ground_truth` raises `PermissionError` if passed explicitly.

- [ ] **Step 1: Failing tests:** `test_indexes_every_table`, `test_window_from_alert_filenames`, `test_multiline_quoted_field`, `test_index_reused_second_open`, `test_ground_truth_file_never_indexed` (canary absent from every table), `test_metric_labels_from_extra_columns` (pod/service files have different columns).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement with streaming `csv.reader(delimiter="\t")`, raised `csv.field_size_limit`, batch inserts, indexes on (kind,namespace,name), (service_name,ts), (k8s_pod_name,ts), (metric_name).
- [ ] **Step 4:** Run → PASS; then index the largest real scenario (Scenario-91 or -16) and print time and DB size.
- [ ] **Step 5:** Commit `feat(itbench): streaming snapshot index`.

### Task 6: Offline Kubernetes and Prometheus backends

**Files:**
- Create: `eval/verdict_eval/itbench/offline_kube.py`, `eval/verdict_eval/itbench/offline_prom.py`
- Test: `eval/verdict_eval/tests/test_itbench_offline_kube.py`, `eval/verdict_eval/tests/test_itbench_offline_prom.py`

**Interfaces:**
- Consumes: `Snapshot` (Task 5).
- Produces: `SnapshotKube(snap)` with `list_objects(kind, namespace)`, `get_object(kind, name, namespace)`, `pod_logs(namespace, pod, container, since_s, tail, previous, limit_bytes)` — same signatures as `mcp_read.kube.KubeReader`. Latest version of each object wins. `Event` kind is built from `events` rows into the Event API shape `mcp_read.kube.normalize_events` reads. `previous=True` → `RuntimeError("previous container logs are not in ITBench snapshots")`. Unknown object → `LookupError`.
- Produces: `SnapshotProm(snap)` with `range_query(promql, minutes, step_s, end)` and `instant_query(promql, at)` returning Prometheus API `data` dicts (`resultType` matrix/vector) so `summarize_range`/`summarize_instant` work unchanged. Supported PromQL: a selector `name{l="v", l!="v", l=~"re", l!~"re"}` optionally wrapped once in `sum|avg|min|max|count [by|without (labels)] (...)`. Anything else → `ValueError` naming the supported subset. Unknown metric → `ValueError` with up to 10 closest names (`difflib`). Values are bucketed to `step_s` (last sample per bucket).

- [ ] **Step 1: Failing tests** (fixture snapshot): kube — `test_list_pods_latest_version`, `test_get_object_not_found`, `test_events_shape_feeds_normalize_events`, `test_pod_logs_tail_and_since`, `test_previous_logs_explained`, `test_list_pods_tool_output_through_mcp_tools` (calls `mcp_read.tools.list_pods` under `frozen_clock(snap.end)`). prom — `test_selector_equality_and_regex`, `test_sum_by`, `test_range_buckets_to_step`, `test_instant_takes_last_sample_before_at`, `test_unsupported_promql_is_explained`, `test_unknown_metric_suggests_names`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(itbench): offline kube and prom backends`.

### Task 7: Offline Jaeger, no-Git, and the offline verdict-read server

**Files:**
- Create: `eval/verdict_eval/itbench/offline_jaeger.py`, `eval/verdict_eval/itbench/offline_server.py`
- Test: `eval/verdict_eval/tests/test_itbench_offline_server.py`

**Interfaces:**
- Produces: `SnapshotJaeger(snap)` with `services()`, `search(service, start_s, end_s, limit, errors_only)`, `trace(trace_id)`, `callers(service, end_s, lookback_s)` returning the legacy Jaeger trace shape (`traceID`, `spans[spanID, operationName, references, startTime µs, duration µs, tags, processID]`, `processes`) that `mcp_read.jaeger.trace_summary`/`span_tree` read; error = `status_code == "Error"`. `NoGit` whose methods raise `RuntimeError("no GitOps history in ITBench snapshots")`.
- Produces: `offline_backends(snap) -> mcp_read.tools.Backends` (`default_namespace=snap.namespace`); `build_offline_server(snap) -> FastMCP` = unchanged `mcp_read.server.build_server(offline_backends(snap))`; `serve(snap)` runs stdio inside `frozen_clock(snap.end)`.

- [ ] **Step 1: Failing tests:** `test_same_tool_names_as_live_server` (set equality with `build_server` on fakes), `test_jaeger_search_errors_only`, `test_jaeger_trace_tree`, `test_git_tools_say_unavailable`, `test_every_tool_never_leaks_ground_truth` (call all 11 tools with plausible args on the fixture whose `ground_truth.yaml` holds a canary; assert canary absent from every output), `test_tool_modules_do_not_import_gt` (AST scan of `snapshot.py`, `offline_*.py`, `adapter.py`: no import of `verdict_eval.itbench.gt`, no string `ground_truth/`).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS; then call each tool once on real Scenario-3 and save outputs to the scratchpad for a human read (not committed).
- [ ] **Step 5:** Commit `feat(itbench): offline verdict-read server over snapshots`.

### Task 8: Adapter (snapshot → incident.json) and output mapping

**Files:**
- Create: `eval/verdict_eval/itbench/adapter.py`
- Create: `docs/platform/requests.md` entry for Sid (entity-form causes in ITBench mode)
- Test: `eval/verdict_eval/tests/test_itbench_adapter.py`

**Interfaces:**
- Consumes: `Snapshot`, offline kube backend; `contracts/incident.schema.json`.
- Produces: `build_incident(snap, incident_id: str) -> dict` (firing alerts in the window, normalized the way P4's incident builder does; pods from objects; events; log and trace pointers; `recent_commits: []`; `cluster` marked as not kind-verdict). `schema_gaps(incident) -> list[str]` = jsonschema error paths; the known gaps are exactly `cluster.context` and `cluster.manifests_head` (no cluster, no Git). `verdict_to_agent_output(verdict: dict) -> dict` maps `cause_set[].cause` written as `namespace/Kind/name` or `<label>@namespace/Kind/name` to IBM `entities` with `contributing_factor: true`; other causes become entries with the raw string (scored as false positives) and are listed under `unmapped`.

- [ ] **Step 1: Failing tests:** `test_incident_schema_gaps_are_only_known_ones`, `test_incident_alerts_nonempty_and_in_window`, `test_incident_has_no_scenario_name` (the `Scenario-N` string never appears), `test_verdict_entity_causes_map`, `test_verdict_label_only_cause_is_unmapped`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; reuse `incident/` (P4) alert/pod normalizers where they take plain dicts.
- [ ] **Step 4:** Run → PASS; build incidents for all 40 scenarios, report schema gaps per scenario.
- [ ] **Step 5:** Commit `feat(itbench): incident adapter and verdict output mapping`; add the request for Sid.

### Task 9: CLI and dry-run scoring

**Files:**
- Create: `eval/verdict_eval/itbench/__main__.py`
- Test: `eval/verdict_eval/tests/test_itbench_cli.py`

**Interfaces:**
- Produces: `python -m verdict_eval.itbench prepare [--scenarios ...]` (index), `serve --scenario Scenario-N` (stdio MCP), `incident --scenario Scenario-N --out PATH`, `score --outputs DIR [--lenient]` (DIR layout = IBM's `<scenario>/<repeat>/agent_output.json`; prints JSON from `aggregate`).

- [ ] **Step 1: Failing tests:** `test_score_cli_on_hand_made_outputs` (perfect, partial and empty outputs for 2 fixture scenarios → expected mean), `test_prepare_indexes_fixture`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** Sanity on real data: score an all-empty output set → mean 0.0 for 40 tasks; commit `feat(itbench): CLI`.

### Task 10 (deferred until the Dec 4 gate is green and Sid's agent exists): runs and report

- Baseline: add an ITBench mode to `verdict_eval.baseline` (PR #6) that gets the offline promql/jaeger functions and an offline `kubectl get/describe/logs/events` emulation backed by `SnapshotKube`, the IBM output format, same model/budget as Verdict Tier 1.
- Verdict: run Sid's agent against `serve`, with causes in entity form (request filed in Task 8).
- 3 repeats each on all 40 tasks (or a stated random subset of 10–20 with a fixed seed), `MAX_USD` guard on, run-log lines for every model and tool call.
- `results/itbench.md`: scores with 95% task-bootstrap intervals (strict; lenient as sensitivity), cost per task, cause-set sizes, coverage (true set inside our cause set), every per-task result including misses, the tier used, the comparability caveat, and a contamination note (the dataset is public since May 2026).
- Validate with `data:validate-data` before anything goes to the team.
