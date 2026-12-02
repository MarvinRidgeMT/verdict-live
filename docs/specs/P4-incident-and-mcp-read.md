# P4 — incident.json builder and read-only MCP tools (Wave 2)

Read `CLAUDE.md` and `contracts/README.md` first. Work on branch `anish/incident`. The cluster must be up. You mostly read the cluster, but take the cluster lock for anything that changes it (injecting a test fault).

## Goal
1. **Incident builder:** when Alertmanager fires, automatically produce one `incident.json` per incident, the input both Abhinav's evidence pipeline and Sid's agent consume. It has to be complete enough that a good engineer could start diagnosing from it, and it must **never** leak the answer.
2. **verdict-read MCP server:** read-only tools the agent (and, for fairness checks, anyone) uses to investigate. Safe by construction: it uses the read-only service account, caps output size, logs every call, and denies paths that hold ground truth.

## Part A — Incident builder (`incident/`)
### Receiver
- FastAPI app, `uvicorn incident.app:app --port 9095`, endpoint `POST /alerts` (Alertmanager webhook v4 payload), plus `GET /healthz` and `GET /incidents` (list of recent incidents, for debugging).
- `make incident-receiver` runs it in the foreground; `make incident-receiver-bg` runs it in the background with a pidfile and logs to `runs/_receiver.log`. It replaces P1's echo receiver on the same port; update the Alertmanager webhook URL only if needed.
### Grouping
- An incident is a set of alerts that belong together. First version: alerts with the same Alertmanager `groupKey` arriving within a **settle window** (configurable, default 30s after the first alert) form one incident. After the settle window, build and freeze the incident. Later alerts for the same group within 10 minutes are appended to `runs/<incident_id>/updates.jsonl` rather than creating a new incident.
- Leave a clean hook (`incident.grouping.assign(alert) -> incident_id`) so Abhinav can swap in SIE embedding-based grouping later; don't build that yourself.
- Resolved notifications update the incident's alert status but don't trigger a rebuild.
### Building incident.json
For the incident window (`start` = earliest alert `startsAt` minus 5 min, `end` = build time), collect **through the reader service account** (`.secrets/reader.kubeconfig`):
- **alerts:** as received (name, severity, status, labels, annotations, startsAt, endsAt, fingerprint).
- **pods:** for every pod in the affected namespace(s) that's not Running+Ready, has restarted in the window, or belongs to a workload named in an alert label, collect the status fields: phase, node, conditions, and per container image, ready, restartCount, state, lastState (terminated reason, exit code, finishedAt), and requests/limits from the spec. Also include the owning Deployment's name (walk ReplicaSet → Deployment).
- **events:** all events in the affected namespace(s) in the window, sorted, deduplicated (merge counts).
- **log_pointers:** for each pod above and each container: `{namespace, pod, container, since, until, previous}`, with `previous: true` when the container restarted. **Pointers only; don't inline log text.** Abhinav's pipeline and the MCP `get_logs` tool fetch the content.
- **trace_pointers:** query Jaeger's API for each affected service and its direct callers in the window: up to 20 traces with errors and the 5 slowest traces. Record `{service, trace_id, error, start, duration_ms}`.
- **recent_commits:** `git log` of `platform/manifests/` from window start minus 1 hour to now: sha, time, author, message, files changed. **Read from the main repo's run branch, not from `faults/`.** Commits by the injector look like ordinary commits by design (P2); don't add or remove anything.
- **cluster:** `{context, manifests_head}`.
- Validate against `contracts/incident.schema.json`. On failure, write `incident.invalid.json` plus the error and alert loudly in the log; never silently emit a bad file.
- Write to `runs/<incident_id>/incident.json` (opaque id from `verdict_common.ids.new_id("inc")`). Also write `runs/<incident_id>/raw/` with the raw Alertmanager payloads for debugging.
- Emit a run-log line (component `platform`, tool `incident_build`) with latency.
- **Notify consumers:** after writing, POST `{incident_id, path}` to each URL in `INCIDENT_SUBSCRIBERS` (comma-separated env var; Abhinav's and Sid's services register here), and also append to `runs/incidents.jsonl` so file-watchers work. Don't block on slow subscribers (fire and forget with a short timeout, logged).

### No-leak rules (test these)
- Never read `faults/`, `.secrets/`, `faults/.runs/` or ground truth.
- Never include injector records, variant ids or family names.
- Leak test: inject a train fault, build the incident, then grep the incident folder for every variant id, every family name and every word in the fault vocabulary from P2's leak test. Nothing may match.

## Part B — MCP read server (`mcp_read/`)
Use the official Python MCP SDK (`from mcp.server.fastmcp import FastMCP`), server name **`verdict-read`**, stdio transport (and optionally streamable HTTP with a flag). Use `.secrets/reader.kubeconfig` exclusively; refuse to start if it's missing or if it can delete anything (self-check with `can-i` on startup).

### Tools (each with a precise docstring; the agent reads these)
| Tool | Args | Returns |
|---|---|---|
| `list_pods` | `namespace="boutique"` | name, owner, phase, ready, restarts, age, node |
| `get_resource` | `kind, name, namespace="boutique"` | YAML with `managedFields`, `resourceVersion`, `uid` and last-applied annotations stripped. Kinds allowed: Pod, Deployment, ReplicaSet, Service, Endpoints, EndpointSlice, ConfigMap, NetworkPolicy, Node. **Secrets refused.** |
| `get_events` | `namespace="boutique", since_minutes=30, involved_object=None` | sorted, deduplicated events |
| `get_logs` | `pod, container=None, since_minutes=15, tail=200, previous=False, grep=None` | log lines, newest last |
| `prom_query` | `promql, minutes=30, step_s=30` | range query result summarized: series labels, min/max/last, plus a compact downsampled series |
| `prom_instant` | `promql` | instant query result |
| `jaeger_search` | `service, errors_only=True, lookback_minutes=30, limit=10` | trace summaries (id, root op, duration, error spans, services) |
| `jaeger_trace` | `trace_id` | span tree (service, operation, duration, status, error message), capped |
| `git_log` | `path="platform/manifests", since_minutes=120, limit=20` | commits (sha, time, author, message, files) |
| `git_show` | `sha, path=None` | diff, capped |
| `git_diff_live` | `kind, name` | diff between Git HEAD and the live object (shows drift) |

### Safety and hygiene
- **Output caps:** each tool returns at most ~8,000 characters by default (configurable), with a clear truncation notice saying how to narrow the query. Never dump megabytes into the agent's context.
- **Path denylist** for git tools: `faults/`, `.secrets/`, `verdict_eval/`, `data/`, `runs/`, `results/` and anything gitignored. `git_show` on a commit that touches only denied paths returns "not available"; on a mixed commit it shows only allowed files.
- **PromQL guard:** reject queries over a 6h range or with obviously expensive patterns (e.g. a regex on `__name__`); time out after 10s.
- **No write capability of any kind.** Grep the code to be sure there are no create/patch/delete calls.
- **Logging:** every call appends a run-log line (component `mcp_read`, tool name, `args_digest`, latency, ok, `result_summary`, and a fresh `evidence_id` that's also returned in the tool output, so Sid's report can cite it: "per evidence ev-3f2a…").
- `RUN_ID` and `INCIDENT_ID` come from env vars set by the caller; if they're missing, log under `run_id: "adhoc"`.
- Register in `.mcp.json` as `verdict-read` so Claude Code and Sid's agent can use it. Sid owns the write-side server; keep names distinct and don't touch his.

## Tests
- Unit tests for every tool with fixtures (a fake Kubernetes API via recorded responses, fake Prometheus and Jaeger HTTP).
- The truncation test, denylist tests (including a tricky path like `platform/../faults/x`), the secret-refusal test, the PromQL guard test.
- MCP protocol test: start the server over stdio with the MCP client from the SDK, list tools, call each one.
- `@pytest.mark.live`: inject an OOM train variant (via `faults.inject`, under the lock) → an incident appears within settle window + 60s → it validates → contains the OOMKilled pod with `lastState.terminated.reason == OOMKilled` → every MCP tool returns something sensible for it → the leak test passes → clear the fault.

## Done when
- [ ] Alerts automatically become valid `incident.json` files; subscribers are notified.
- [ ] The leak test passes for at least one fault from each family available so far.
- [ ] verdict-read serves all tools over stdio, is registered in `.mcp.json`, logs every call with evidence ids, and has no write paths.
- [ ] Committed on `anish/incident`.

## Report back
An example `incident.json` (from a live OOM run) for the team, the subscriber mechanism and env var, the tool list with signatures for Sid's agent prompt, and median incident build latency.
