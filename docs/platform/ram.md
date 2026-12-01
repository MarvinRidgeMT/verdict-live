# RAM budget

## Machine (ram-check)
<!-- ram-check:begin -->
Measured: 2026-12-01T03:51:02Z by `make ram-check`

| Item | Value |
|---|---|
| OS / arch | Darwin 25.5.0 / arm64 |
| Host RAM total | 48.0 GiB |
| Host RAM available (free+inactive) | 12.0 GiB |
| Host CPUs | 18 |
| Docker engine | Docker Desktop, aarch64 |
| **Docker memory limit** | **7.7 GiB** |
| Docker CPU limit | 18 |
| docker | 29.7.2 |
| kind | v0.33.0 |
| kubectl | v1.36.1 |
| helm | v3.22.1+gd6c1a0e |
<!-- ram-check:end -->

## Requirement

REQUIRED_DOCKER_MEM_GIB: 6

`make ram-check` (and `cluster-up`) stop below 6 GiB. Measured need is about 3 GiB, so 6
leaves room for faults that raise memory (OOM family) and for image pulls.

## Cluster footprint under load (Step 10)

Measured 2026-12-01 04:55–05:05 UTC with `make measure` (10 min, 15s samples, load
generator at 8 users, whole stack up: Online Boutique, Prometheus, Alertmanager,
kube-state-metrics, operator, OTel Collector, Jaeger with 20k-trace cap).

| What | Value |
|---|---|
| Docker Desktop memory limit | 7.7 GiB |
| **kind node peak** (`docker stats`) | **3,061 MiB** (3.0 GiB) |
| kind node average / min | 3,027 MiB / 2,913 MiB |
| Target | under 7 GB |

Result: **under budget with about 4 GiB to spare, so none of the Step 10 reductions
(lower limits, fewer users, smaller retention, dropping pieces) were needed.** Before =
after: the only resource change from upstream was *raising* four limits that
OOMed / throttled under amd64 emulation (`docs/platform/resources.md`).

Largest containers by peak working set over the window: kube-apiserver 523 MiB,
recommendationservice 220 MiB, adservice 140 MiB, currencyservice/paymentservice
~112 MiB, kube-controller-manager 99 MiB, Prometheus 96 MiB, etcd 91 MiB,
otel-collector 61 MiB. Jaeger stays small at this load (~25 MiB).

## NetworkPolicy

kind v0.33.0's default CNI (kindnet, `kindest/kindnetd:v20260820-69b56db7`) enforces
NetworkPolicy (built-in since kind v0.24.0 via kube-network-policies). Checked with
`make netpol-test`: a cross-namespace request succeeds, then is blocked 3x in a row after
a deny-all-ingress policy. **No Calico, so no extra RAM.**

## Timings

- `make cluster-down YES=1 && make cluster-up` from nothing, unattended: **190 s**
  (kind 27 s, Helm 35 s, sync and rollouts 81 s, first traces/scrape 42 s), images
  cached in Docker Desktop but not in the fresh node.
- Re-run from nothing on the PR commit 6fcadc5 (2026-12-01): **154 s**, all green, then
  5/5 live tests passed.
- `make cluster-up` on a running cluster: 9 s, no pod restarted.
- The cluster survives a Docker Desktop restart (node, audit mount and all pods come
  back; traces and span metrics are green again ~2 min later).
