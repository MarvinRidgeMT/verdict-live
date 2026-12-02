# Handoff: anish/fixtest — P7 fix-test copies, offline half (2026-11-30 → 2026-12-01)

Spec: `~/Downloads/P7-fix-test-copies.md` (approved; not in the repo). Plan: `docs/plans/anish-fixtest.md`.
Scope set by Anish on 2026-11-30: **offline only**. That means patch parsing, scope refusal and shadow rendering, with unit tests. No cluster. End with a handoff and a draft PR, then stop. P7 is first on the cut list.

## Status

- DONE, verified by unit tests (`uv run pytest verify/shadow -q`), never run against a cluster:
  - `verify/shadow/patchfile.py`: validates the agent's diff (paths, structural changes, binary hunks, size).
  - `verify/shadow/manifests.py`: reads `platform/manifests/` at a Git revision (regular files only), applies the diff with `git apply` in an empty temp dir, and parses YAML safely (aliases and duplicate keys refused).
  - `verify/shadow/scope.py` + `guards.py`: decides testable or refused. Every refusal reason starts `not testable on a copy: `.
  - `verify/shadow/render.py`: builds the copy's objects (Deployment, ConfigMap copies, throwaway redis).
  - `verify/shadow/prepare.py`: `prepare_fixtest()` chains the above. It never raises; an unexpected error becomes a logged refusal.
  - `verify/shadow/untouched.py`: pure snapshot comparison for the production-untouched check.
- NOT STARTED (the live half; needs P1 and P3 merged and the cluster). These are spec steps 2 and 4–8:
  - check that namespace `verdict-shadow` exists
  - synthetic probe traffic
  - apply with `.secrets/shadow.kubeconfig` under `cluster_lock()`
  - scoped checks: Ready for the window, no restarts, no OOMKilled, probe success ≥95%, memory headroom
  - `runs/<incident_id>/fixtest.json` and run-log lines (component `verify`, tool `fixtest`)
  - teardown in `finally`, plus `make shadow-clean`
  - `python -m verify shadow` and `verify.shadow.test(...)`
  - read production snapshots from the cluster for `untouched.py`
  - RAM numbers in `docs/platform/ram.md` and test timing
  - a `contracts/README.md` entry agreed with Sid
  - `@pytest.mark.live` tests

## Decisions

- **Code lives in `verify/shadow/`, tests in `verify/shadow/tests/`.** Why: P3 owns the top-level `verify/` modules and `verify/tests/`. The layout from #2 puts tests in `<package>/tests/`. When P3 lands, reuse `verify.config` (`SHADOW_NAMESPACE`, `manifests_repo()`, `kubeconfig_for("shadow")`) and `verify.kube.Kube("shadow")` instead of duplicating them.
- **Security allowlist on what a fix may change.** This goes beyond the spec's refusal list. Why: the copy runs the agent's patch in the cluster before human approval.
  - Allowed: per container, `resources`, `env`, the three probes, and `image` (same repository, tag or digest only); ConfigMap `data`; `verdict/*` template annotations.
  - Refused: everything else (command/args, securityContext, volumes, volumeMounts, lifecycle, initContainers, envFrom changes, Secret references).
  - Also refused: probes using `exec` or setting `host` (SSRF), and env vars or ConfigMap keys that inject code (`guards.py`). That env list is a denylist and can never be complete.
  - Also refused: duplicate or malformed containers and env entries (fail closed), and fixes that only bump annotations, because the copy would test Git HEAD unchanged.
- **Rollout fields (replicas, strategy, …) are always refused.** Why: the copy always runs 1 replica, so `replicas: 0` plus an env tweak would otherwise "pass". An earlier version only refused rollout-only changes; Codex round 1 showed that was unsafe.
- **Copy label is `verdict/copy=<id>`, with the id from `new_id("copy")`.** Why: P2's no-leak rule bans `test` in anything that reaches the cluster, and the agent's reader account can list pods in every namespace. The plan records the rename.
- **Service addresses:** env vars and ConfigMap keys ending in `_ADDR` whose value is `host:port` with a dotless host are qualified to `<host>.boutique.svc.cluster.local:<port>`. Dotted values and `localhost` are left alone.
- **Production redis is never reachable.**
  - `REDIS_ADDR` must be a hostname form we can redirect (`h`, `h.boutique`, `h.boutique.svc`, `h.boutique.svc.cluster.local`, with a port). This applies wherever the value comes from: a literal, a `configMapKeyRef` under any key name (resolved to a checked literal), or `envFrom`.
  - `redis-cart` in any of those forms becomes `redis-cart-shadow`. Any other host is kept, qualified, so a wrong-host fix still fails.
  - IPs, trailing-dot names and foreign domains are refused.
  - A final guard refuses to render if any form of `redis-cart` is left anywhere in the copy.
- **Tracing is off in the copy.** Decided by Anish 2026-11-30, commit `c754fd4`. The copy gets an explicit `ENABLE_TRACING=0`, which overrides a literal, a `configMapKeyRef` or an `envFrom` key, and it's recorded in `ShadowBundle.substitutions`. `COLLECTOR_SERVICE_ADDR` is left as is: every v0.10.7 service reads it only when tracing is on. Verified 2026-11-30 by reading `initTracing` and the env checks in the frontend, checkout, productcatalog, currency, payment, email and recommendation sources at tag v0.10.7.
- **Requests:** per resource, the copy's request is min(patched effective request, original effective request). "Effective" means the request, or else the limit, because Kubernetes uses the limit when no request is set. Requests are always written out explicitly, and a resource the original never reserved gets `"0"`. Limits keep the patch's values.
- **Production-untouched check uses generation.** Decided by Anish 2026-12-01.
  - Objects with `metadata.generation` are compared by generation, so status churn such as a crash-looping pod is not a false alarm. Objects without one (ConfigMaps) are compared by resourceVersion.
  - Also compared: `verdict/commit`, `uid` (catches delete-and-recreate) and a digest of labels and annotations. Generation doesn't move when those change. Added after Codex round 1; none of them change on status updates.
- **Drift faults are refused.** Decided by Anish 2026-12-01. If the live target differs from Git HEAD, the copy would test the wrong thing, so the result is not testable. Implemented in the live half; see open question 1.
- **The copy gets no service-account token.** The per-service ServiceAccounts don't exist in `verdict-shadow`, and the shadow Role can't create them.
- **Fixture manifests** (`verify/shadow/tests/fixtures/manifests/`) are modelled on Online Boutique **v0.10.7** in P1's planned layout. P1's PR #8 is now open; compare the fixtures against its real manifests once it merges.

## Open questions for the live half

1. ~~**Drift faults.**~~ Decided by Anish 2026-12-01: **refuse.** P2 injects about half the variants as `drift`: a live `kubectl patch` with no commit. The copy is rendered from Git HEAD, which doesn't contain a drift fault, so a *wrong* fix would pass on the copy. Before testing, the live half compares the live target Deployment and the ConfigMaps it reads with their HEAD versions. If any differ, or live can't be read, the result is not testable, with the reason `not testable on a copy: live <Kind> <name> differs from Git HEAD; the copy would test the Git version`. ~~Proposed method, not yet tried: `kubectl diff --server-side` …~~ **Correction 2026-12-01:** `kubectl diff` was the wrong method. It misses drift that *adds* fields Git doesn't set (both server-side and client-side apply leave fields owned by other writers alone, and P2's drift uses `kubectl patch --type=json` with add ops), and its dry-run needs patch rights. Built instead in `verify/shadow/drift.py` on `anish/fixtest-live`: Git's fields must have the same values live, and every field in `managedFields` must be one Git sets. See `docs/handoffs/anish-fixtest-live-2026-12-01.md`.
2. **Throwaway redis RAM.** The stand-in copies production redis requests (70m / 200Mi). Measure it live and lower it if the budget needs; requests may go down, never up.
3. ~~**Lock re-entrancy.**~~ Resolved upstream by #5 (merged 2026-12-01): nested `cluster_lock()` calls re-enter via `VERDICT_CLUSTER_LOCK_HELD`.
4. **Probe traffic plan (researched, not built).**
   - Image `fullstorydev/grpcurl:v1.9.3-alpine`, the latest published image on Docker Hub as of 2026-11-30.
   - Mount `demo.proto` (package `hipstershop`, v0.10.7) and `grpc/health/v1/health.proto` from a ConfigMap, so server reflection isn't needed. All v0.10.7 gRPC services use native `grpc:` probes, so `grpc.health.v1.Health/Check` works.
   - Read RPCs: ProductCatalogService/ListProducts, CurrencyService/GetSupportedCurrencies, CartService/GetCart, RecommendationService/ListRecommendations, ShippingService/GetQuote, AdService/GetAds.
   - Payment, email and checkout get health checks only, because their calls write.
   - Frontend: GET `/_healthz`, `/` and `/product/OLJCESPC7Z`, using busybox wget in the alpine image.
   - Per-call deadline (default 1s), so injected latency shows up as failures.
5. **Patch header detection** (review minor #9): a hunk line whose content starts with `-- ` or `++ ` is read as a file header. That fails safe (a wrong refusal), so it was left alone.

## Changes

Branch `anish/fixtest` from `origin/main`, with `origin/main` merged in at `c45bef3`. Commits: `git log --oneline origin/main..anish/fixtest` (17 at handoff). Draft PR: see the PR list for `anish/fixtest`.

## Verification

- `uv run pytest -q`: 235 passed, 2 skipped (live). `make lint`: clean. Both run on 2026-12-01 after merging `origin/main`.
- Code review 1 (Claude subagent, read-only, with adversarial diffs against a scratch fixture repo): 2 Critical and 5 Important findings, all fixed with regression tests.
- Code review 2 (Codex, round 1): 1 Critical and 4 Warnings, all fixed in `1471777` with regression tests. **Round 2 never ran:** the Codex account hit its usage limit. Re-run `/codex-review:code` against `1471777` once the limit resets.
- UNVERIFIED:
  - anything against a real cluster
  - whether P1's real manifests match the fixture layout
  - `git apply` on Linux (only run on macOS)
  - whether the env denylist covers every runtime hook

## Blockers

- The live half is blocked on P1 (PR #8, open) and P3 (`claude/rbac-verify-undo-…`, not yet pushed) merging into `main`, and on `make status` being green. It's unblocked when both are merged and Anish says go.

## Next action

```bash
git fetch && git switch anish/fixtest && git merge origin/main
uv run pytest verify/shadow -q
```
Then re-run the Codex review (round 2) and start the live half at spec step 2 in a new `verify/shadow/run.py`, with the drift refusal (open question 1) as its first check.

## Skills Review

- ✅ writing-plans: the plan was written first and updated for the label rename. It skipped the "wait for plan review" step because Anish's scope message said to go ahead.
- ✅ test-driven-development: every feature and fix went red, then green. Two tests that didn't exercise what they claimed were rewritten before implementing.
- ✅ security-and-hardening: the trust-boundary design held up. Both reviewers still found real bypasses (redis by IP, code-injecting env vars, rollout plus env), now fixed.
- ✅ source-driven-development: Boutique v0.10.7 proto, manifests, tracing code paths and the grpcurl tag were checked against GitHub and Docker Hub.
- ⚠️ requesting-code-review / codex-review: both ran. Codex round 2 is still owed (usage limit).
- ⚠️ Environment: `main` moved three times during the session (#2 test layout, #5 lock fixes, P1 PR open). Fetch before every PR step.
