# Team integration (P11, owner Anish)

The harness that tells us each evening what is connected and what isn't.

| Command | What it does | Needs the cluster |
|---|---|---|
| `make contract-test` | Runs evidence + agent (real if installed, else mock) on `docs/examples/oom-train/`, validates every artifact and run-log line against its contract, checks cross-references. Also runs in `make test`. | no |
| `make e2e [FAULT=<train variant>] [EVIDENCE=real\|mock\|auto] [AGENT=real\|mock\|auto]` | Live smoke test: status → receiver → inject → incident → evidence → agent → apply → verify → score → clear → status. Takes the cluster lock from inject to clear. Prints a one-screen report. | yes |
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

Their environment is an **allowlist**, so ground truth can't leak in (`make e2e FAULT=...` exports `FAULT` and `MAKEFLAGS`): `PATH`, `HOME`, `KUBECONFIG`, proxy/TLS variables and anything starting with `VERDICT_`, `ANTHROPIC_`, `SIE_`, `SUPERLINKED_`, `UV_`, `LC_`. Need another variable? Add it to `COMPONENT_ENV_KEYS` in `integration/e2e.py`. The pipeline sets `VERDICT_RUN_ID` (use it as the run-log `run_id`) and, while it holds the cluster lock, `VERDICT_CLUSTER_LOCK_HELD=<absolute lock path>`.

The agent's folder `<dir>` is `runs/<incident_id>/`, the same folder P3's verify writes `apply.json` and `verify.json` to.

**Abhinav: evidence.** `python -m sie.evidence --incident <incident.json> --run-dir <dir>`
- Writes `<dir>/evidence.json` matching [`integration/schemas/evidence.schema.json`](../../integration/schemas/evidence.schema.json) (draft v0.1; change it with us, then P0 moves it to `contracts/`).
- Writes one run-log line per fact to `<dir>/runlog.jsonl` with `verdict_common.runlog.append_runlog`; the fact's `evidence_id` equals that line's `evidence_id`. Component `sie.<something>`.
- Logs: read them through the log pointers (`mcp_read` or `kubectl logs`); `incident.json` never holds log text. If a `logs/` folder sits next to `incident.json` (recorded fixtures), it holds `<pod>_<container>[.previous].log`.
- If your package or CLI name differs, change `components.evidence.real` in `integration/config.yaml`.

**Sid: agent.** `python -m agent --incident <incident.json> --evidence <evidence.json> --run-dir <dir> --approval-policy <policy>`
- Writes `<dir>/verdict.json` matching `contracts/verdict.schema.json`; every `evidence_ids` entry must exist in some line of `<dir>/runlog.jsonl`; every cause must be a label in `faults/causes.yaml`; `fix.patch` must `git apply` cleanly to `platform/manifests/` (paths `a/platform/manifests/...`).
- Appends its own run-log lines (model calls with tokens and cost) to `<dir>/runlog.jsonl`.
- With policy `auto-approve-if-gate-passes` and an approved fix, it calls verify apply-and-check itself: write the patch to a file and run the command in `$VERDICT_VERIFY_APPLY_CMD` (the pipeline exports it; fill `{patch}`, `{contract}`, `{incident_id}`, `{window_s}`, `{timeout_s}`). Verify writes `runs/<incident_id>/apply.json`. Honour that variable rather than calling `python -m verify` directly, or the offline conformance test would touch the cluster. If you'd rather the pipeline apply, set `components.agent.real.agent_applies: false`.
- `make e2e` passes only with a verified fix (`apply.json` outcome `verified`), or a correct `no_action`; an `ask_human` verdict never passes.
- The E2E holds the cluster lock and exports `VERDICT_CLUSTER_LOCK_HELD`; anything you run must not try to take the lock again while it is set (it would wait until the step times out).
- Never read `results/`, `faults/ground_truth/`, `faults/.runs/` or anything outside `<dir>`, the incident and the manifests. `results/e2e/` holds the fault id; the harness keeps it out of your folder and env, but if the agent has a shell or file tool, its sandbox must block those paths.

## Interfaces assumed from the platform sessions (CONFIRM)

Copied from what P5's eval harness already codes against, so the two can't drift. All live in `integration/config.yaml`.

| Owner | Assumed |
|---|---|
| P2 faults (checked against anish/faults) | `python -m faults inject <variant> --run-id <run>`, `python -m faults clear <run>`; specs `faults/suite/train/<variant>.yaml` (`family`; optional `time_to_alert_s`, `verify_contract`); labels `faults/causes.yaml` |
| P4 incident (checked against anish/incident) | receiver health `http://127.0.0.1:9095/healthz` (the port P1's `scripts/webhook-url.sh` gives Alertmanager), start `python -m uvicorn incident.app:app --host 127.0.0.1 --port 9095` (same as `make incident-receiver`); one `{"incident_id", "path", "created_at"}` row per incident appended to `runs/incidents.jsonl` (`path` absolute). A receiver e2e starts gets the allowlisted env plus `INCIDENT_*`. |
| P3 verify (checked against anish/verify) | `python -m verify apply-and-check --contract C --incident I --patch P --window W --timeout T` (writes `runs/<incident>/apply.json`, P3 schema); `python -m verify run --contract C --incident I --window W --timeout T --out verify.json`; contracts named by family (`oom`) |
| P5 eval | optional per-run scorer `python -m verdict_eval.e2e_score --run-dir D --variant V --out score.json` (requested; P5 has `score_run()` but no per-run CLI yet) |
| P1 (checked against anish/cluster) | `make status` (`scripts/status.sh`) exits 0 only when every row is green; output containing `TODO` counts as not implemented (main's stub) |

## Where things go

- `runs/<run_id>/`: what the agent sees: `incident.json`, `evidence.json`, `verdict.json`, `apply.json`, `verify.json`, `runlog.jsonl`. No ground truth, no fault id.
- `results/e2e/<run_id>/`: operator side: `e2e.json` (fault id, every step, facts), `report.txt`, `logs/<step>.log`, `score.json`. Git-ignored.
- `docs/integration/<date>.md`: the evening report; `gates.md` + `gates-state.yaml`: the daily gates.
