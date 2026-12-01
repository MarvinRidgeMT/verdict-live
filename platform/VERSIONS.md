# Pinned versions (owner: Anish)

Machine-readable pins: `platform/versions.env` (scripts read it). Nothing floats on
`latest` or a moving tag. Checked 2026-11-30; versions picked are the newest stable
release that was at least about two weeks old, unless noted.

| Component | Version | Why / source |
|---|---|---|
| kind | v0.33.0 | latest stable (2026-08-26). Installed into `.tools/bin` by `scripts/install-tools.sh` with sha256 check. https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0 |
| Kubernetes node image | `kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed` | built for kind v0.33.0 (its release notes require the digest). 1.36 rather than 1.37 to match kubectl v1.36.1 and give kube-state-metrics a mature target. Uses kubeadm v1beta4 (list-form `extraArgs`). |
| helm | v3.22.1 | latest Helm 3 (Helm 4 exists; not needed). https://get.helm.sh |
| Online Boutique (microservices-demo) | **v0.10.7** | latest stable release (2026-09-18); `release/kubernetes-manifests.yaml` exists at the tag (vendored into `platform/manifests/boutique/`). Images are amd64-only, see `docs/platform/resources.md`. https://github.com/GoogleCloudPlatform/microservices-demo/releases/tag/v0.10.7 |
| redis (cart store) | redis:7.4.12-alpine | replaces the release's floating `redis:alpine`; 7.4 line is what cartservice was tested against. |
| busybox (loadgenerator init) | busybox:1.38.0@sha256:dc2d74b2… | as in the release (digest-pinned upstream). |
| kube-prometheus-stack chart | 93.1.2 (app v0.95.2) | released 2026-11-10; 94.x is days old (new major). https://github.com/prometheus-community/helm-charts/releases/tag/kube-prometheus-stack-93.1.2 |
| Prometheus | v3.16.0 (distroless) | from chart 93.1.2 |
| Alertmanager | v0.35.0 | from chart 93.1.2 |
| prometheus-operator | v0.95.2 | from chart 93.1.2 |
| kube-state-metrics | v2.20.0 (subchart 9.0.0) | from chart 93.1.2. Has **no** `kube_endpoint_*` metrics; we use `kube_endpointslice_*`. |
| OpenTelemetry Collector contrib | otel/opentelemetry-collector-contrib:0.165.0 | released 2026-11-07 (0.166.0 was 6 days old). Component names: `span_metrics` connector, `otlp_grpc` exporter (old `spanmetrics` / `otlp` deprecated). |
| Jaeger | jaegertracing/jaeger:2.23.0 | v2 (OTel-collector based config). Legacy `/api/services` is gone; the UI API is `/api/v3/*`. |

Images run natively on arm64 except the Online Boutique services (amd64 under Rosetta).
