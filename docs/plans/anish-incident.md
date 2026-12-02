# P4 incident builder + verdict-read MCP — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Alertmanager alerts automatically become validated `runs/<incident_id>/incident.json` files (subscribers notified), and a read-only MCP server `verdict-read` gives the agent 11 capped, logged, leak-safe investigation tools.

**Architecture:** One read-only data layer (`mcp_read/kube.py`, `prom.py`, `jaeger.py`, `gitread.py`) is used both by the MCP tools (`mcp_read/tools.py` → `server.py`) and by the incident builder (`incident/builder.py`), so the agent, the builder and P5's baseline wrappers see the same data. Every backend takes an injectable GET-only HTTP session, so tests replay recorded responses through the real code paths.

**Tech Stack:** Python 3.12 via uv, FastAPI + uvicorn, `mcp>=1.20,<2` (FastMCP), requests, kubernetes (kubeconfig loading only), PyYAML, jsonschema, pytest.

**Spec:** `docs/specs/P4-incident-and-mcp-read.md` (copied from the approved prompt). Shared context: P0 (`contracts/`, `verdict_common/`), P1 (cluster, ports), P2 (`faults.inject/clear`), P3 (`.secrets/reader.kubeconfig`).

## Global Constraints
- Branch `anish/incident`; PR into `main` with `gh pr create`; never merge it.
- P0 (`anish/setup`) owns `CLAUDE.md`, `contracts/`, `verdict_common/`, `scripts/with-cluster-lock`, `pyproject.toml`: **don't commit our own copies.** Local untracked copies exist only to run tests; delete them, then `git fetch && git merge origin/anish/setup` once it's pushed.
- Receiver: `uvicorn incident.app:app --port 9095`; `POST /alerts`, `GET /healthz`, `GET /incidents`.
- Settle window default 30s (env `INCIDENT_SETTLE_S`); later alerts for the group within 10 min → `runs/<id>/updates.jsonl`.
- Window: `start` = earliest alert `startsAt` − 5 min, `end` = build time. Commits: window start − 1 h → now.
- Traces: per affected service and its direct callers, ≤20 error traces + 5 slowest.
- Log pointers only, never log text. Never read `faults/`, `.secrets/`, ground truth.
- `INCIDENT_SUBSCRIBERS` (comma-separated URLs), POST `{incident_id, path}`, fire-and-forget, short timeout; also append to `runs/incidents.jsonl`.
- Run-log: builder → component `platform`, tool `incident_build`; MCP → component `mcp_read`, fresh `evidence_id` returned in output. `RUN_ID`/`INCIDENT_ID` from env, else `"adhoc"`.
- MCP: server name `verdict-read`, stdio (+ `--http`), only `.secrets/reader.kubeconfig`, refuse to start if missing or if `can-i` allows any delete. Output cap ~8,000 chars (env `VERDICT_READ_MAX_CHARS`). Git denylist: `faults/`, `.secrets/`, `verdict_eval/`, `data/`, `runs/`, `results/`, gitignored. PromQL: ≤6 h, no `__name__` regex, 10 s timeout. Secrets refused. No write calls anywhere.
- Ports (P1): Prometheus `localhost:9090`, Alertmanager `9093`, Jaeger `16686`; kube context `kind-verdict`; namespace `boutique`.

## Review Focus
1. Alertmanager re-sends the whole group every `group_interval` and again at `repeat_interval` (30 m): re-sends must never create a second incident → Task 4 `test_resend_after_update_window_is_duplicate`.
2. A backend (Kubernetes, Jaeger, Git) is down during a build: the incident is still written, valid, with empty sections; errors go to `build.json` and the log → Task 5 `test_build_survives_backend_failures`.
3. Revision/path tricks against Git tools: `HEAD:faults/x`, `platform/../faults/x`, `:/faults`, `FAULTS/x` → Task 2 `test_git_denylist_tricks`.
4. `INCIDENT_ID`/`RUN_ID` env values with path characters must not move the run log outside `runs/` → Task 2 `test_runlog_path_rejects_traversal`.
5. An alert without a `namespace` label → affected namespace falls back to `boutique` → Task 5 `test_alert_without_namespace_uses_default`.

---

### Task 1: Test fakes and data-layer tests (`kube`, `prom`, `jaeger`, `gitread`)

Code already written before this plan (`mcp_read/{timeutil,kube,prom,jaeger,gitread}.py`); this task pins it with tests and fixes what they expose.

**Files:**
- Create: `tests/conftest.py` (skip `live` unless `RUN_LIVE=1`), `tests/fakes.py`, `tests/fixtures/k8s/*.json`, `tests/mcp_read/test_kube.py`, `test_prom.py`, `test_jaeger.py`, `test_gitread.py`

**Interfaces:**
- Produces: `tests.fakes.FakeHttp(routes: dict[str, Any])` with `.get(url, params=None, timeout=None)` matching on URL path (longest-prefix) and recording calls; `FakeResponse(status_code, json_body|text)`; `make_backends(tmp_path) -> Backends` (fake kube/prom/jaeger + temp git repo); pytest fixture `git_repo` (commits: decoy manifests change, a "realistic" memory-limit change, a commit touching only `faults/`, a mixed commit).
- Fixture cluster: namespace `boutique` with `cartservice` pod OOMKilled (`restartCount: 3`, `lastState.terminated.reason: OOMKilled`, `limits.memory: 64Mi`), healthy `frontend`, `checkoutservice` Pending; ReplicaSets → Deployments; events incl. duplicates.

- [ ] Step 1: tests — `test_pod_owner_walks_replicaset_to_deployment`, `test_terminated_message_dropped`, `test_normalize_events_dedups_and_sorts`, `test_resource_path_rejects_bad_names` (`../secrets`), `test_guard_rejects` (`{__name__=~".+"}`, `rate(x[7h])`, `{job=~".*"}`, minutes=361), `test_guard_accepts_normal`, `test_range_step_raised_to_point_cap`, `test_trace_summary_and_tree`, `test_callers_fallback_static`, `test_git_log_withholds_mixed_message`, `test_git_show_only_denied_is_none`, `test_git_show_rejects_rev_path_syntax`.
- [ ] Step 2: run `uv run pytest tests/mcp_read -q` → expect failures only where code is wrong; fix code (not tests).
- [ ] Step 3: commit `test: pin read-only data layer with recorded fixtures`.

### Task 2: MCP tools, safety and call logging

**Files:** Test: `tests/mcp_read/test_tools.py`, `tests/mcp_read/test_safety.py`. Modify as needed: `mcp_read/tools.py`, `calllog.py`, `server.py`.

**Interfaces:**
- Consumes: Task 1 fakes. `mcp_read.tools.<tool>(b: Backends, ...) -> str`; `mcp_read.server.build_server(b) -> FastMCP`; `self_check(kubeconfig: Path, runner) -> None` raising `UnsafeConfiguration`; `calllog.logged_call(tool, args, hint, fn, expected) -> str` (first line `evidence_id: ev-<12 hex>`).

- [ ] Step 1: tests — one per tool on fixtures (e.g. `list_pods` shows `cartservice … OOMKilled`/`CrashLoopBackOff`, restarts 3; `get_resource` strips `managedFields`/`uid`/`resourceVersion`/last-applied; `git_diff_live` reports `- 128Mi / + 64Mi` drift and "no drift" when equal); `test_truncation_notice` (output ≤ cap, notice says how to narrow); `test_secret_refused` (`Secret`, `secrets`, `get_resource('secret', …)` and `git_diff_live`); `test_git_denylist_tricks`; `test_promql_guard_via_tool`; `test_every_call_logged_with_evidence_id` (runlog line validates, evidence id equals output's); `test_runlog_path_rejects_traversal` (`INCIDENT_ID=../../x` → `runs/adhoc/`); `test_self_check_refuses_missing_kubeconfig`, `test_self_check_refuses_when_can_delete`, `test_self_check_passes_all_no`; `test_no_write_calls_in_source` (grep `mcp_read/` and `incident/` collectors for `.post(`/`.patch(`/`.put(`/`.delete(`/`create_namespaced`/`patch_namespaced`/`delete_namespaced`; `incident/notify.py` is the one allowed `.post`, to subscribers, never to the cluster).
- [ ] Step 2: run, fix, re-run `uv run pytest tests/mcp_read -q` → PASS.
- [ ] Step 3: commit `feat(mcp_read): verdict-read tools with caps, denylist and evidence ids`.

### Task 3: MCP protocol test over stdio + registration

**Files:** Create `tests/mcp_read/fake_server.py` (builds `build_server(make_backends(...))`, `run("stdio")`), `tests/mcp_read/test_protocol.py`, `.mcp.json`.

- [ ] Step 1: test `test_stdio_lists_and_calls_every_tool`: `stdio_client(StdioServerParameters(command=sys.executable, args=[fake_server.py, repo]))` + `ClientSession`; `list_tools()` names == the 11 spec names; `call_tool` each with valid args → text starts with `evidence_id: ev-`, `isError` false.
- [ ] Step 2: `.mcp.json`: `{"mcpServers": {"verdict-read": {"command": "uv", "args": ["run", "python", "-m", "mcp_read"]}}}` (no env secrets).
- [ ] Step 3: run → PASS; commit `test(mcp_read): stdio protocol round-trip; register in .mcp.json`.

### Task 4: Grouping and lifecycle tests

**Files:** Test `tests/incident/test_grouping.py`; modify `incident/grouping.py` if tests expose bugs.

**Interfaces:** `normalize_alert(raw) -> dict`; `assign(alert, registry=None, now=None) -> str`; `set_strategy(GroupingStrategy)`; `IncidentTracker(settle_s).ingest(payload, now) -> list[Change]`, `.due(now) -> list[IncidentState]`, `.snapshot_alerts(state)`, `.mark(state, status, path, error)`, `.views()`.

- [ ] Step 1: tests — `test_same_group_within_settle_is_one_incident`, `test_due_only_after_settle`, `test_firing_after_freeze_within_10min_is_update`, `test_new_alert_after_10min_is_new_incident`, `test_resend_after_update_window_is_duplicate`, `test_resolved_updates_status_no_rebuild`, `test_custom_strategy_hook`, `test_zero_endsat_is_null`, `test_ids_are_opaque` (`^inc-[0-9a-f]{12}$`).
- [ ] Step 2: run, fix, PASS; commit `feat(incident): alert grouping with swappable assign() hook`.

### Task 5: Incident builder

**Files:** Create `incident/config.py` (`Settings.from_env()`), `incident/builder.py`. Test `tests/incident/test_builder.py`.

**Interfaces:**
- Produces: `Sources(kube: KubeReader | None, jaeger: JaegerClient | None, git: GitReader | None, context: str, default_namespace: str)`; `build_incident(incident_id: str, alerts: list[dict], sources: Sources, now: datetime) -> tuple[dict, dict]` returning `(incident, meta)` where `meta = {"errors": {section: msg}, "counts": {...}, "latency_ms": float}`.
- Rules: pods = not Running+Ready ∪ restarted in window (`last_state.terminated.finished_at ≥ start`, or waiting `CrashLoopBackOff`) ∪ owner/pod/`app` named by alert labels `deployment|service|app|workload|pod|container_name`; log pointer per container (`previous:false`) plus one with `previous:true` when `restart_count>0`; deployed ref from the most common `verdict/commit` annotation on Deployments → `GitReader.resolve_ref`; `cluster = {context, manifests_head}`.

- [ ] Step 1: tests — `test_incident_validates_against_schema`, `test_oomkilled_pod_included_with_last_state`, `test_healthy_unnamed_pod_excluded`, `test_named_workload_included`, `test_log_pointers_previous_flag_and_no_text`, `test_events_window_dedup`, `test_trace_pointers_errors_and_slowest` (fake Jaeger: 20 error cap, 5 slowest, callers queried), `test_recent_commits_from_deployed_ref_excludes_faults`, `test_build_survives_backend_failures`, `test_alert_without_namespace_uses_default`, `test_window_start_is_earliest_minus_5min`.
- [ ] Step 2: run → FAIL (no builder); implement; run → PASS.
- [ ] Step 3: commit `feat(incident): build incident.json from reader account, Jaeger and Git`.

### Task 6: Store, notify, receiver app, Make targets

**Files:** Create `incident/store.py`, `incident/notify.py`, `incident/app.py`, `incident/incident.mk`, `incident/README.md`. Test `tests/incident/test_app.py`.

**Interfaces:** `store.write_incident(run_dir, incident, meta, raw_payloads) -> Path` (validates; on failure writes `incident.invalid.json` + `incident.invalid.error.txt`, logs ERROR, returns None); `store.append_update(incident_id, kind, alert)`; `notify.notify(incident_id, path, subscribers) -> None` (threads, 2 s timeout, logged) + append `runs/incidents.jsonl`; `app.create_app(settings, tracker=None, sources_factory=None) -> FastAPI`, module-level `app`.

- [ ] Step 1: tests (TestClient, `INCIDENT_SETTLE_S=0`, fake sources) — `test_post_alerts_builds_incident_and_notifies` (local `http.server` subscriber receives `{incident_id, path}`; `incidents.jsonl` line; `raw/` has payload; runlog line `tool=incident_build`), `test_invalid_incident_not_emitted`, `test_slow_subscriber_does_not_block` (subscriber sleeps 5 s, build returns < 3 s), `test_update_goes_to_updates_jsonl`, `test_healthz_and_incidents_list`, `test_rejects_non_webhook_body` (422).
- [ ] Step 2: implement; PASS. `incident.mk`: `incident-receiver` (foreground, host `0.0.0.0`, port 9095), `incident-receiver-bg` (pidfile `runs/_receiver.pid`, log `runs/_receiver.log`), `incident-receiver-stop`, `mcp-read`. Hook into P0's Makefile with `include incident/incident.mk` after the merge.
- [ ] Step 3: commit `feat(incident): webhook receiver, subscribers and make targets`.

### Task 7: Leak tests and live test

**Files:** `tests/incident/test_leak.py`, `tests/incident/test_live_oom.py`.

- [ ] Step 1: `leak_vocabulary(repo) -> set[str]`: variant ids from `faults/suite/**/*.yaml` and `faults/heldout/*.yaml` (`id`), family names (`family` and `faults/families/*.py` stems), P2's fault words (`fault inject chaos test oom break heldout ground_truth` + family names); token match is case-sensitive with `[A-Za-z0-9_-]` boundaries so Kubernetes' own `OOMKilled`/`default` don't count. Offline test: build from fixtures, scan the whole `runs/<id>/` folder → no hits. `test_matcher_catches_planted_leak`.
- [ ] Step 2: live (`@pytest.mark.live`): under `cluster_lock()`, `faults.inject(<oom train variant>, new_id('run'))` → wait settle+60 s for a new `runs/incidents.jsonl` line → validates → OOMKilled pod with `last_state.terminated.reason == "OOMKilled"` → every MCP tool non-error on it → leak scan clean → `faults.clear(run_id)` in `finally`. Record build latency for the report.
- [ ] Step 3: commit `test(incident): leak scan and live OOM round-trip`.

### Task 8: Integrate P0, review, PR
- [ ] Delete local `verdict_common/`, `contracts/`, `pyproject.toml` copies; `git fetch && git merge origin/anish/setup`; add my deps (pin `mcp<2`) and `include incident/incident.mk`; re-run `make test lint`.
- [ ] `superpowers:requesting-code-review` + `codex-review:code`; fix CRITICAL/HIGH.
- [ ] `superpowers:verification-before-completion` against "Done when"; push; `gh pr create` into `main`; report (example incident, subscriber env var, tool signatures, median build latency or "blocked: no cluster").
