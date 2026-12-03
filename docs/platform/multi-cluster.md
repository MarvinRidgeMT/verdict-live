# Several clusters on one machine (cluster slots)

Every run is bound by wall-clock time (alert timers, quiet gaps, model time), not by CPU, so a laptop that runs one kind cluster sits mostly idle. A **cluster slot** is one more independent copy of the whole system under test on the same machine: its own kind cluster, git worktree, ports, lock, receiver, `runs/`, `results/`, `faults/.runs/` and audit log. Each slot is a separate eval "machine" (M1).

| Slot | Cluster | Context | Port offset | Frontend | Prometheus | Alertmanager | Jaeger | OTLP gRPC/HTTP | Receiver | Approval | Lock |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `verdict` | `kind-verdict` | 0 | 8080 | 9090 | 9093 | 16686 | 4317/4318 | 9095 | 8787 | `/tmp/verdict-cluster.lock` |
| 2 | `verdict-2` | `kind-verdict-2` | 100 | 8180 | 9190 | 9193 | 16786 | 4417/4418 | 9195 | 8887 | `/tmp/verdict-cluster-verdict-2.lock` |
| 3 | `verdict-3` | `kind-verdict-3` | 200 | 8280 | 9290 | 9293 | 16886 | 4517/4518 | 9295 | 8987 | `/tmp/verdict-cluster-verdict-3.lock` |

Slot *n* (2–9) uses offset `100*(n-1)`. Slot 1 is whatever checkout already drives `kind-verdict`; nothing here changes it.

## One knob per slot

- `VERDICT_CLUSTER` (default `verdict`): the kind cluster. The context is `kind-$VERDICT_CLUSTER`. Only `verdict` and `verdict-<digit>` are accepted, so the context allowlist is exactly `kind-verdict` or `kind-verdict-<digit>`.
- `VERDICT_PORT_OFFSET` (default `0`): added to **every** host port in the table.

The mapping lives in two mirrored places, checked against each other by `verdict_common/tests/test_cluster_slots.py`:

- Python: `verdict_common.cluster` (`cluster_name()`, `kube_context()`, `context_allowed()`, `host_port(name)`, `lock_path()`, `slot_url(url)`). Every module that used to hard-code `kind-verdict` or a port now calls these.
- Shell: `scripts/cluster-env` (sourced by `scripts/lib.sh`, `cluster-context-check`, `webhook-url.sh`, `make-kubeconfigs.sh`; `scripts/cluster-env context|port <name>` for make).

A slot's worktree keeps its values in `.env.cluster` (git-ignored). Both sides read it for any value not already in the environment, so **any command run inside a slot's worktree acts on that slot**, through make or not. With no `.env.cluster` and no variables set, everything is exactly the single-cluster default (tests prove it: `test_defaults_are_the_single_cluster_values`, `test_default_slot_config_is_unchanged`, `tests/platform/test_lib_ports.py`).

Config files (`agent/config.yaml`, `integration/config.yaml`) keep naming the default ports; `slot_url()` / `integration.config.slot_ports()` move a loopback URL on a base port (and the receiver's `--port 9095`) by the offset at load time. Their bytes, and so the pre-registration hashes, do not change.

## Safety

- **The global kubeconfig is never touched by a slot.** kind normally writes the new context into `~/.kube/config` and switches `current-context` to it. Slot 1's lock checks `kubectl config current-context == kind-verdict` every time it is taken (the Tier 1 batch takes it once per variant), so a switch would stop slot 1. Each extra slot therefore has its own kubeconfig file, `~/.kube/kind-verdict-<n>.yaml` (`KUBECONFIG` in `.env.cluster`); `kind-create.sh` and `cluster-down.sh` refuse to run for an extra slot unless `KUBECONFIG` points at such a file (`require_slot_kubeconfig`).
- Cluster-changing commands still go through `scripts/with-cluster-lock` / `cluster_lock()`; the lock is per slot, and its pinned kubeconfig holds only that slot's context.
- The Alertmanager webhook points at the slot's own receiver (`scripts/webhook-url.sh` → `host.docker.internal:9095+offset`), so incidents never cross slots.
- `incident.schema.json`'s `cluster.context` accepts `kind-verdict` or `kind-verdict-<digit>` (it was the constant `kind-verdict`; widening, so `schema_version` is unchanged).
- Audit logs: slot 1 keeps `platform/audit/` in the main checkout; slot *n* writes `platform/audit/verdict-<n>/` (git-ignored).
- `.secrets/` is **per slot** (not a symlink): `make kubeconfigs` writes the four account kubeconfigs there, and a shared directory would let slot 2 overwrite slot 1's tokens. The cluster-independent keys (`*.key`: eval API key, verify signing key) are copied (0600) from `SLOT_SECRETS_FROM`; `.env` (SIE key) is symlinked. `verdict_common.signing` refuses a symlinked key, hence the copy; one signing key across slots means one public key checks every slot's signed results.

## Commands

```bash
make cluster-slot N=2          # worktree .claude/worktrees/cluster-2 (branch slot/cluster-2), cluster, kubeconfigs, receiver
make cluster-slots             # every slot: context, frontend port, receiver health, lock holder
make cluster-slot-down N=2     # stop slot 2's receiver and delete its cluster (keeps worktree, runs/, results/)
```

`make cluster-slot` cuts the slot's branch from `SLOT_BASE` (default: HEAD of the checkout you run it from), copies keys from `SLOT_SECRETS_FROM` (default: the main checkout; it also reuses that checkout's verified `.tools/bin` instead of downloading kind and helm), runs `uv sync`, `make cluster-up`, `make kubeconfigs` and `make incident-receiver-bg` inside the slot with only that slot's settings in the environment. It is idempotent. Inside a slot's worktree every usual target works unchanged (`make status`, `make urls`, `make e2e`, `make kubeconfigs`, `python -m verdict_eval ...`).

To bring a slot's code up to date: `git -C .claude/worktrees/cluster-<n> merge <branch>` (the slot branch carries its own fault commits, so merge, don't reset), then restart its receiver (`make incident-receiver-stop incident-receiver-bg` in that worktree).

## inotify limits

kind's known-issues page (<https://kind.sigs.k8s.io/docs/user/known-issues/#pod-errors-due-to-too-many-open-files>) says several clusters can exhaust `fs.inotify.max_user_watches` / `max_user_instances` and recommends at least 524288 / 512. On machine A the Docker Desktop VM (kernel 7.0.12-linuxkit) already has **1048576 / 8192** (read with `docker exec verdict-control-plane cat /proc/sys/fs/inotify/max_user_watches /proc/sys/fs/inotify/max_user_instances`), so nothing was changed. If another machine reports less, raise it inside the VM without restarting Docker, using the already-pulled node image (no download):

```bash
docker run --rm --privileged --entrypoint sysctl kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed -w fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512
```

This lasts until Docker Desktop restarts.

## Measured on machine A

Machine A: Apple M5 Pro, 18 CPUs, 48 GB RAM, macOS 26.5; Docker Desktop 29.7.2 with 18 CPUs and 23.4 GiB. Slot 1 had been running the Tier 1 train batch all day; slots 2 and 3 were created at 19:24 and 19:29 while it ran.

**Bring-up** (`make cluster-slot`, all green): slot 2 in 261 s, slot 3 in 174 s (`make cluster-up` part). The global kube context stayed `kind-verdict` throughout (checked before and after each create).

**RAM and CPU per cluster**, `docker stats`, 10 samples over ~60 s at 19:32 (all three up, slot 1's batch running, slots 2–3 idle):

| Node container | CPU mean (max) | RAM mean |
|---|---|---|
| `verdict-control-plane` (slot 1, up since the morning) | 17.4% (23.4%) | 4.58 GiB |
| `verdict-2-control-plane` (fresh) | 20.0% (30.0%) | 2.87 GiB |
| `verdict-3-control-plane` (fresh) | 19.9% (28.5%) | 2.56 GiB |
| **Total** | **57% of 1800%** | **10.0 GiB of 23.4 GiB (13.4 GiB free)** |

Right after the concurrent practice incidents (19:40): 4.45 / 3.01 / 2.80 GiB. CPU is never the limit (~3% of the machine). The VM reports 13.9 GiB available (`free -m` in a node).

**No 4th slot.** Free Docker memory today (13.4 GiB) is above the 6 GiB rule, but a slot grows: slot 1 sits at ~4.6 GiB after a day of runs (Prometheus TSDB, logs) against ~2.7 GiB fresh. Four slots at that steady state need ~18.3 GiB, leaving ~5.1 GiB: under 6 GiB. Re-measure with `docker stats` after a night of runs before adding one.

**Practice incident on slots 2 and 3 at the same time, while slot 1 ran its batch** (`make e2e AGENT=real FAULT=oom-cart-fast` started together at 19:35:25; at 19:35:28 all three locks were held: slot 1's by a Tier 1 variant, slots 2–3's by the two e2e runs). Times are local (EST):

| Run | Where | Inject | Inject → incident built (alert fired + 30 s settle) |
|---|---|---|---|
| 6 runs, 15:05–15:59 | slot 1 alone (earlier today, `live-gate-main/results/e2e/`) | 8.9–28.0 s | 150.4, 150.4, 152.4, 152.6, 170.7 s (median 152.4 s); one 300 s timeout was the earlier run's alert tail (requests.md, Dec 2) |
| `run-5365fbce4564` | slot 2, concurrent | 21.7 s | **180.4 s** |
| `run-27ffe204477e` | slot 3, concurrent | 5.4 s | **154.4 s** |

Each slot's alert reached only its own receiver (incidents `inc-62ab8b514b8a` in slot 2's `runs/`, `inc-be1dc56d938a` in slot 3's; slot 1's receiver saw neither). Evidence ran (SIE on, 7 and 8 facts). The fault timing shift is at most +28 s over the single-cluster median (+10 s over its slowest run), against the variant's `timeout_s: 600` and the e2e deadline of 300 s, so **no fault's timing moves enough to miss its timeout; families do not need to stay on one slot** (one sample per slot; recheck with the Tier 1 batch's per-run times once slots 2–3 run variants).

Both runs then stopped at the agent, exactly as slot 1's own `AGENT=real` runs did at 15:23 and 15:33 today: Tier 1's `claude -p` call fails as `infra` (exit 3). The pre-registered route is `api`, and `make e2e` passes the agent no `ANTHROPIC_*` variables (`integration/e2e.py` `COMPONENT_ENV_KEYS`), so this is independent of slots. Inject, alert, incident, evidence, clear and status-after all passed on both slots.

## Tier 1 train batch across slots

`verdict_eval.tier1_gate` already takes variants on stdin, an `--out` directory, and saves `tier1-gate-labels.json` there after every run. Each slot runs it in its own worktree with its own `--out` (so no two slots write one file), then `verdict_eval.tier1_shards merge` unions the label files (refusing any run id with two different labels) and links every slot's run directories into one `runs/`:

```bash
uv run python -m verdict_eval.tier1_shards split --shards 2 --out-dir results/t1-shards < results/t1-train-rest.txt
uv run python -m verdict_eval.tier1_shards merge --slot <checkout>:<out> --slot ... --out results/tier1-train-merged
make evidence-calibrate-tier1 EV_RUNS=results/tier1-train-merged/runs EV_LABELS=results/tier1-train-merged/tier1-gate-labels.json
```

Variant ids only ever travel in files (stdin, shard files), never on a command line.

## Held-out eval across slots

Each slot is one eval machine. `plan-shards` takes `--machines <total>` and, new, `--weights` (measured relative speed per machine; without it the plan is byte-identical to before). Run `scripts/machine-manifest.sh` in each slot; `check-machines` must pass (same git SHA and hashes; the slot's kind node name is read from `VERDICT_CLUSTER`). `max_usd` is split per machine as before, the runner records `machine` per run, and the report shows time metrics per machine, so contention between slots shows up there. See `docs/eval/machines/machine-a2.md` and `machine-a3.md`.
