# Incident builder and verdict-read (P4)

Owner: Anish. Code: `incident/`, `mcp_read/`. Contract: `contracts/incident.schema.json` v0.1.

## Incident builder

`make incident-receiver-bg` runs `uvicorn incident.app:app` on port 9095 (pidfile
`runs/_receiver.pid`, log `runs/_receiver.log`); `make incident-receiver-stop` stops it. It replaces
P1's echo receiver on the same port: the Alertmanager webhook URL doesn't change.

| Endpoint | What |
|---|---|
| `POST /alerts` | Alertmanager webhook v4. 422 if not a webhook, 413 over 200 alerts, 401 without the bearer token when `INCIDENT_WEBHOOK_TOKEN` is set |
| `GET /healthz` | `{ok, settle_s, reader_kubeconfig, subscribers, incidents}` |
| `GET /incidents` | recent incidents with status (`settling`, `building`, `built`, `invalid`, `failed`) and alerts |

**Lifecycle.** Alerts with the same `groupKey` within the settle window (default 30 s) form one
incident, which is then frozen and built. Later alerts for that group within 10 min go to
`runs/<id>/updates.jsonl`. Resolved notifications update `runs/<id>/alerts_status.json`; they
never rebuild. Re-sent notifications of an alert instance already held (same fingerprint and
`startsAt`) are ignored, even hours later; a re-fire with a new `startsAt` is an update. The swap point for
SIE grouping is `incident.grouping.set_strategy(obj)`, where `obj.assign(alert, registry, now)`
returns an incident id (`incident.grouping.assign(alert)` calls it).

**Files per incident** (`runs/<incident_id>/`): `incident.json` (validated), `raw/*.json`
(webhook payloads), `build.json` (per-section errors, counts, latency), `runlog.jsonl`
(component `platform`, tool `incident_build`), `updates.jsonl`, `alerts_status.json`. On a schema
failure: `incident.invalid.json` + `incident.invalid.error.txt`, an ERROR log line, and **no**
notification.

**Content.** Window = earliest alert `startsAt` − 5 min to build time. Pods that are not
Running+Ready, restarted in the window, or named by an alert label (`deployment`, `service`,
`app`, `pod`, ...), with the owner walked up to the Deployment. Events deduplicated with merged
counts. Log **pointers** only (`previous: true` is added for restarted containers). Trace
pointers: up to 20 error traces and the 5 slowest per affected service and each direct caller
(callers are found even for services that emit no traces, such as cartservice), with OTLP
exporter self-traces dropped. Commits to `platform/manifests/` from window start − 1 h at the
deployed commit (the `verdict/commit` stamp). If any backend is down, that section is empty,
the error goes to `build.json`, and the incident is still written.

### Subscribers
Set `INCIDENT_SUBSCRIBERS=http://host:port/path,http://...` (http/https only). After each valid
incident the receiver POSTs `{"incident_id": "inc-…", "path": "/abs/runs/inc-…/incident.json"}`
to each URL in a background thread with a 2 s timeout; failures are logged, never retried, and
never block the receiver. File watchers can tail `runs/incidents.jsonl` instead (one line per
incident: `incident_id`, `path`, `created_at`).

### Environment
| Variable | Default |
|---|---|
| `INCIDENT_SETTLE_S` / `INCIDENT_UPDATE_WINDOW_S` | `30` / `600` |
| `INCIDENT_SUBSCRIBERS` | none |
| `INCIDENT_WEBHOOK_TOKEN` | none (no auth) |
| `INCIDENT_HOST` / `INCIDENT_PORT` (make) | `127.0.0.1` / `9095`. Docker Desktop's `host.docker.internal` reaches host loopback; on Linux use the kind gateway |
| `VERDICT_READER_KUBECONFIG` | `.secrets/reader.kubeconfig` |
| `VERDICT_JAEGER_URL` / `VERDICT_PROM_URL` | `http://localhost:16686` / `http://localhost:9090` |
| `VERDICT_RUNS_DIR` | `runs/` |
| `VERDICT_MANIFESTS_REF` | unset (deployed stamp → `.worktrees/run` HEAD → HEAD) |

## verdict-read MCP server

Registered in `.mcp.json` as `verdict-read` (`uv run python -m mcp_read`, stdio; `--http
--port 9097` for streamable HTTP). It refuses to start (exit 2) if the reader kubeconfig is
missing or `kubectl auth can-i` allows any delete, create, patch, exec or secret read.

Every result starts with `evidence_id: ev-<12 hex>` (cite it in reports) and is capped at
8,000 characters (`VERDICT_READ_MAX_CHARS`) with a notice saying how to narrow the query. Every
call appends a run-log line to `runs/<INCIDENT_ID>/runlog.jsonl` (or `runs/adhoc/`), with
`run_id` from `RUN_ID` or a per-process `adhoc-<12 hex>`, and `tier` from `VERDICT_TIER`
(default `platform`). `VERDICT_RUNLOG` overrides the path.

| Tool | Signature | Returns |
|---|---|---|
| `list_pods` | `(namespace="boutique")` | name, owner, phase, status reason, ready x/y, restarts, age, node |
| `get_resource` | `(kind, name, namespace="boutique")` | YAML without managedFields, resourceVersion, uid, last-applied. Pod, Deployment, ReplicaSet, Service, Endpoints, EndpointSlice, ConfigMap, NetworkPolicy, Node. Secrets refused |
| `get_events` | `(namespace="boutique", since_minutes=30, involved_object=None)` | deduplicated events, oldest first; filter `Kind/name` or a name substring |
| `get_logs` | `(pod, container=None, since_minutes=15, tail=200, previous=False, grep=None, namespace="boutique")` | log lines, newest last; `grep` is literal and case-insensitive, `a\|b` = either |
| `prom_query` | `(promql, minutes=30, step_s=30)` | per series: labels, min, max, last, downsampled values |
| `prom_instant` | `(promql)` | instant vector or scalar |
| `jaeger_search` | `(service, errors_only=True, lookback_minutes=30, limit=10)` | trace id, root op, start, duration, span and error counts, services, first error |
| `jaeger_trace` | `(trace_id)` | span tree with status and error messages (≤150 spans) |
| `git_log` | `(path="platform/manifests", since_minutes=120, limit=20)` | sha, time, author, message, files at the deployed commit |
| `git_show` | `(sha, path=None)` | header + diff of readable files only |
| `git_diff_live` | `(kind, name, namespace="boutique")` | Git-vs-live diff of declared fields (drift); defaults ignored |

**Guards.**
- PromQL: ranges and subqueries ≤ 6 h (compound durations like `1h30m` and `ms` parsed),
  subquery steps ≥ 1 s and ≤ 5,000 points, no `__name__` regex, and a selector without a
  metric name needs an exact label match (`{job="x"}`). 10 s timeout.
- Git: only hex SHAs (no `rev:path`). Paths go through an **allowlist** (`platform/` only), then
  a denylist (`faults/`, `.secrets/`, `eval/`, `verdict_eval/`, `data/`, `runs/`, `results/`,
  `.worktrees/`, `.git/`) and `git check-ignore` (fails closed), after normalizing traversal like
  `platform/../faults/x`. A commit that also touches other paths shows only its `platform/`
  files, with the message withheld.
- `git_log` and `git_diff_live` use the commit the cluster runs (the `verdict/commit` stamp),
  not the checkout's HEAD.
- Startup `can-i` self-check asks cluster-wide **and** in `VERDICT_NAMESPACE` (`--all-namespaces`
  alone misses RoleBinding grants). The reader kubeconfig is reloaded when it changes, so
  `make kubeconfigs` refreshing the 24 h token doesn't need a server restart.

## Notes for the team
- **Jaeger:** P1's Jaeger serves search only on `/api/v3` (`/api/services` and `/api/traces`
  return 404); `mcp_read.jaeger.JaegerClient` uses v3 with a legacy fallback. Baseline wrappers
  (P5) should call `mcp_read.jaeger` / `mcp_read.prom` directly for parity.
- **mcp pin:** `mcp>=1.20,<2`. mcp 2.x removed `mcp.server.fastmcp`.
- **Leak test vocabulary:** P2's family name `latency` is exempted because it's also a symptom
  word in P1's alert text; variant ids and fault words are never exempted.
