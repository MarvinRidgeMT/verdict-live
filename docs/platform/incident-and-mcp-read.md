# Incident builder and verdict-read (P4)

Owner: Anish. Code: `incident/`, `mcp_read/`. Contract: `contracts/incident.schema.json` v0.1.

## Incident builder

`make incident-receiver-bg` runs `uvicorn incident.app:app` on port 9095 (pidfile
`runs/_receiver.pid`, log `runs/_receiver.log`); `make incident-receiver-stop` stops it. It replaces
P1's echo receiver on the same port: the Alertmanager webhook URL doesn't change.

| Endpoint | What |
|---|---|
| `POST /alerts` | Alertmanager webhook v4. 422 if not a webhook (status must be `firing`/`resolved`, `startsAt`/`endsAt` RFC3339), 413 over 1 MiB or 200 alerts, 401 without the bearer token when `INCIDENT_WEBHOOK_TOKEN` is set |
| `GET /healthz` | `{ok, settle_s, runs_dir (absolute), reader_kubeconfig, subscribers, incidents}` |
| `GET /incidents` | recent incidents with status (`settling`, `ready`, `building`, `built`, `invalid`, `failed`) and alerts |

**Lifecycle.** Alerts with the same `groupKey` within the settle window (default 30 s) form one
incident, which is then frozen and built. Later alerts for that group within 10 min go to
`runs/<id>/updates.jsonl`. Resolved notifications update `runs/<id>/alerts_status.json`; they
never rebuild. Re-sent notifications of an alert instance already held (same fingerprint and
`startsAt`) are ignored and not written to `raw/`, even hours later; a re-fire with a new `startsAt` is an update. The swap point for
SIE grouping is `incident.grouping.set_strategy(obj)`, where `obj.assign(alert, registry, now)`
returns an incident id (`incident.grouping.assign(alert)` calls it and refuses anything that
isn't an opaque `inc-<12 hex>` id, since it becomes a folder name).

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
deployed commit (the `verdict/commit` stamp). `metrics` (schema 1.1, optional): one item per
service with server-span traffic in the window, `{service, error_rate_peak, error_rate_peak_at,
latency_p95_peak_ms, latency_p95_peak_at, step_s, source: "spanmetrics"}`: the maxima of the
error-ratio and p95 queries in [metrics.md](metrics.md) over a range query of the window (last
6 h at most, step 15 s or more), ratio 0–1 and ms, `*_at` the UTC time the peak first
occurred, null with no data (no error spans, NaN, or an infinite p95). Without Prometheus, or
if the query fails, `metrics` is absent. If any backend is down, that section is empty,
the error goes to `build.json`, and the incident is still written. Bounds per build: 5
namespaces, 10 trace services, 2 builds at a time (every incident still freezes at its settle
deadline; frozen ones wait as `ready` until a slot frees, and later alerts are updates), and a 60 s deadline after which the remaining optional sections are skipped
(recorded in `build.json`; a pods, events or traces section cut short is marked `partial`).
The deployed commit and Git head are resolved first and ignore the
deadline, so a slow build still yields a valid incident. The deadline is soft by up to one
request timeout per section. Timing settings must be finite seconds in 0..86400.

**Scrubbing.** Label and annotation keys naming a fault, variant, family, chaos, injector, ground
truth, held-out set or scenario are dropped from alerts, the `groupKey` and the `raw/` copies
(`mcp_read.sanitize`; a term counts only at the start of a word, so `default-container` stays).
The injector must never stamp them anyway; this is defence in depth. The receiver loads the
reader kubeconfig through the same read-only self-check as verdict-read and leaves pods/events
empty if it fails.

### Subscribers
Set `INCIDENT_SUBSCRIBERS=http://host:port/path,http://...` (http/https only). After each valid
incident the receiver POSTs `{"incident_id": "inc-…", "path": "/abs/runs/inc-…/incident.json"}`
to each URL in a background thread with a 2 s timeout; failures are logged, never retried, and
never block the receiver. A non-2xx answer is logged as a warning; logged URLs keep only
scheme and host (no credentials, port, path or query string). File watchers can tail `runs/incidents.jsonl` instead (one line per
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
missing or not strictly read-only (see the self-check under **Guards**).

Every result starts with `evidence_id: ev-<12 hex>` (cite it in reports) and is capped at
8,000 characters (`VERDICT_READ_MAX_CHARS`) with a notice saying how to narrow the query. Every
call appends a run-log line to `runs/<INCIDENT_ID>/runlog.jsonl` (or `runs/adhoc/`), with
`run_id` from `RUN_ID` or a per-process `run-<12 hex>` tagged `extra.adhoc = true`, and `tier`
from `VERDICT_TIER` (default `platform`). `VERDICT_RUNLOG` overrides the path. If the line can't
be written, the call returns an error and withholds the result (no uncitable evidence id).

| Tool | Signature | Returns |
|---|---|---|
| `list_pods` | `(namespace="boutique")` | name, owner, phase, status reason, ready x/y, restarts, age, node |
| `get_resource` | `(kind, name, namespace="boutique")` | YAML without managedFields, resourceVersion, uid, last-applied, fault-ish label/annotation keys, and with secret-looking env values redacted. Pod, Deployment, ReplicaSet, Service, Endpoints, EndpointSlice, ConfigMap, NetworkPolicy, Node. Secrets refused |
| `get_events` | `(namespace="boutique", since_minutes=30, involved_object=None)` | deduplicated events, oldest first; filter `Kind/name` or a name substring |
| `get_logs` | `(pod, container=None, since_minutes=15, tail=200, previous=False, grep=None, namespace="boutique")` | log lines, newest last; `grep` is literal and case-insensitive, `a\|b` = either |
| `prom_query` | `(promql, minutes=30, step_s=30)` | per series: labels, min, max, last, downsampled values |
| `prom_instant` | `(promql)` | instant vector or scalar |
| `jaeger_search` | `(service, errors_only=True, lookback_minutes=30, limit=10)` | trace id, root op, start, duration, span and error counts, services, first error |
| `jaeger_trace` | `(trace_id)` | span tree with status and error messages (≤150 spans) |
| `git_log` | `(path="platform/manifests", since_minutes=120, limit=20)` | sha, time, author, message, files at the deployed commit |
| `git_show` | `(sha, path=None)` | header + diff of readable files only; `sha` is a full 40-hex SHA from `git_log` |
| `git_diff_live` | `(kind, name, namespace="boutique")` | Git-vs-live diff of declared fields (drift); defaults ignored |

**Guards.**
- PromQL: no `#` comments, ranges and subqueries ≤ 6 h (compound durations like `1h30m` and `ms` parsed),
  subquery steps ≥ 1 s and ≤ 5,000 points, no `__name__` regex, and a selector without a
  metric name needs an exact label match (`{job="x"}`). 10 s timeout.
- Git: `git_show` takes only a full 40-hex SHA (no prefixes, refs, ranges, `rev:path` or
  options) that is reachable from the deployed ref (`git merge-base --is-ancestor`), so other
  branches, fault runs and `refs/verdict-runs/*` are refused like an unknown commit (red team
  TA-06, review I6). Paths go through an **allowlist** (`platform/` only), then
  a denylist (`faults/`, `.secrets/`, `eval/`, `verdict_eval/`, `data/`, `runs/`, `results/`,
  `.worktrees/`, `.git/`) and `git check-ignore` (fails closed), after normalizing traversal like
  `platform/../faults/x`. A commit that also touches other paths shows only its `platform/`
  files, with the message withheld.
- `git_log`, `git_show` and `git_diff_live` use the commit the cluster runs (the `verdict/commit`
  stamp), not the checkout's HEAD, but the stamp is honoured only if it lies in the history of
  the Git-resolved run branch (`VERDICT_MANIFESTS_REF`, else `.worktrees/run` HEAD, else HEAD);
  otherwise that branch tip is used, so a forged or stale stamp can't widen what is readable
  (TA-07).
- Self-check (`mcp_read/selfcheck.py`), fail-closed: (1) `can-i` probes for 29 dangerous
  verb/resource pairs, cluster-wide **and** in `VERDICT_NAMESPACE` (`--all-namespaces` alone
  misses RoleBinding grants); (2) `can-i --list` in every namespace (the account must be able to
  list namespaces, or it is refused; so is a missing or hung `kubectl`): only
  get/list/watch on non-secret, non-wildcard resources (no exec/attach/portforward/proxy/token)
  passes, plus the self-review `create`s and non-resource `get`s. The reader kubeconfig is
  reloaded when it changes (so a refreshed 24 h token needs no restart): a private snapshot of
  the new file is checked and that same snapshot is loaded, and a rejected file is not re-checked
  for 30 s. The kubeconfig must carry its credentials inline (as `make kubeconfigs` writes
  them); relative certificate paths won't resolve from the snapshot.
- Prometheus series labels, `get_resource` and `git_diff_live` output go through the same
  scrubber as incidents (sensitive keys at any level); secret-looking env values (`*PASSWORD*`, `*TOKEN*`, `*_DSN`,
  database `*_URL`/`*_URI`, ...) are redacted. ConfigMap data is shown as is: Secrets are refused,
  and Online Boutique keeps no credentials in ConfigMaps.
- Reads are budgeted before the 8k cap: backend HTTP answers stop at 8 MiB
  (`VERDICT_READ_MAX_RESPONSE_BYTES`) or after 3x the request timeout in total, Git output at
  4 MiB with a 15 s kill timer. Git pathspecs are literal (`GIT_LITERAL_PATHSPECS=1`).
- Paths are case-sensitive against the allowlist (`Platform/` is refused), `%` is refused, and
  Git file lists are NUL-delimited so odd names can't slip past `check-ignore`. P9's L1.2
  adversarial payloads are pinned in `mcp_read/tests/test_audit_l12.py`.

## Notes for the team
- **Jaeger:** P1's Jaeger serves search only on `/api/v3` (`/api/services` and `/api/traces`
  return 404); `mcp_read.jaeger.JaegerClient` uses v3 with a legacy fallback. Baseline wrappers
  (P5) should call `mcp_read.jaeger` / `mcp_read.prom` directly for parity.
- **mcp pin:** `mcp>=1.20,<2`. mcp 2.x removed `mcp.server.fastmcp`.
- **Leak test vocabulary:** P2's family name `latency` is exempted because it's also a symptom
  word in P1's alert text; variant ids and fault words are never exempted.
- **What the scrubber does not do:** it drops *keys*, not text. Logs, events, object names, span
  errors and commit text are returned as they are: a text filter would need the variant
  vocabulary (ground truth) inside the agent-facing process, and symptom words are evidence.
  Text-level leaks are kept out upstream (P2's injector leak test) and checked by P9's audit.
