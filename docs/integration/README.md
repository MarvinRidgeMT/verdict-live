# Team integration (P11, owner Anish)

The harness that tells us each evening what is connected and what isn't.

| Command | What it does | Needs the cluster |
|---|---|---|
| `make contract-test` | Runs evidence + agent (real if installed, else mock) on `docs/examples/oom-train/`, validates every artifact and run-log line against its contract, checks cross-references. Also runs in `make test`. | no |
| `make e2e [FAULT=<train variant>] [EVIDENCE=real\|mock\|auto] [AGENT=real\|mock\|auto]` | Live smoke test: receiver → [lock] status → inject → incident → evidence → agent → apply → verify → score → clear → status [unlock]. Holds the cluster lock for every cluster step, so on the shared cluster it queues behind other sessions' live runs instead of failing on their faults. Prints a one-screen report. | yes |
| `make integrate` (`--dry-run` to only list) | Local `integration/<date>` branch from `origin/main`, merges open PRs labelled `ready-to-integrate`, runs `make ci` and `make e2e` there, writes `docs/integration/<date>.md` and refreshes [gates.md](gates.md). Never pushes or merges a PR. | yes (for e2e) |

Defaults are `auto`: a real component is used when its module is installed (`python -m <module>` runs), else the mock. `make e2e EVIDENCE=mock AGENT=mock` forces mocks.

## Swapping real and mock parts

Every component is a command template in [`integration/config.yaml`](../../integration/config.yaml). These env vars replace a template outright (same `{placeholders}`):

| Env var | Replaces | Placeholders |
|---|---|---|
| `VERDICT_EVIDENCE_CMD` | evidence step | `{incident}` `{run_dir}` `{python}` |
| `VERDICT_AGENT_CMD` | agent | `{incident}` `{evidence}` `{run_dir}` `{approval_policy}` `{python}` |
| `VERDICT_VERIFY_APPLY_CMD` | verify apply-and-check | `{patch}` `{contract}` `{incident_id}` `{window_s}` `{timeout_s}` `{verdict}` `{run_dir}` `{out}` `{python}` |

Example: `VERDICT_AGENT_CMD="uv run python -m agent --incident {incident} --evidence {evidence} --run-dir {run_dir} --approval-policy {approval_policy}" make e2e EVIDENCE=mock`.

## What Sid and Abhinav must expose

Both commands run with the repo root as working directory, must exit 0 on success and non-zero on failure, and must finish within the timeouts in `integration/config.yaml` (`e2e.timeouts`: evidence 180 s, agent 900 s including its own apply-and-check).

**One interface with the eval.** `make e2e` runs the agent the way P5's eval does (`docs/eval/sut-contract.md` and `eval/verdict_eval/sut.py` on `anish/eval`): same command, same folders, same environment. What passes here is what the eval will run.

Their environment is an **allowlist by exact name**, so ground truth can't leak in (`make e2e FAULT=...` exports `FAULT` and `MAKEFLAGS`; teammate branches use `VERDICT_REVEAL_HELDOUT` and `VERDICT_SECRETS_DIR`): `PATH`, `HOME`, proxy/TLS variables, the `claude` CLI login (`CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`), the named platform variables in `COMPONENT_ENV_KEYS` (`integration/e2e.py`: lock, verify, verdict-read URLs), and `SIE_*`, `SUPERLINKED_*`, `UV_*`, `LC_*` minus any name containing FAULT, VARIANT, GROUND, TRUTH, HELDOUT, ORACLE, CAUSE or EVAL. **No `ANTHROPIC_*`**: model calls go through `claude -p` signed in with the Max plan, and an `ANTHROPIC_API_KEY` in the env would take precedence over that login and bill the API. Need another variable? Add its exact name to `COMPONENT_ENV_KEYS`.

On top, the pipeline sets P5's SUT variables: `RUN_ID` and `VERDICT_RUN_ID` (the run-log `run_id`), `INCIDENT_ID`, `VERDICT_RUN_DIR`, `VERDICT_RUNLOG`, `VERDICT_MCP_CONFIG` (`.mcp.json`), `VERDICT_APPROVAL_POLICY`, `VERDICT_SIE=on`, `VERDICT_BUDGET_WALL_S` (the agent timeout) and `VERDICT_BUDGET_USD` (3.0, P5's `sut_max_usd`). While it holds the cluster lock it also sets `VERDICT_CLUSTER_LOCK_HELD=<absolute lock path>`.

`KUBECONFIG` is the component's own account from P3's `make kubeconfigs`: `.secrets/patcher.kubeconfig` for the agent (as in the eval) and `.secrets/reader.kubeconfig` for evidence. A real component whose file is missing fails with that hint; a mock falls back to admin and the report says so. `$VERDICT_VERIFY_APPLY_CMD` starts with `env KUBECONFIG=<admin>`, because P3's verify reads with `--context kind-verdict`, which the scoped file lacks; it still writes as the patcher.

Folders: the agent's `<dir>` is `runs/<run_id>/` (P5's runner). The incident is `runs/<incident_id>/incident.json` (P4), and P3's verify writes `apply.json` and `verify.json` next to it.

**Abhinav: evidence.** `python -m sie.evidence --incident <incident.json> --run-dir <dir>`
- Writes `<dir>/evidence.json` matching [`integration/schemas/evidence.schema.json`](../../integration/schemas/evidence.schema.json) (draft v0.1; change it with us, then P0 moves it to `contracts/`).
- Writes one run-log line per fact to `<dir>/runlog.jsonl` with `verdict_common.runlog.append_runlog`; the fact's `evidence_id` equals that line's `evidence_id`. Component `sie.<something>`.
- Logs: read them through the log pointers (`mcp_read` or `kubectl logs`); `incident.json` never holds log text. If a `logs/` folder sits next to `incident.json` (recorded fixtures), it holds `<pod>_<container>[.previous].log`.
- If your package or CLI name differs, change `components.evidence.real` in `integration/config.yaml`.

**Sid: agent.** `python -m agent --incident <runs/<incident_id>/incident.json> --run-dir <runs/<run_id>> --approval-policy <policy>` (P5's command; no `--evidence`: the evidence step leaves `<dir>/evidence.json` and its run-log lines in your folder to use. Overrides can still use `{evidence}`.)
- Writes `<dir>/verdict.json` matching `contracts/verdict.schema.json`; every `evidence_ids` entry must exist in some line of `<dir>/runlog.jsonl`; every cause must be a label in `faults/causes.yaml`; `fix.patch` must `git apply` cleanly to `platform/manifests/` (paths `a/platform/manifests/...`).
- Appends its own run-log lines (model calls with tokens and cost) to `<dir>/runlog.jsonl`.
- With policy `auto-approve-if-gate-passes` and an approved fix, it calls verify apply-and-check itself: write the patch to a file and run the command in `$VERDICT_VERIFY_APPLY_CMD` (the pipeline exports it; fill `{patch}`, `{contract}`, `{incident_id}`, `{window_s}`, `{timeout_s}`). Verify writes `runs/<incident_id>/apply.json`. Honour that variable rather than calling `python -m verify` directly, or the offline conformance test would touch the cluster. If you'd rather the pipeline apply, set `components.agent.real.agent_applies: false`.
- Exit codes (S0 spec): 0 handled, 2 asked a human, 3 infra error, 75 usage limit, 64 usage error. `make e2e` treats 0 and 2 as a normal finish (`components.agent.exit_decisions`), but 2 only with `decision: ask_human` in `verdict.json`; any other code fails the agent step.
- `make e2e` passes only with a verified fix (`apply.json` outcome `verified`), or a correct `no_action`; an `ask_human` verdict never passes.
- The E2E holds the cluster lock and exports `VERDICT_CLUSTER_LOCK_HELD`; anything you run must not try to take the lock again while it is set (it would wait until the step times out).
- Never read `results/`, `faults/ground_truth/`, `faults/.runs/` or anything outside `<dir>`, the incident and the manifests. The harness writes no fault id under `results/` until the agent step ends (and redacts it from the inject log), but P2's own run records name the variant, so if the agent has a shell or file tool, its sandbox must block those paths.

## Interfaces assumed from the platform sessions (CONFIRM)

Copied from what P5's eval harness already codes against, so the two can't drift. All live in `integration/config.yaml`.

| Owner | Assumed |
|---|---|
| P2 faults (checked against anish/faults) | `python -m faults inject <variant> --run-id <run>`, `python -m faults clear <run>`; specs `faults/suite/train/<variant>.yaml` (`family`; optional `time_to_alert_s`, `verify_contract`); labels `faults/causes.yaml` |
| P4 incident (checked against anish/incident) | receiver health `http://127.0.0.1:9095/healthz` (the port P1's `scripts/webhook-url.sh` gives Alertmanager), start `python -m uvicorn incident.app:app --host 127.0.0.1 --port 9095` (same as `make incident-receiver`); `GET /incidents` lists `{incident_id, path, status, ...}` newest first; e2e finds its incident there first (new id with a `path`), because Alertmanager posts to one receiver per machine and it is often started from another checkout. Fallback: one `{"incident_id", "path", "created_at"}` row per incident in this checkout's `runs/incidents.jsonl` (`path` absolute). A receiver e2e starts gets the allowlisted env plus `INCIDENT_*` and `VERDICT_RUNS_DIR`. |
| P3 verify (checked against anish/verify) | `python -m verify apply-and-check --contract C --incident I --patch P --window W --timeout T` (writes `runs/<incident>/apply.json`, P3 schema); `python -m verify run --contract C --incident I --window W --timeout T --out verify.json`; contracts named by family (`oom`) |
| P5 eval | optional per-run scorer `python -m verdict_eval.e2e_score --run-dir D --variant V --out score.json` (requested; P5 has `score_run()` but no per-run CLI yet) |
| P1 (checked against anish/cluster) | `make status` (`scripts/status.sh`) exits 0 only when every row is green; output containing `TODO` counts as not implemented (main's stub) |

## Where things go

- `runs/<run_id>/`: the agent's folder: `evidence.json`, `verdict.json`, `fix.patch`, `runlog.jsonl`. No ground truth, no fault id.
- `runs/<incident_id>/`: P4's `incident.json`, P3's `apply.json` and `verify.json`.
- `results/e2e/<run_id>/`: operator side: `e2e.json` (every step, facts, and the fault id once the agent has exited), `report.txt`, `logs/<step>.log`, `score.json`. Git-ignored.
- `docs/integration/<date>.md`: the evening report; `gates.md` + `gates-state.yaml`: the daily gates.
