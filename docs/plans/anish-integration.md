# P11 Team integration and E2E smoke test: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (chosen by Anish: the spec is pre-approved). Steps use `- [ ]` tracking.

**Goal:** A harness that runs incident → evidence → agent → apply → verify → score on the live cluster with any mix of real and mock components, contract tests that pin every hand-off, and an evening routine that reports what is connected.

**Architecture:** Package `integration/` (owner Anish, this branch). Every component is a subprocess run from a command template in `integration/config.yaml`; `VERDICT_EVIDENCE_CMD` / `VERDICT_AGENT_CMD` replace a template outright. Mocks are ordinary components behind the same templates. The pipeline is a list of steps with timeouts; a failed step skips its dependents, cleanup always runs.

**Tech stack:** Python 3.12 (uv), jsonschema 2020-12, PyYAML, `git apply --check`, bash + `gh` for the evening routine.

**Spec:** `P11-team-integration-e2e.md` (repo root of the main checkout) plus Anish's update of 2026-11-30 (PR into main; P0 owns `CLAUDE.md`, `contracts/`, `verdict_common/`, `scripts/with-cluster-lock`).

## Global constraints
- Work on `anish/integration`; PR into `main`; never merge.
- Don't write into `contracts/`, `verdict_common/`, `CLAUDE.md`, `scripts/with-cluster-lock`. Draft schemas live in `integration/schemas/` until P0 adopts them (request in `docs/platform/requests.md`).
- Cluster changes only under the cluster lock. The E2E holds `cluster_lock()` from inject to clear and exports `VERDICT_CLUSTER_LOCK_HELD` (P3's re-entrancy convention) so the agent's `verify apply-and-check` doesn't deadlock.
- Never create or recreate the cluster (P1 only). Context must be `kind-verdict`.
- Ground truth never enters `runs/<run_id>/` (the agent's folder): the fault id, step logs and `score.json` go to `results/e2e/<run_id>/`.
- Mock run-log lines: component `sie.mock` (evidence) / `tier0.mock` (agent), cost 0, model null.
- Approval policy for E2E: `auto-approve-if-gate-passes`, recorded in the verdict and the E2E record.
- Default wait for the incident: variant `time_to_alert_s` (P2 spec) else config default, + 120 s.
- Don't push to main, merge PRs or change others' PRs in `make integrate`; `gh` read-only.

## Interfaces assumed from teammates (all in `integration/config.yaml`, marked CONFIRM)
Taken from what P5's eval harness already codes against, so the two can't drift:
| Owner | Thing | Default |
|---|---|---|
| P2 faults | inject / clear | `python -m faults inject {fault} --run-id {run_id}` / `python -m faults clear --run-id {run_id}`; specs `faults/suite/train/<id>.yaml` (`family`, `time_to_alert_s`, `verify_contract`); labels `faults/causes.yaml` |
| P4 incident | receiver + log | health `curl -fsS http://localhost:8787/healthz`, start `python -m incident serve`; rows `{incident_id, path}` appended to `runs/incidents.jsonl` |
| P3 verify | apply / run | `python -m verify apply-and-check --verdict … --run-dir … --out apply.json`; `python -m verify run --contract … --incident-id … --out verify.json` |
| P5 eval | scorer | `python -m verdict_eval score --run-dir … --variant … --out score.json` (optional) |
| Abhinav | evidence | `python -m sie.evidence --incident … --run-dir …` → `evidence.json` + run-log lines |
| Sid | agent | `python -m agent --incident … --evidence … --run-dir … --approval-policy …` → `verdict.json`, applies the fix itself (writes `apply.json`) |

## File map
- `integration/config.yaml`, `integration/config.py`: templates, timeouts, owners, gates; `load_config()`, `component_cmd()`, `render()`.
- `integration/schemas/{evidence,apply}.schema.json`: DRAFT v0.1.
- `integration/contracts.py`: validate any artifact; violations name producer, consumer, field.
- `integration/crossref.py`: evidence ids ↔ run log, causes ↔ `causes.yaml`, patch applies, incident ids agree.
- `integration/mocks/{evidence,agent,manifests}.py`: the two mocks + manifest editing/diff.
- `integration/steps.py`: run one step with timeout and log; `StepResult`.
- `integration/e2e.py`, `integration/report.py`: the pipeline and its one-screen report.
- `integration/integrate.py`, `scripts/integrate.sh`: evening routine and dated report.
- `integration/integration.mk` (+ one `include` line in `Makefile`): `e2e`, `integrate`, `contract-test`.
- `docs/examples/oom-train/`: recorded fixtures (incident, logs, manifests, verify, apply) + mock outputs.
- `tests/integration/…`: unit tests + `test_contracts_live_outputs.py`.
- `docs/integration/{README,gates}.md`.

## Review focus (failure modes the spec implies but doesn't spell out)
1. A component times out or hangs → step ✗ with "timed out after N s", log path, and cleanup (clear fault, status) still runs. Test in Task 5.
2. Fault injected but clear fails → report shows ✗ on clear at the top-level verdict (cluster left dirty), not hidden by an earlier failure. Task 5.
3. OOM pod whose container has no memory limit, or no manifest found → mock agent asks a human instead of producing a broken patch. Task 3.
4. Real component missing (module not importable) when `AGENT=real` → fail fast naming the owner and the expected command, not a Python traceback. Task 1/5.
5. Run-log lines from a real component that don't validate → conformance test names the line number and field. Task 2/4.

---

### Task 1: Config and command templates
**Files:** `integration/__init__.py`, `integration/config.yaml`, `integration/config.py`; test `tests/integration/test_config.py`.
**Produces:** `load_config(path: Path | None = None) -> dict`; `resolve_mode(cfg, component: str, requested: str, env) -> tuple[str, list[str]]` returning (`"real"|"mock"|"override"`, argv template); `render(template: list[str], **vars) -> list[str]` (`{python}` → `sys.executable`, unknown placeholder → `KeyError` naming it); `module_available(name) -> bool`.
- [ ] Tests: env `VERDICT_AGENT_CMD="echo hi {run_dir}"` → mode `override`, argv `["echo","hi","{run_dir}"]`; `requested="auto"` with module absent → mock; `requested="real"` with module absent → `ComponentUnavailable` whose message contains owner and expected command; `render` fills placeholders and raises on a missing one.
- [ ] Implement, run, commit `feat: integration config and component command templates`.

### Task 2: Draft schemas + contract validation
**Files:** `integration/schemas/*.json`, `integration/contracts.py`; test `tests/integration/test_contracts_module.py`.
**Produces:** `CONTRACTS: dict[str, ContractInfo(schema_path, producer, consumer)]` for `incident, evidence, verdict, apply, verify, runlog`; `violations(name, doc, artifact: str) -> list[str]` each formatted `"{producer} -> {consumer}: {artifact} field '{path}': {message}"`; `runlog_violations(path) -> list[str]` (prefix `line N`).
- [ ] Tests: contract examples pass; verdict with `tier: 0` (int) → message contains `agent (Sid) -> verify/eval (Anish)` and `field 'tier'`; runlog file with a bad second line → message contains `line 2`.
- [ ] Commit `feat: contract validation with producer/consumer/field messages`.

### Task 3: Mocks
**Files:** `integration/mocks/{__init__,manifests,evidence,agent}.py`; fixtures `docs/examples/oom-train/{incident.json,logs/,manifests/boutique/cartservice.yaml}`; tests `tests/integration/test_mocks.py`.
**Produces:**
- `manifests.double_memory_limit(manifests_root: Path, namespace, deployment, container) -> PatchResult(patch: str, file: str, old: str, new: str) | None` (line edit, unified diff labelled `a/platform/manifests/<rel>`); `scale_quantity("96Mi", 2) -> "192Mi"`.
- `python -m integration.mocks.evidence --incident P --run-dir D [--logs auto|files|kubectl|none]` → `D/evidence.json`, `D/runlog.jsonl`. Facts: `container.oom_killed` (from `last_state.terminated.reason` or `state.terminated.reason`), `log.first_error_line` (first line containing "error", case-insensitive), `alert.firing`.
- `python -m integration.mocks.agent --incident P --evidence E --run-dir D --approval-policy X [--manifests-root R] [--no-apply]` → `D/verdict.json`; OOM → tier "0", decision proceed, cause `mock.oom_cause_label` from config, patch ×2; anything else (or no limit/manifest) → `ask_human`, `fix: null`. Unless `--no-apply`, calls the verify apply template (writes `D/apply.json`).
- [ ] Tests: `scale_quantity` for `96Mi, 1Gi, 512M, 134217728`; patch applies with `git apply --check`; no-limit manifest → `None`; evidence on fixture yields an `container.oom_killed` fact whose id is in the run log; agent on fixture yields `proceed` + patch; agent on an incident without OOM → `ask_human`.
- [ ] Commit `feat: mock evidence and Tier 0 mock agent`.

### Task 4: Cross-references + conformance test (Part B)
**Files:** `integration/crossref.py`; `tests/integration/test_contracts_live_outputs.py`; recorded `docs/examples/oom-train/{verify.json,apply.json}`.
**Produces:** `evidence_id_violations(verdict, runlog_lines) -> list[str]`; `cause_violations(verdict, labels) -> list[str]`; `load_cause_labels(path) -> list[str] | None`; `patch_violations(verdict, manifests_root) -> list[str]`; `incident_id_violations(docs: dict[str, dict]) -> list[str]`.
- [ ] Test: runs evidence + agent (via `resolve_mode`, real if requested by env else mock) on the fixture into `tmp_path`, validates all six artifacts, then all cross-refs; plus negative tests (unknown evidence id, unknown cause, patch that doesn't apply) asserting the producer/consumer/field text. Cause check skips with "faults/causes.yaml not on this branch yet (P2)" when absent.
- [ ] Commit `test: contract conformance and cross-reference checks on fixtures`.

### Task 5: E2E pipeline (Part C)
**Files:** `integration/steps.py`, `integration/e2e.py`, `integration/report.py`, `integration/integration.mk`, `Makefile` (include); test `tests/integration/test_e2e.py`.
**Produces:** `StepResult(name, component, owner, status: "ok"|"fail"|"skip", seconds, detail, log)`; `run_e2e(opts, cfg) -> E2EResult` written to `results/e2e/<run_id>/e2e.json`; `render_report(result) -> str`; CLI `python -m integration.e2e --fault ID --evidence MODE --agent MODE`.
Steps: status → receiver → [lock] inject → wait incident → evidence → agent → apply (from agent or pipeline) → verify run → score → clear → status [unlock] → report. `make status` output containing `TODO` counts as not implemented (✗).
- [ ] Tests with fake command templates (`python -c` scripts): happy path all ✓; agent template exits 1 → agent ✗ naming `agent (Sid)` and its log, apply/verify skipped, clear still ✓; a 1 s timeout on a `sleep 5` step → "timed out after 1s"; clear failing → overall FAIL; report fits ≤ 40 lines and contains run folder path.
- [ ] Commit `feat: make e2e smoke pipeline with one-screen report`.

### Task 6: Evening routine + gates (Parts D, E)
**Files:** `integration/integrate.py`, `scripts/integrate.sh`, `docs/integration/{README,gates}.md`; test `tests/integration/test_integrate.py`.
**Produces:** `render_daily_report(data: DailyData) -> str` (WhatsApp-friendly: `*bold*`, short lines, at-risk banner first); `gate_status(gates, now, passed: set[str]) -> list[GateStatus]` (at risk = gate date is today, after 12:00, not passed); `python -m integration.integrate [--dry-run] [--date]` doing fetch, `gh pr list` (read-only), new worktree `integration/<date>` from `origin/main`, merge `ready-to-integrate` PR heads in PR-number order (abort + record on conflict), `make ci` (fallback `make test lint`), `make e2e`, write `docs/integration/<date>.md`.
- [ ] Tests: report with one merge conflict + E2E fail lists blockers by owner; at-risk banner appears at top only after midday on the gate date; dry-run makes no git changes.
- [ ] Commit `feat: make integrate evening routine and gate tracking`.

### Task 7: Live run, review, PR
- [ ] `make e2e EVIDENCE=mock AGENT=mock` live; paste the actual report into the PR. Debug failures by component and contract field first.
- [ ] `make test lint`; requesting-code-review + codex-review:code; fix; push; `gh pr create --base main`.
