# Handoff: anish/fixtest — P7 fix-test copies, offline half (2026-11-30)

Spec: `~/Downloads/P7-fix-test-copies.md` (approved; not in the repo). Plan: `docs/plans/anish-fixtest.md`.
Scope for this session (Anish, 2026-11-30): **offline only** — patch parsing, scope refusal and shadow rendering, with unit tests. No cluster. Handoff + draft PR, then stop. P7 is first on the cut list.

## Status

- DONE: `verify/shadow/patchfile.py` — validates the agent's diff (paths, structural changes, binary, size). Verified by `verify/shadow/tests/test_patchfile.py`.
- DONE: `verify/shadow/manifests.py` — reads `platform/manifests/` at a Git rev (`git ls-tree` + `cat-file`, regular files only), applies the diff with `git apply` in an empty temp dir, parses YAML with a safe loader that refuses aliases. Verified by `test_manifests.py`.
- DONE: `verify/shadow/scope.py` — testable vs refused, with a reason starting `not testable on a copy: `. One test per refused kind. Verified by `test_scope.py`.
- DONE: `verify/shadow/render.py` — the copy's objects (Deployment, ConfigMap copies, throwaway redis). Verified by `test_render.py`.
- DONE: `verify/shadow/prepare.py` — `prepare_fixtest()` chains the above; bad input never raises. Verified by `test_prepare.py`.
- NOT STARTED (live half, needs P1 + P3 merged and the cluster): spec steps 2 and 4–8 — namespace check, synthetic probe traffic, apply with `.secrets/shadow.kubeconfig` under the cluster lock, scoped checks (Ready for the window, no restarts, no OOMKilled, probe ≥95%, memory headroom), `runs/<incident_id>/fixtest.json` + run-log lines (component `verify`, tool `fixtest`), teardown in `finally` + `make shadow-clean`, `python -m verify shadow`, `verify.shadow.test(...)`, production-untouched check, RAM in `docs/platform/ram.md`, timing, `contracts/README.md` entry agreed with Sid, live pytest.

## Decisions

- **Code lives in `verify/shadow/`, tests in `verify/shadow/tests/`.** Why: P3 owns `verify/` top-level modules (`config.py`, `kube.py`, `__main__.py`, ...) and `verify/tests/`; a subpackage avoids merge conflicts. When P3 lands, reuse `verify.config` (paths, `SHADOW_NAMESPACE`, `manifests_repo()`) and `verify.kube.Kube("shadow")` instead of duplicating them.
- **Security allowlist on what a fix may change** (beyond the spec's refusal list). Why: the copy runs the agent's patch in the cluster *before* human approval, so a patch must not be able to run arbitrary code there. Allowed: per container `resources`, `env`, `readinessProbe`/`livenessProbe`/`startupProbe` (no `exec`), `image` (same repository; tag/digest only); ConfigMap `data`; `verdict/*` template annotations (restart bumps). Refused: everything else (command/args, hostNetwork, volumes, securityContext, initContainers, envFrom changes, Secret refs, rollout-only changes such as replicas/strategy).
- **Rollout-only changes are refused** ("a fresh single-replica copy can't exercise them"). Why: a new copy never performs a rolling update, so a wrong strategy fix would pass. Rollout fields alongside a container change are ignored (the copy forces replicas 1).
- **Copy label is `verdict/copy=<id>`, id from `new_id("copy")`.** Why: P2's no-leak rule bans `test` (and other fault words) in anything that reaches the cluster, and the agent's reader account can list pods in every namespace. `verdict/fixtest` would contain `test`.
- **Address rewriting applies only to env vars / ConfigMap keys ending in `_ADDR` whose value is `host:port` with a dotless host.** `redis-cart` → `redis-cart-shadow:<port>` (same namespace), everything else → `<host>.boutique.svc.cluster.local:<port>`. Dotted values (e.g. `otel-collector.monitoring:4317`) and `localhost` are untouched.
- **Tracing is off in the copy** (`ENABLE_TRACING=0`, recorded as a substitution). See open question 2, now decided.
- **Requests = min(patched, original HEAD) per resource; limits keep the patch.** If the original had no request for a resource, the copy requests nothing for it (never more than the original).
- **The copy gets no service-account token** (`serviceAccountName` removed, `automountServiceAccountToken: false`). Why: the per-service ServiceAccounts don't exist in `verdict-shadow`, and the shadow Role can't create them.
- **Fixture manifests** (`verify/shadow/tests/fixtures/manifests/`) are modelled on Online Boutique **v0.10.7** (P1's pin in its in-progress `platform/versions.env`) in P1's planned layout (one file per service, `cartservice-config` with `REDIS_ADDR`). Re-check them against P1's real manifests once merged.

## Open questions for the live half (decide before building it)

1. **Drift faults.** P2 injects half the variants as `drift` (live `kubectl patch`, no commit). The spec renders the copy from Git HEAD, which doesn't contain a drift fault, so a *wrong* fix passes on the copy. Proposal: compare the live target with HEAD before testing; if they differ, mark the result with a note ("live state differs from Git; the copy tests the Git version") or treat as not testable.
2. ~~**Tracing from the copy.**~~ **Decided by Anish 2026-11-30, done in `c754fd4`:** the copy runs with `ENABLE_TRACING=0` (a literal, `configMapKeyRef` or `envFrom` switch is overridden by an explicit env entry), recorded in `ShadowBundle.substitutions` as `tracing off: ENABLE_TRACING=0 on container <name>`. Why: otherwise the copy's spans carry the real `service.name` and a failing copy could raise production `HighErrorRate` mid-incident. `COLLECTOR_SERVICE_ADDR` is left as is: every v0.10.7 service reads it only when `ENABLE_TRACING == "1"` (verified 2026-11-30 by reading `src/frontend/main.go` `initTracing`, `src/checkoutservice/main.go`, `src/productcatalogservice/server.go`, `src/currencyservice/server.js`, `src/paymentservice/index.js`, `src/emailservice/email_server.py`, `src/recommendationservice/recommendation_server.py` at tag v0.10.7). An earlier draft of this note proposed dropping `COLLECTOR_SERVICE_ADDR`; that was wrong-headed (unneeded, and a deviation from "same env").
3. **Production-untouched check.** `resourceVersion` changes on status-only updates (e.g. the faulty Deployment's pods restarting during the test), so a strict resourceVersion comparison would flake. Proposal: compare `metadata.generation` + `verdict/commit` for Deployments, `resourceVersion` for ConfigMaps/Services/NetworkPolicies.
4. **Throwaway redis RAM.** It copies production redis requests (70m / 200Mi). Measure live; lower if the budget needs it (requests may go down, never up).
5. **Lock re-entrancy.** `cluster_lock()` is not re-entrant (a second `flock` on a new fd in the same process blocks). If Sid's pipeline already holds the lock when calling `verify.shadow.test`, give `test()` a `hold_lock: bool = True` parameter.
6. **Probe traffic plan (researched, not built).** grpcurl image `fullstorydev/grpcurl:v1.9.3-alpine` (latest published image, Docker Hub, checked 2026-11-30) with `demo.proto` (package `hipstershop`, from microservices-demo v0.10.7) + `grpc/health/v1/health.proto` mounted from a ConfigMap, so no server reflection is needed. All v0.10.7 gRPC services use native `grpc:` probes, so `grpc.health.v1.Health/Check` works. Read RPCs: ProductCatalogService/ListProducts, CurrencyService/GetSupportedCurrencies, CartService/GetCart, RecommendationService/ListRecommendations, ShippingService/GetQuote, AdService/GetAds; health-only for payment, email and checkout (writes). Frontend: GET `/_healthz`, `/`, `/product/OLJCESPC7Z` (busybox wget in the alpine image). Per-call deadline (default 1s) so injected latency shows up as failures.

## Changes

Branch `anish/fixtest` (from `origin/main`). Commits: see `git log --oneline origin/main..anish/fixtest`. Draft PR: (filled in below once opened).

## Verification

- `make test`: all unit tests pass (count in the PR). `make lint`: clean.
- UNVERIFIED: anything against a real cluster; whether P1's real manifests match the fixture layout; whether `git apply` behaves the same on the Linux CI image (only run on macOS).

## Blockers

- Live half: blocked on P1 (`anish/cluster`) and P3 (`claude/rbac-verify-undo-…`) merging into `main`, and on `make status` green. Unblocked by: both PRs merged + Anish saying go.

## Next action

```bash
git fetch && git switch anish/fixtest && git merge origin/main
uv run pytest verify/shadow -q   # re-run against P1's real manifests: point a test at platform/manifests/
```
Then answer the open questions above with Anish and start the live half at spec step 2 (namespace check) in a new `verify/shadow/run.py`.
