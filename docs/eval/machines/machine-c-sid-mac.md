# Eval machine C: Sid's Mac

Measured 2026-12-02 on branch `sid/eval-machine-mac`. Regenerate the JSON at the bottom
with `scripts/machine-manifest.sh --practice-seconds <n>`; run the same script on another
machine and compare with `diff <(jq -S . a.json) <(jq -S . b.json)`.

## Machine

| Item | Value |
|---|---|
| Platform | darwin/arm64, amd64 images run under emulation via Rosetta |
| OS | macOS 27.0.1 (Darwin 27.0.0) |
| CPU | Apple M4 Pro, 12 cores |
| RAM | 24 GB |
| Docker engine | Docker Desktop, server 29.10.1, linux/arm64 |
| Docker limits | 6 CPUs, 12 GB (11.7 GiB reported) |
| amd64 emulation | on: Rosetta (`binfmt_misc/rosetta` enabled in the Docker VM; a `linux/amd64` container reports `x86_64`) |

## Tools

| Tool | Version | Matches `platform/VERSIONS.md` |
|---|---|---|
| kind | v0.33.0 (go1.26.7 darwin/arm64) | yes |
| kubectl (client) | v1.36.1 (Kustomize v5.8.1) | yes |
| helm | v3.22.1+gd6c1a0e | yes |
| Python | 3.12.13 (uv) | yes |

## Cluster

| Item | Value |
|---|---|
| Node image | `kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed` (the pinned digest) |
| Node | arm64, kubelet v1.36.4, containerd 2.3.4 |
| Built from main commit | `ddcd3121ae60bcbd25e85bef72d5ab9ac5267f11` (also the `verdict/commit` that `make sync` stamped on the cluster) |
| `make cluster-up` from nothing | 194 s, all green |

Image digests of every running pod are in the JSON (`pod_images`, 27 entries, sorted).
The Online Boutique, monitoring, collector, Jaeger and redis entries are registry digests
and should be identical on every machine. The control-plane images that kind preloads
(`kube-apiserver-arm64` and the like, kindnetd, coredns, etcd, local-path-provisioner)
carry arm64 names and local IDs, so they will differ from an amd64 machine.

## Practice incident

| Item | Value |
|---|---|
| Variant | `oom-ads-jvm` (train), mock evidence and mock agent (main has no `agent` or `sie` module yet) |
| Result | PASS: inject 23 s, incident 203 s, agent 273 s, apply verified, verify 124 s (14 checks), clear 50 s, status green before and after |
| Wall-clock time | **676 s** (11 min 16 s) for `make e2e FAULT=oom-ads-jvm` |

Three earlier attempts failed for setup reasons, each recorded in
`docs/platform/requests.md` (2026-12-02 rows): no `.secrets/verify.key` until `make keys`;
the injector refuses a tree with uncommitted tracked changes; and a run started 23 s
after the previous one cleared missed the incident deadline because the earlier run's
alerts were still firing.

## Test results on this machine

| Check | Result |
|---|---|
| `make test` | 2530 passed, 3 skipped (held-out files not on this machine) |
| `make test-live` | 614 passed, 3 failed, 1 skipped; the 3 failures reproduce on rerun |
| `make test-rbac-live` | 115 passed |
| Eval dry run (`--split train --n 1 --variants oom-ads-jvm --dry-run`) | plan printed: 2 runs, expected 0.4 h, worst case 0.7 h; cost UNKNOWN because prices are null in `eval/verdict_eval/config.yaml` |
| Held-out files | not received yet; `make heldout-verify` not run |
| API key check | not run: `.secrets/anthropic-eval.key` is not on this machine yet |

The three live failures, with evidence in `docs/platform/requests.md`:

- `incident/tests/test_live_oom.py::test_live_oom_round_trip`: an autouse fixture points
  the test at a temporary runs folder, so it never sees the receiver's incidents. Not
  specific to this machine.
- `faults/tests/test_live.py::test_round_trip[rollout-checkout-cpu]`: the expected alert
  needs about 780 s and the variant allows 660 s. Looks independent of the machine.
- `faults/tests/test_live.py::test_round_trip[benign-ads-cpu-a]`: **specific to this
  machine's speed.** At the variant's 200m CPU limit, callers' error ratio peaked at 1.6%
  against the alert's 5% threshold, so the expected alert never fired. Variants whose
  symptom comes from CPU throttling may behave differently here than on machine A.

## Manifest JSON

```json
{
  "commits": {
    "cluster_sync": "ddcd3121ae60bcbd25e85bef72d5ab9ac5267f11",
    "main": "ddcd3121ae60bcbd25e85bef72d5ab9ac5267f11"
  },
  "docker": {
    "amd64_emulation": "rosetta",
    "arch": "aarch64",
    "cpu_limit": 6,
    "engine": "Docker Desktop",
    "memory_limit_bytes": 12526833664,
    "server_version": "29.10.1"
  },
  "host": {
    "cpu_model": "Apple M4 Pro",
    "cpus": 12,
    "os_version": "macOS 27.0.1",
    "platform": "darwin/arm64",
    "ram_bytes": 25769803776,
    "wsl": false
  },
  "node": {
    "arch": "arm64",
    "container_runtime": "containerd://2.3.4",
    "image": "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed",
    "image_id": "sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed",
    "kubelet": "v1.36.4"
  },
  "pod_images": [
    {
      "image": "docker.io/jaegertracing/jaeger:2.23.0",
      "image_id": "docker.io/jaegertracing/jaeger@sha256:3823829974ccfc2485d2e48b165579091f32295022ae80ca49704e2f4834116e"
    },
    {
      "image": "docker.io/kindest/kindnetd:v20260820-69b56db7",
      "image_id": "sha256:8e13ccc0aaa682502a49e5f98b88acf75fbf5f724875058b3e7a78b1f38a11e7"
    },
    {
      "image": "docker.io/kindest/local-path-provisioner:v20260820-69b56db7",
      "image_id": "sha256:0771a8a05619f4bb6f4c8484f942f509b21a04ebe56ee26d17a3006e250bfd46"
    },
    {
      "image": "docker.io/library/redis:7.4.12-alpine",
      "image_id": "docker.io/library/redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
    },
    {
      "image": "docker.io/otel/opentelemetry-collector-contrib:0.165.0",
      "image_id": "docker.io/otel/opentelemetry-collector-contrib@sha256:e40d61f10c9a617cca1ffd1be4d7e2b3a4b0f0001798ff07e58cabe82e618cea"
    },
    {
      "image": "quay.io/prometheus-operator/prometheus-config-reloader:v0.95.2",
      "image_id": "quay.io/prometheus-operator/prometheus-config-reloader@sha256:cc74ddedad4ab1c49446971f6d51302ad4303d8660a2018af925c7f62c114304"
    },
    {
      "image": "quay.io/prometheus-operator/prometheus-operator:v0.95.2",
      "image_id": "quay.io/prometheus-operator/prometheus-operator@sha256:7986c2afa118c9dea07d01c5e1a29555824582e92f6ee8607591d1a7178acf29"
    },
    {
      "image": "quay.io/prometheus/alertmanager:v0.35.0",
      "image_id": "quay.io/prometheus/alertmanager@sha256:5f6e66c01bd610aef6dd671642a52eee775fd3a89bd8788ebada33efaf373d10"
    },
    {
      "image": "quay.io/prometheus/prometheus:v3.16.0-distroless",
      "image_id": "quay.io/prometheus/prometheus@sha256:9764044e09eb2c9e1abdb12d0f0188d4efb7384b0262d3c080f0fc59045c89ba"
    },
    {
      "image": "registry.k8s.io/coredns/coredns:v1.14.2",
      "image_id": "sha256:fe81a497e85f174f8d7d5739d14f5184141f4e80596977ff8f838d7062fecf02"
    },
    {
      "image": "registry.k8s.io/etcd:3.6.8-0",
      "image_id": "sha256:6da6ea097b38456d060e6abd1a262e031a62a7fc7b8d8ea29ac2c76e49ac188b"
    },
    {
      "image": "registry.k8s.io/kube-apiserver-arm64:v1.36.4",
      "image_id": "docker.io/library/import-2026-08-26@sha256:1e705e152ef60f375a22cf792bc96e71942be0f43e2ef00e3cf0f57be144a68b"
    },
    {
      "image": "registry.k8s.io/kube-controller-manager-arm64:v1.36.4",
      "image_id": "docker.io/library/import-2026-08-26@sha256:e72d21824c5b3ff23376289a8a8cec63043de06a7902da482211aedf50c6775c"
    },
    {
      "image": "registry.k8s.io/kube-proxy-arm64:v1.36.4",
      "image_id": "docker.io/library/import-2026-08-26@sha256:d8e079fb2411010464dae6f0eea518414a1872af0161512c26c6bd793db07171"
    },
    {
      "image": "registry.k8s.io/kube-scheduler-arm64:v1.36.4",
      "image_id": "docker.io/library/import-2026-08-26@sha256:f719939bb026b62676a012cbb3046e055be22cbb6ff10d077a0c6b609824c98f"
    },
    {
      "image": "registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0",
      "image_id": "registry.k8s.io/kube-state-metrics/kube-state-metrics@sha256:42cfe3723a5f058171c627537fb57a3ea0f26e4380fa18555a95cb1a1b4cfc5b"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/adservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/adservice@sha256:7b26b5ea1a6472ca62b3c20c6f6ac12dd1fbcf18ba596a2c174982bcccdfc0c8"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/cartservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/cartservice@sha256:e5310c2aa45732e351c55c88051700d958dc7ed2693e66405fc6c70cf080109e"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/checkoutservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/checkoutservice@sha256:f0e72ff7b438dd2e8776fb142d5132cfa5ba02c523466f1491270c576412d33f"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/currencyservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/currencyservice@sha256:c581681bbf9abec8563e520aac3f3dbe3e7498853b6eb263193bc80c87e42f74"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/emailservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/emailservice@sha256:1142813191b50f7e74bd1d8957d3b272496e9648b745d2c9914752b94356eade"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/frontend:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/frontend@sha256:e1cbd4561d3c9d27497dc0e8b1c12da194c4bf2ea82648f58bf38f073698f483"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/loadgenerator:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/loadgenerator@sha256:f86f07c0da48bc00e7843e060b6811b56b1ad8a184d3962f5e80e15f42370cc8"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/paymentservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/paymentservice@sha256:e1ff27c553f7e0c31f4a10f1950ec0ee34cd41d77dd819b1fcfa139273891602"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/productcatalogservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/productcatalogservice@sha256:ba573405e9b03ea29970185eeaf0a9de9db7400b9104695e39d4dfc0fb651cb5"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/recommendationservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/recommendationservice@sha256:69291992f5511e9199d08c24a3ceb6470b39461933304fbdad1c7ddfc7358fd9"
    },
    {
      "image": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/shippingservice:v0.10.7",
      "image_id": "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/shippingservice@sha256:3984397422ef1b45bd8a7c6736f935f4b6a41a1724ea39f9563b26733ed633e4"
    }
  ],
  "practice_incident_seconds": 676,
  "schema_version": "0.1",
  "tools": {
    "helm": "v3.22.1+gd6c1a0e",
    "kind": "v0.33.0",
    "kubectl_client": "v1.36.1"
  }
}
```
