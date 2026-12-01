# S1 Tier 0: routing + playbooks implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Known failures are recognised from status fields, confirmed by SIE scores and live facts, and fixed by a templated patch, re-sync or revert, with zero frontier tokens. Everything else steps down to Tier 1.

**Architecture:**
- `agent/route.py` decides the tier from `incident.json` + `evidence.json`. It uses rules over status fields, the SIE `class.fault_cause` score against a calibrated threshold, incident memory, and a guard against two different faults.
- `agent/tier0/` turns a Tier 0 decision into a `Proposal`. It loads the YAML playbook for the cause, checks for drift first (live ≠ Git HEAD → re-sync), runs the playbook's `diagnose` steps (PromQL + live reads), and renders its `fix_template` into a unified diff against `platform/manifests/`.
- Every input and decision is a run-log line with an evidence id.
- The threshold is calibrated offline by `eval/verdict_eval/tier0_threshold.py`, on train history only.

**Tech stack:** Python 3.12 (uv), PyYAML, requests, jsonschema, `kubectl` (read-only, patcher or reader kubeconfig), Prometheus HTTP API, pytest.

**Spec:** `~/Downloads/S1-tier0-playbooks.md` (approved). Builds on S0's `anish/agent-core` (`agent/types.py`, `agent/runlog.py`, `agent/config.yaml`, `python -m agent`).

## Global constraints
- Zero frontier calls on any Tier 0 path. Nothing under `agent/route.py` or `agent/tier0/` imports `agent.llm`, `anthropic` or `claude_agent_sdk`, or spawns `claude`.
- Never read `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/` or `faults/suite/` from agent code. Variant ids never appear in agent code, logs or patches.
- Cluster-changing commands only via `scripts/with-cluster-lock`. Tier 0 itself only **reads** the cluster; applying is the pipeline's job (verify apply-and-check / resync).
- Patches: in-place unified diffs of existing files under `platform/manifests/`, kinds Deployment/ConfigMap/Service/NetworkPolicy in `boutique` only, and fields allowed by admission R3/R4 (container `resources`, `env`, probes; Service `selector`). No image edits (R2). Never `monitoring`, RBAC or other namespaces.
- Opaque ids: `ev-<12 hex>` via `verdict_common.ids.new_id` (S0 keeps the repo format).
- OOM fix: `new_limit = min(ceiling, max(2 × current, 1.5 × peak_bytes))`, rounded **up** to whole Mi. `ceiling` = 1Gi. `max_patches` = 1. Request ≤ limit.
- Threshold rule: the lowest threshold whose Tier 0 precision is ≥ 0.95 on train with leave-one-variant-out. Placeholder 0.80 until the train data exists.
- `VERDICT_SIE=off` (or `--sie off`) routes on rules only.
- Exactly one (rule, target) match is required. Two alerting workloads with different candidate causes → Tier 1.

## Interfaces from S0 (agreed by message, Dec 1)
- `agent.types`: frozen dataclasses.
  - `RouteDecision(tier, rule, cause_label, sie_class, sie_score, threshold, memory_hit, evidence_ids, reasons)`
  - `Tier0Result(status: "proposal"|"step_down", proposal, step_down_reason)`
  - `Proposal(diff, rationale, evidence_ids, cause_label, target{kind,name,namespace}, verify_contract, revert_sha, action: "patch"|"revert"|"resync")`
- `agent.runlog.RunLogger.log(component=, tier=, ok=, result_summary=, tool=None, model=None, tokens_in=0, tokens_out=0, cost_usd=0.0, latency_ms=0.0, args=None, extra=None) -> evidence_id`
- Entry points S0's pipeline calls:
  - `route(incident, evidence, *, config, sie_on, run_log, memory=None)`
  - `tier0.run(decision, incident, evidence, *, config, run_log, repo_root)`
- Evidence facts (documented in evidence v1.0 by S0):
  - `class.fault_cause`: value `{label, scores}`, `score` = top p.
  - `class.decide`: value `{label: act|escalate}`, `score` = p.
- Until S0 pushes, **Task 0** adds byte-compatible shims of `agent/__init__.py`, `agent/types.py` and `agent/runlog.py` in one commit. That commit is dropped on rebase (S0's files win).

## File map
| File | Responsibility |
|---|---|
| `agent/tier0/facts.py` | Pure extraction from incident + evidence: workload of a pod (owner RS → Deployment), alerting services, containers, evidence index (class scores, log error lines), flat fact dict per candidate target |
| `agent/tier0/conditions.py` | Tiny safe evaluator for `match`/`require` lines: `<fact> <op> <literal>`, ops `== != >= <= > < in`, no `eval` |
| `agent/tier0/playbook.py` | Load + validate `playbooks/*.yaml` (required keys, known fix kinds), `Playbook` dataclass, registry by cause |
| `agent/tier0/playbooks/*.yaml` | `oom_raise_limit`, `env_restore`, `image_revert`, `probe_restore`, `selector_restore`, `drift_resync` |
| `agent/tier0/runbooks/*.md` | One short runbook per playbook (`runbook_ref`) |
| `agent/route.py` | `route()`: rules → candidate list; two-fault guard; SIE agreement + threshold; memory bonus; one `route` run-log line |
| `agent/tier0/memory.py` | `IncidentMemory` protocol (`lookup(signature) -> MemoryHit or None`) + `JsonlMemory` (file-backed, written by S4/pipeline later) |
| `agent/tier0/prom.py` | Minimal Prometheus instant-query client (`VERDICT_PROM_URL`, default `http://127.0.0.1:9090`), each query logged |
| `agent/tier0/live.py` | Read-only `kubectl get -o json` wrapper (logged); `managedFields` drift time |
| `agent/tier0/manifests.py` | Locate a kind/name document in `platform/manifests/**` at HEAD or another commit (`git show`), parse, return file path + text span |
| `agent/tier0/quantity.py` | k8s memory quantity parse/format (Ki/Mi/Gi/M/G/plain bytes) |
| `agent/tier0/fixes.py` | Fix kinds → `Proposal`: `set_memory_limit`, `restore_field_from_commit`, `revert_commit`, `resync` |
| `agent/tier0/drift.py` | Compare live vs HEAD on the playbook's watched fields; drift time from `managedFields` (manager ≠ `verdict-sync`) |
| `agent/tier0/__init__.py` | `run()`: drift overlay → diagnose → fix → limits → `Tier0Result`; step down on any failed fact |
| `eval/verdict_eval/tier0_threshold.py` | Calibration CLI (train only, LOVO), writes curve JSON + `docs/agent/tier0-threshold.md` |
| `agent/tier0/tests/` | Unit tests, fixture incidents (`fixtures/<case>/{incident,evidence,live}.json`), golden patches, zero-frontier test |

## Routing rules (status fields only; evidence facts only for log text)
| Rule | Cause | Matches when |
|---|---|---|
| `oom` | `memory_limit_too_low` | a container has `last_state.terminated.reason == "OOMKilled"` (or the evidence fact `container.oom_killed`) and `restart_count >= 2` |
| `missing_env` | `missing_env_var` | the container is waiting in `CrashLoopBackOff`, and a `log.first_error_line` fact for that pod matches the missing-env regexes (Go `environment variable "X" not set`, Python `X environment variable not set`; checked against microservices-demo v0.10.7 source, URL in a comment) |
| `bad_image` | `bad_image_tag` | a container is waiting with `ImagePullBackOff` or `ErrImagePull` |
| `selector` | `service_selector_mismatch` | `ServiceNoEndpoints` is firing for service S, and no pod of Deployment S in the incident is not-Ready, crash-looping or image-pull failing |
| `probe` | `probe_misconfigured` | an `Unhealthy` Warning event (probe failed) on the workload's pods, and no OOMKilled / missing-env / image-pull signal on that workload |

The target is the Deployment (or Service for `selector`) in `boutique`.

**Two-fault guard.**
- Workload alerts are `PodCrashLooping`, `ContainerOOMKilled`, `PodNotReady`, `DeploymentRolloutStuck`, `ImagePullFailing` and `ServiceNoEndpoints`. Each one belongs to the alerting `service`.
- Trace alerts are `HighErrorRate`, `HighLatencyP95` and `DependencyErrorRate`. A trace alert counts as explained only if its service is the target, or a caller of the target in the Online Boutique call graph (a static map in `facts.py`).
- Any unexplained alerting service, or any second matched (rule, target) pair, routes to Tier 1 with reason `multiple_candidates`.

**SIE (when on):**
- Take the `class.fault_cause` fact whose subject is the target.
- Require `label == rule.cause` and `score + memory_bonus >= threshold`. `memory_bonus` (config, default 0.05) applies only on a memory hit.
- A missing fact means Tier 1 (`sie_missing`); a disagreeing label means Tier 1 (`sie_disagrees`).
- Log `class.decide` if present; it doesn't gate.

The run-log `route` line has `extra` = the spec's record: `{tier, rule, sie_class, sie_score, threshold, memory_hit, evidence_ids}`. Its `evidence_ids` cite the evidence facts used plus the incident-derived fact lines.

## Tier 0 run order
1. **Drift overlay.**
   - Read the live target (`kubectl get`) and compare its watched fields with HEAD: container `resources`/`env`/probes/`image` for Deployments, `spec.selector` for Services.
   - If they differ, the drift is attributable to a non-`verdict-sync` `managedFields` entry, and that entry's time ≤ the first firing alert's `starts_at`, propose `action="resync"` through the `drift_resync` playbook. The cause label stays the rule's.
   - A live read failure means step down.
2. **Diagnose.**
   - Run the playbook's `promql` steps (`save_as`) and `require` conditions.
   - If any `require` fails, or Prometheus is unreachable for a required query, step down with a `diagnose_failed:<fact>` reason.
3. **Fix.** Render the fix kind:
   - **OOM:** `set_memory_limit`. Current = the HEAD manifest limit for the container. Peak = the PromQL `max_over_time(container_memory_working_set_bytes{namespace="boutique",pod=~"<deploy>-[a-z0-9]+-[a-z0-9]{5}",container="<c>"}[15m])`; an empty result means peak = 0, logged. If request > new limit, set request = new limit. If current ≥ ceiling, step down.
   - **Env:** `restore_field_from_commit`.
     - Missing-var name comes from the log line.
     - Look at the newest `recent_commits` entry touching the target's file. C^ must have the var in that container and C must not. If so, restore that container's `env` list from C^.
     - Otherwise, if HEAD has the var and live doesn't, the drift overlay already handled it.
     - Else step down (`env_source_missing`).
   - **Probe:** `restore_field_from_commit` on the container's liveness/readiness/startup probes from C^, where C is the newest window commit that changed them. Else step down.
   - **Selector:** `restore_field_from_commit` on Service `spec.selector` from C^. Else step down.
   - **Image:** `revert_commit`. C is the newest window commit that changed this container's image; `revert_sha=C`, `action="revert"`, empty diff. If no such commit, step down.
   - **Field-confined restore:** the good document from C^ replaces the HEAD document only if the two differ **only** under the watched path. Otherwise step down (`restore_not_confined`), so a restore never drags in unrelated changes.
4. **Limits.**
   - At most `max_patches` hunks' worth of objects (1).
   - The diff touches only the target's file and document.
   - The fix passes `verify.fixpolicy` (if importable) or our own allowlist check.
   - Every value in the patch cites an evidence id in `rationale`.
5. **Proposal.** Fields: `verify_contract` = the playbook's `verify_contract.name` (verify contract names: `oom`, `crashloop_env`, `stuck_rollout`, `bad_probe`, `wrong_selector`), and `evidence_ids` = every log line used.

## Tasks

### Task 0: S0 shims (dropped on rebase)
- **Files:** create `agent/__init__.py`, `agent/types.py` and `agent/runlog.py`, exactly per the S0 interfaces above, with a header comment `# SHIM: replaced by anish/agent-core on rebase`.
- **Test:** `agent/tier0/tests/test_shim_contract.py`. `RunLogger.log` writes a schema-valid line through `append_runlog` and returns an `ev-` id. This test stays after the rebase and becomes a contract test against S0's real file.
- **Commit:** `chore(agent): temporary S0 type and run-log shims`.

### Task 1: facts + conditions
- **Files:** `agent/tier0/facts.py`, `agent/tier0/conditions.py`, `agent/tier0/tests/test_facts.py`, `test_conditions.py`.
- **Produces:**
  - `workload_of(pod) -> str | None`
  - `alerting_services(incident) -> dict[str, list[alert]]`
  - `candidate_facts(incident, evidence) -> list[CandidateFacts(target, container, facts: dict, evidence_refs: list[str])]`
  - `class_scores(evidence, target) -> (label, score, fact_id) | None`
  - `evaluate(expr: str, facts: dict) -> bool` (raises `ConditionError` on unknown fact or bad syntax)
- **Tests:**
  - The RS-hash strip gives `cartservice-6b7d9c8f5 → cartservice`.
  - `evaluate('container.lastState.terminated.reason == "OOMKilled"', f)`.
  - An unknown fact raises (an unknown fact never silently passes).
  - Injection-looking strings (`__import__`) are rejected.

### Task 2: playbook loader + six playbooks + runbooks
- **Files:** `agent/tier0/playbook.py`, `agent/tier0/playbooks/*.yaml`, `agent/tier0/runbooks/*.md`, `test_playbooks.py`.
- **Produces:** `load_playbooks(dir) -> dict[cause_label, Playbook]` and `Playbook(id, cause, match, diagnose, fix_template, limits, verify_contract, runbook_ref)`.
- **Tests:**
  - All six load.
  - Every `match` and `require` fact name is one `facts.py` can produce.
  - The `runbook_ref` file exists.
  - `limits.ceiling` parses.
  - A playbook with an unknown fix kind or a missing key is rejected.

### Task 3: route()
- **Files:** `agent/route.py`, `agent/tier0/memory.py`, `test_route.py`.
- **Tests (fixtures in `agent/tier0/tests/fixtures/`, built by hand from train-variant descriptions, never from `faults/suite`):**
  - OOM-commit → tier 0, rule `oom`.
  - OOM with score 0.79 < 0.80 → tier 1, `below_threshold`.
  - OOM with score 0.79 plus a memory hit (bonus 0.05) → tier 0, `memory_hit` logged.
  - SIE label disagrees → tier 1.
  - SIE off with no class fact → tier 0. SIE on with no class fact → tier 1 (`sie_missing`).
  - Two-fault (cart OOM + catalog latency alert) → tier 1 (`multiple_candidates`).
  - Benign noise (adservice CPU, no workload alert) → tier 1 (`no_rule`).
  - Near misses → tier 1:
    - OOMKilled with restarts 1.
    - Exit 137 with reason `Error` (not OOMKilled).
    - CrashLoop with a redis connection error line (configmap typo, not env).
    - `ServiceNoEndpoints` with pods not Ready (that's a probe fault).
  - The route log line validates and carries every `evidence_id`.

### Task 4: quantity + manifests + set_memory_limit (the OOM path, offline)
- **Files:** `quantity.py`, `manifests.py`, `fixes.py` (OOM part), `test_quantity.py`, `test_fix_oom.py`, `fixtures/golden/oom-cart.patch`.
- **Tests:**
  - `to_bytes("24Mi")`, `"1Gi"`, `"512M"`, `"100000"`; `to_mi_ceil(37748736) == "36Mi"`.
  - The formula cases: 2 × current wins; 1.5 × peak wins; the ceiling caps; a request above the new limit is lowered.
  - For a temp git repo seeded with `platform/manifests/boutique/cartservice.yaml` at 24Mi, the generated diff equals the golden patch byte for byte, and `git apply --check` passes.
  - The diff passes `verify/shadow/patchfile.py` validation.
  - The other documents in the file are untouched.

### Task 5: prom + live + drift + diagnose + tier0.run for OOM
- **Files:** `prom.py`, `live.py`, `drift.py`, `agent/tier0/__init__.py`, `test_run_oom.py`, `test_drift.py`.
- **Tests (fake Prom and fake kubectl injected):**
  - OOM commit-variant → `Proposal(action="patch")` equal to the golden diff.
  - Prometheus down → `step_down` (`diagnose_failed:prom_unreachable`).
  - `oomkilled_in_window == 0` → step down.
  - Live limit ≠ HEAD with a `kubectl-patch` managedFields time before the alert → `Proposal(action="resync")` with an empty diff.
  - The same drift *after* the alert → no resync; the patch path continues.
  - Every proposal's `rationale` cites only ids present in the run log.

### Task 6: zero-frontier assertion
- **Files:** `agent/tier0/tests/test_zero_frontier.py`.
- **Tests:**
  - An AST scan of `agent/route.py` and `agent/tier0/**/*.py` finds no import of `agent.llm`, `anthropic`, `claude_agent_sdk` or `openai`, and no `"claude"` string passed to subprocess.
  - Runtime: `sys.modules["agent.llm"]` is replaced by a module whose every attribute raises. `route()` and `tier0.run()` are run on every fixture. Assert no call happened, and no run-log line has `tokens_in`/`tokens_out` > 0 or a non-null `model`.

### Task 7: env, probe, selector, image playbooks
- **Files:** `fixes.py` (`restore_field_from_commit`, `revert_commit`), tests `test_fix_restore.py`, `test_run_matrix.py`, golden patches.
- **Tests:** the matrix is playbook × {matching fault, near-miss, benign noise}.
  - **Env:** the var was removed in commit C → the env list is restored from C^ (golden). The var was renamed in C → restored. Neither C^ nor HEAD has the var → step down (`env_source_missing`). C also changed `resources` → step down (`restore_not_confined`).
  - **Probe:** the readiness port was changed in C → restored. No window commit → step down.
  - **Selector:** the selector was narrowed in C → restored. Two Services changed → tier 1 at routing (two targets).
  - **Image:** the tag was changed in C → `action="revert"` with `revert_sha=C` and an empty diff. The pipeline's revert path is S0's "not wired" stub until P3 adds an admin revert. This is documented.
  - **Benign:** no proposal, and the repo is untouched (`git status` clean).

### Task 8: calibration tool + doc
- **Files:** `eval/verdict_eval/tier0_threshold.py`, `eval/verdict_eval/tests/test_tier0_threshold.py`, `docs/agent/tier0-threshold.md`.
- **CLI:** `python -m verdict_eval.tier0_threshold --history data/history --out docs/agent/tier0-threshold.json`.
  - Each sample needs `incident.json` + `evidence.json` + a `labels.jsonl` row with `split=="train"`.
  - It refuses any path containing `heldout`, `ground_truth` or `.runs`, and any row whose split isn't train.
- **Algorithm:**
  - For thresholds t in 0.50..0.99, step 0.01: Tier 0 fires when the rule matches, the class agrees, and score ≥ t. Precision = fires whose rule cause == the true label ÷ fires. Coverage = fires ÷ samples.
  - LOVO: for each variant v, pick the lowest t with precision ≥ 0.95 on the others, then score v at that t.
  - Report the final t (lowest with precision ≥ 0.95 on all train), the LOVO precision and coverage, and the curve.
- **Tests:** a synthetic 6-variant dataset with known scores gives the expected t. A held-out path → `SystemExit`. A non-train row → refused.
- **Run:** on the P6 train history + SIE evidence when they exist. P6 has no cluster data yet and the evidence has no class scores yet, so the doc records the placeholder 0.80 and the exact command. That Done item stays open, flagged in the report.

### Task 9: rebase on S0 + pipeline wiring check
- Rebase onto `anish/agent-core`, dropping Task 0's shim commit.
- Run S0's pipeline tests plus ours.
- `python -m agent --incident docs/examples/oom-train/incident.json ... --sie off --approval-policy deny-all` routes to tier 0 and writes a valid verdict, with the decision stopping at approval.

### Task 10: live OOM gate (Dec 2)
- Under `scripts/with-cluster-lock`: `FAULT_ID=oom-cart-fast make faults-inject` (P2), then the incident (P4), then evidence, then `python -m agent --approval-policy auto-approve-if-gate-passes --sie off|on`, then gate, then apply-and-check (P3), then verify pass.
- Use the integration e2e runner if it supports `VERDICT_AGENT_CMD=python -m agent`. Otherwise run the steps by hand.
- Save the run (incident, evidence, run log, verdict, apply, verify; no ground truth) to `docs/examples/tier0-oom/`.
- Marked `live` test: `agent/tier0/tests/test_live_oom.py`.
- **Depends on:** S0 pushed, P2/P3/P4 available on the branch used, and S3's gate (S0's stub gate is acceptable for Dec 2, labelled).

### Task 11: reviews + PR
- Adversarial review: reviewers try to make a playbook fire on the wrong incident. Each found case becomes a fixture.
- Then `requesting-code-review`, then `codex-review:code`, then push and open a PR into `main`.

## Review focus
1. **A pod whose owner isn't a ReplicaSet** (StatefulSet `redis-cart`? it's a Deployment here; also bare pods) → `workload_of` returns None and the rule doesn't match (Tier 1). Test in Task 1.
2. **Memory quantities in decimal units** (`500M`, `1G`) or bytes → the correct Mi rounding up; never a smaller limit than current. Test in Task 4.
3. **A manifest file holding several documents of the same kind** (Deployment + Service named alike) → edit only the matching kind/name document. Test in Task 4.
4. **Prometheus returns NaN or an empty vector**, or several series → take the max finite value, or 0 when empty; NaN never reaches the formula. Test in Task 5.
5. **Incident alerts with a missing `service` label** or for a namespace other than `boutique` → those alerts are ignored for targeting, and a target outside `boutique` is never produced. Test in Task 3.

## Revisions after the independent plan review (Dec 1)

Codex was unavailable (usage limit until 17:49), so an independent architect-agent review stood in for it. Each finding was checked against the code before changing the plan.

| # | Finding | Change |
|---|---|---|
| 1 | A live-vs-HEAD compare sees API-server defaults as drift | Drift means a watched field path is owned in `managedFields[].fieldsV1` by a manager other than `verdict-sync`, with `operation: Update` and no `subresource`, **and** that path's live value differs from HEAD. The time comes from that entry. Test: a defaulted live object with no foreign owner → no drift. |
| 2 | `make sync` re-applies everything, monitoring included | A resync proposal names one object; the pipeline must re-apply only that document (told to S0). Image-field drift steps down, because admission R2 denies image changes by agent accounts. |
| 3 | Two-fault guard fails open on unknown or unlabelled alerts | Any firing alert whose name isn't in rules.yaml, or a workload alert with no `service` label → Tier 1 (`unrecognized_alert`). Task 9 uses our own rules.yaml-shaped fixture, not the stale `docs/examples/oom-train` example. |
| 4 | 2 × 24Mi = 48Mi falls below the 64Mi request | `new_limit = min(ceiling, max(2 × current, 1.5 × peak, request, prev_good))`. `prev_good` is the container's limit at C^ when a window commit lowered it. The request is never lowered. Peak query over `[30m]`, so the surviving old-ReplicaSet pod's working set counts (live check Dec 1: old cart pod peaked at 148 MB while the new pod has no samples). Deviation from the spec's formula, documented in the OOM runbook. |
| 5 | The verdict contract can't carry revert or resync | Sent to S0 (verdict v1.0 owner) with a request for `fix.action` + `fix.revert_sha`, and `patch` allowed empty for non-patch actions. Tier 0 doesn't write verdict.json itself. |
| 6 | Image revert is not confined | `revert_commit` only if C's diff touches nothing but that container's `image:` line(s). Otherwise step down (`revert_not_confined`). Two-fault commit fixture added. |
| 7 | Drift attribution is too loose | Resync only when the drifted path is in the matched playbook's `watch` list. Drift after the first alert → step down (`drift_during_incident`). Drift older than `window.start - drift_slack` (config, 30m) → ignored. |
| 8 | Wrong restart signal | Diagnose PromQL `max(increase(kube_pod_container_status_restarts_total{...}[10m])) >= 2` and `count(max_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled",...}[30m]) == 1) >= 1`. Both tested against live Prometheus on Dec 1. The routing rule keeps `restart_count >= 2` as the status-field prefilter. |
| 9 | The selector rule can match on no evidence | The routing rule requires `workload.pods_seen >= 1`. Diagnose reads live: Service selector, Ready pods of Deployment S. Requires selector ⊄ pod template labels and ≥ 1 Ready pod. |
| 10 | Memory bonus vs calibration | Memory entries come only from verify-passed Tier 0 fixes on train runs. Tier 0 reads, never writes. The store is frozen for held-out eval. The bonus (0.05) is reported separately in the threshold doc. |
| 11 | ConfigMap/NetworkPolicy drift never reaches Tier 0 | Recorded as a coverage gap in docs/agent/tier0-threshold.md (no status rule points at them). |
| 12a | Decide not used | `class.decide` with label `escalate` and score ≥ threshold → Tier 1 (`decide_escalate`). |
| 12b | Replace only the field, not the document | **Not adopted:** the restore already requires that C^ and HEAD differ only under the watched path, so the document-level diff is exactly the field's lines. No noise is possible. |
| 12c | Order | Tasks 0–6 and 9–10 before Tasks 7–8 (Dec 2 gate first). |
| sec | Importing `agent.tier0` must not import `agent.llm` | Added to Task 6. |
