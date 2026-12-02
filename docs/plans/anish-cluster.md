# P1 Cluster and Monitoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (chosen: one session owns the live cluster and the cluster lock, so tasks run inline; a fresh reviewer checks the whole branch at the end). Steps use checkbox (`- [ ]`) syntax.

**Goal:** A reproducible kind cluster `verdict` running Online Boutique with metrics, alerts, traces and an API audit log, under ~7 GB, up from nothing with `make cluster-up`.

**Architecture:** Shell scripts in `scripts/` drive kind, helm and kubectl; every cluster-changing step takes P0's cluster lock. Helm owns only the kube-prometheus-stack release (`make monitoring`); everything else is plain YAML under `platform/manifests/` applied by `make sync` (server-side apply, field manager `verdict-sync`). The OTel Collector turns spans into RED metrics (spanmetrics) that Prometheus scrapes; alert rules read those plus kube-state-metrics; Alertmanager posts to a host webhook.

**Tech Stack:** kind v0.33.0, Kubernetes v1.36.4, helm v3.22.1, kube-prometheus-stack 93.1.2, OTel Collector contrib 0.165.0, Jaeger 2.23.0, Online Boutique v0.10.7, bash, Python 3.12 + pytest (uv).

**Spec:** `~/Downloads/P1-cluster.md` (copied into the PR description), plus CLAUDE.md "Platform (Anish)".

## Global Constraints

- Cluster name `verdict`, context `kind-verdict`, single control-plane node.
- Every cluster-changing command runs under `scripts/with-cluster-lock` (P0's); kind create uses `verdict_common.cluster.cluster_lock()` because the context does not exist yet.
- Nothing uses `latest` or a floating tag; all pins in `platform/versions.env` + `platform/VERSIONS.md`.
- Host ports: frontend 30080→8080, Prometheus 30090→9090, Alertmanager 30093→9093, Jaeger 30686→16686; fall back to the next free port.
- Namespaces: app `boutique`, observability `monitoring`.
- No label or annotation contains `fault`, `inject`, `chaos`, `ground`, `heldout`.
- Alert `for:` 1–2 min; annotations describe symptoms only.
- Alertmanager: group by `namespace, alertname`; group_wait 30s, group_interval 1m, repeat_interval 30m; receiver `verdict-incident` → `INCIDENT_WEBHOOK_URL` (default `http://host.docker.internal:9095/alerts` on Docker Desktop, kind network gateway on Linux).
- Kind node < 7 GB under load; Docker Desktop limit measured at 7.7 GiB.
- Do not edit CLAUDE.md, contracts/, verdict_common/, scripts/with-cluster-lock (P0 owns them).

## Review Focus

1. Re-running `make cluster-up` on an existing cluster must be a no-op that still ends green (idempotency).
2. A busy host port (e.g. 9090 used by another tool) must not fail cluster creation; URLs/status must follow the node's real mapping (`docker port`, read by scripts/lib.sh).
3. `make sync` with a dirty `platform/manifests/` must refuse before touching the cluster.
4. `make sync` must not restart pods when only the commit changes (stamp metadata, not pod templates).
5. Docker Desktop restart: the node must come back (audit policy lives outside the worktree).

---

### Task 1: Tooling, RAM check, versions (done in-session)
**Files:** `scripts/install-tools.sh`, `scripts/ram-check.sh`, `scripts/lib.sh`, `platform/versions.env`, `platform/VERSIONS.md`, `docs/platform/ram.md`, `platform/platform.mk` (`ram-check`, `tools`)
- [x] install pinned kind/helm into `.tools/bin` with sha256 checks
- [x] `make ram-check` writes the ram-check block in `docs/platform/ram.md`; exit 3 if Docker < 6 GiB
- [ ] fill `platform/VERSIONS.md` with every pin and why; verify each against official docs (Firecrawl)
- [ ] commit

### Task 2: kind cluster, audit log, NetworkPolicy
**Files:** `platform/kind.yaml`, `platform/audit/policy.yaml`, `scripts/kind-create.sh`, `scripts/audit-tail.sh`, `scripts/netpol-test.sh`
- [x] cluster create works; audit entries land in main checkout `platform/audit/`
- [x] kindnet enforces NetworkPolicy (`scripts/netpol-test.sh` exit 0)
- [ ] switch kind-create to P0's `cluster_lock()`; `audit-tail.sh N` prints ts, user, verb, resource, ns/name, code
- [ ] commit

### Task 3: Online Boutique manifests
**Files:** `platform/manifests/kustomization.yaml`, `platform/manifests/boutique/{kustomization.yaml,namespace.yaml,<service>.yaml x12,configmaps.yaml}`, `docs/platform/resources.md`, `docs/platform/tracing.md`, `tests/platform/test_manifests.py`
**Produces:** ConfigMap `cartservice-config` key `REDIS_ADDR`; `frontend-config` (service addresses); `checkoutservice-config`.
- [ ] write `tests/platform/test_manifests.py`: `test_kustomize_builds`, `test_every_container_has_requests_and_limits`, `test_no_latest_or_floating_tags`, `test_no_fault_words_in_labels_or_annotations`, `test_cartservice_redis_addr_from_configmap`, `test_tracing_env_points_at_collector`; run → FAIL
- [ ] split release YAML per service; namespace `boutique`; redis pinned; loadgenerator `USERS=8`, `RATE=2`; tracing env (`ENABLE_TRACING=1`, `COLLECTOR_SERVICE_ADDR=opentelemetry-collector.monitoring:4317`, `OTEL_SERVICE_NAME`) on the 7 instrumented services; frontend-external → NodePort 30080
- [ ] tests PASS; commit

### Task 4: Monitoring (Helm), collector, Jaeger, rules, routing
**Files:** `platform/monitoring/values-lite.yaml`, `scripts/monitoring-install.sh`, `scripts/webhook-url.sh`, `platform/manifests/monitoring/{kustomization.yaml,otel-collector.yaml,jaeger.yaml,servicemonitors.yaml,rules.yaml,rendered.yaml}`, `scripts/echo-receiver.py`, `docs/platform/metrics.md`
- [ ] values-lite: grafana off, node-exporter off, Prometheus 1 replica / 6h / 15s / ~400Mi, selectors NilUsesHelmValues=false, NodePorts 30090/30093, Alertmanager config with `verdict-incident`
- [ ] collector: OTLP gRPC+HTTP → spanmetrics → Jaeger (OTLP) + prometheus exporter :8889; Jaeger v2 in-memory `max_traces: 20000`, NodePort 30686
- [ ] rules.yaml with the 8 alerts; metric names checked against live KSM + spanmetrics
- [ ] `rendered.yaml` via `helm template`; kustomization excludes it (Helm owns those objects; sync never applies them)
- [ ] commit

### Task 5: Sync and make targets
**Files:** `platform/sync.sh`, `scripts/{cluster-up.sh,cluster-down.sh,status.sh,mem.sh,urls.sh}`, `platform/platform.mk`
- [ ] `make sync`: refuse if `git status --porcelain platform/manifests` non-empty; `kubectl kustomize` + AnnotationsTransformer stamping `verdict/commit` on metadata only; `kubectl apply --server-side --field-manager=verdict-sync --force-conflicts`; `--prune` optional; rollout wait 300s; run-log line via `verdict_common.runlog.append_runlog` (component `platform`, tool `sync`)
- [ ] `make status`: table of the 7 checks, non-zero exit on red
- [ ] `make cluster-up` from nothing; `make cluster-down YES=1`
- [ ] commit

### Task 6: Live verification, RAM fit, live tests
**Files:** `tests/platform/test_live_cluster.py`, `docs/platform/ram.md`, `docs/platform/metrics.md`
- [ ] `test_make_status_passes`, `test_synthetic_alert_reaches_echo_receiver_within_90s`, `test_audit_entry_after_annotate`
- [ ] `make cluster-down YES=1 && time make cluster-up` unattended; `make status` green → notify Anish
- [ ] 10-min healthy baseline: node memory peak, p95 per service → HighLatencyP95 threshold (~3×)
- [ ] commit; code review (superpowers:requesting-code-review + codex-review:code); push; `gh pr create`
