# Eval machine A2: cluster slot 2 on Anish's Mac

Measured 2026-12-02 on branch `anish/multi-cluster`. Machine A runs three cluster slots side by side
(`docs/platform/multi-cluster.md`); each slot is its own eval machine: `machine-a1` is the original
`verdict` cluster, this is `machine-a2`. Regenerate the JSON at the bottom from the slot's worktree
with `scripts/platform-facts.sh`.

## Slot

| Item | Value |
|---|---|
| Worktree | `.claude/worktrees/cluster-2` (branch `slot/cluster-2`), settings in its `.env.cluster` |
| Cluster / context | `verdict-2` / `kind-verdict-2` (kubeconfig `~/.kube/kind-verdict-2.yaml`, never `~/.kube/config`) |
| Port offset | 100: frontend 8180, Prometheus 9190, Alertmanager 9193, Jaeger 16786, OTLP 4417/4418 |
| Incident receiver | :9195 (`make incident-receiver-bg` in the worktree); Alertmanager webhook `http://host.docker.internal:9195/alerts` |
| Approval page | :8887 |
| Lock | `/tmp/verdict-cluster-verdict-2.lock` |
| Audit log | main checkout `platform/audit/verdict-2/kube-apiserver-audit.log` |
| `.secrets/` | own directory: own account kubeconfigs (`make kubeconfigs`), eval key and verify signing key copied from slot 1 (same signing key on every slot) |

## Machine (shared by A1, A2, A3)

| Item | Value |
|---|---|
| Host | Apple M5 Pro, 18 CPUs, 48 GiB RAM, macOS 26.5, darwin/arm64 |
| Docker | Docker Desktop 29.7.2, 18 CPUs, 23.4 GiB, amd64 emulation: rosetta |
| Node image | `kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed` (the pinned digest) |
| Contention | three clusters share the Docker VM: 10.0 GiB of 23.4 GiB and ~57% of 1800% CPU in total with all three up; this slot 2.87 GiB, 20% CPU mean (fresh, idle) |
| inotify | `max_user_watches` 1048576, `max_user_instances` 8192 (above kind's 524288 / 512; unchanged) |

`scripts/platform-facts.sh` output is identical for A2 and A3 except `commits` (each slot's own fault
commits); 27 pod images.

## Bring-up

`make cluster-slot N=2`: `make cluster-up` all green in 261 s, then `make kubeconfigs` and the receiver.
`make urls` on this slot: frontend, Alertmanager, Jaeger and the receiver `/healthz` return 200,
Prometheus 302 (redirect to `/graph`, same as slot 1); the approval page answers only while
`python -m agent.gate.approve_server` runs.

## Practice incident

| Item | Value |
|---|---|
| Command | `make e2e AGENT=real FAULT=oom-cart-fast`, started 19:35:25 together with the same command on the other extra slot, while slot 1 ran a Tier 1 train variant |
| Run | `run-5365fbce4564`, incident `inc-62ab8b514b8a` (this slot's receiver only) |
| Inject | 21.7 s |
| Inject → incident built | **180.4 s** (single cluster, same fault, slot 1 today: 150.4–170.7 s, median 152.4 s; `timeout_s` 600) |
| Evidence | real, SIE on: 6.5 s, 7 facts |
| Agent | exit 3: Tier 1 `claude -p` failed as `infra`. Same on slot 1 (15:23, 15:33 today): `make e2e` gives the agent no `ANTHROPIC_*` variables while the pre-registered route is `api`. Not slot-specific |
| Clear, status after | ok, all green |

## Eval manifest

`scripts/machine-manifest.sh --split train` taken on A2 and A3 at the same moment: identical apart from
`recorded_at` and `host` (`diff <(jq -S 'del(.recorded_at, .host)' a2.json) <(jq -S 'del(.recorded_at, .host)' a3.json)`
empty). For the held-out run, put every slot on the pre-registration commit first (handoff
`docs/handoffs/anish-multi-cluster-2026-12-02.md` (b)).

## Platform facts JSON

```json
{
  "commits": {
    "cluster_sync": "897c048a3358130890b239b53d6ec3927e269836",
    "main": "98db1ec76f8545a9f85c6a67430e7d3ebe07d5e8"
  },
  "docker": {
    "amd64_emulation": "rosetta",
    "arch": "aarch64",
    "cpu_limit": 18,
    "engine": "Docker Desktop",
    "memory_limit_bytes": 25157324800,
    "server_version": "29.7.2"
  },
  "host": {
    "cpu_model": "Apple M5 Pro",
    "cpus": 18,
    "os_version": "macOS 26.5",
    "platform": "darwin/arm64",
    "ram_bytes": 51539607552,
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
  "practice_incident_seconds": null,
  "schema_version": "0.1",
  "tools": {
    "helm": "v3.22.1+gd6c1a0e",
    "kind": "v0.33.0",
    "kubectl_client": "v1.36.1"
  }
}
```
