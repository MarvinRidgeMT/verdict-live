# Container requests and limits

Every container that `make sync` applies has explicit CPU and memory requests and limits
(checked by `tests/platform/test_manifests.py`). Fault families such as OOM and CPU
throttling are defined relative to these numbers, so change them only with a commit
and update this table.

Starting point: the Online Boutique v0.10.7 release defaults. Nothing was lowered.

## Why four limits are raised

The v0.10.7 release images are **amd64 only**. On this Apple-silicon Mac they run under
Docker Desktop's Rosetta emulation inside the arm64 kind node. Emulated runtimes
(.NET, Node.js, the JVM) use more memory and CPU than native ones. Measured under the
load generator at upstream limits (cAdvisor via Prometheus, 2026-12-01):

| Service | Upstream limit | Peak working set | CPU throttled | Result |
|---|---|---|---|---|
| cartservice (.NET) | 300m / 128Mi | 127Mi | 27% | **OOMKilled** at startup; 1s liveness probes timed out |
| currencyservice (Node) | 200m / 128Mi | 111Mi | 19% | 87% of limit |
| paymentservice (Node) | 200m / 128Mi | 112Mi | 38% | 88% of limit |
| adservice (JVM) | 300m / 300Mi | 167Mi | 33% | throttled |

So only their limits were raised (requests unchanged, so scheduling is unchanged). On a
native amd64 host the upstream limits would do; the fault suite should define OOM and
throttling faults relative to the values below, not to upstream.

## Table

| Namespace | Deployment | Container | CPU req | Mem req | CPU limit | Mem limit | Note |
|---|---|---|---|---|---|---|---|
| boutique | adservice | server | 200m | 180Mi | 500m | 300Mi | limits raised from 300m / 300Mi |
| boutique | cartservice | server | 200m | 64Mi | 500m | 256Mi | limits raised from 300m / 128Mi |
| boutique | checkoutservice | server | 100m | 64Mi | 200m | 128Mi |  |
| boutique | currencyservice | server | 100m | 64Mi | 400m | 256Mi | limits raised from 200m / 128Mi |
| boutique | emailservice | server | 100m | 64Mi | 200m | 128Mi |  |
| boutique | frontend | server | 100m | 64Mi | 200m | 128Mi |  |
| boutique | loadgenerator | frontend-check | 10m | 16Mi | 50m | 32Mi | added (upstream has none) |
| boutique | loadgenerator | main | 300m | 256Mi | 500m | 512Mi |  |
| boutique | paymentservice | server | 100m | 64Mi | 400m | 256Mi | limits raised from 200m / 128Mi |
| boutique | productcatalogservice | server | 100m | 64Mi | 200m | 128Mi |  |
| boutique | recommendationservice | server | 100m | 220Mi | 200m | 450Mi |  |
| boutique | redis-cart | redis | 70m | 200Mi | 125m | 256Mi |  |
| boutique | shippingservice | server | 100m | 64Mi | 200m | 128Mi |  |
| monitoring | jaeger | jaeger | 50m | 192Mi | 300m | 512Mi |  |
| monitoring | otel-collector | otel-collector | 50m | 96Mi | 300m | 256Mi |  |

Helm-managed monitoring pods (values in `platform/monitoring/values-lite.yaml`):
Prometheus 100m / 400Mi request, 1 CPU / 1Gi limit; Alertmanager 10m / 32Mi, 100m / 96Mi;
kube-state-metrics and the operator 20m / 48Mi, 200m / 128Mi each.

## Other local edits to the release manifests

- One file per service under `platform/manifests/boutique/` (ConfigMap, ServiceAccount,
  Deployment, Service together), namespace `boutique` via kustomize.
- `redis:alpine` (floating) pinned to `redis:7.4.12-alpine`.
- ConfigMaps (same values, read through `configMapKeyRef`):
  `cartservice-config` (`REDIS_ADDR`), `frontend-config` (7 service addresses),
  `checkoutservice-config` (6 service addresses). Env from a ConfigMap is read at pod
  start, so a ConfigMap edit takes effect only after the pods restart.
- loadgenerator: `USERS=8` (upstream 10), `RATE=1`; steady traffic around the clock.
  Some faults may only show under load; the load is light on purpose.
- `frontend-external`: `LoadBalancer` → `NodePort` 30080 (host port 8080).
- Tracing env on 7 services, see `docs/platform/tracing.md`.
- Labels: upstream `app: <name>` only. Nothing added that hints at faults.
