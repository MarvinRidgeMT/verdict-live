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
| `VERDICT_VERIFY_APPLY_CMD` | verify apply-and-check | `{verdict}` `{run_dir}` `{out}` `{python}` |

Example: `VERDICT_AGENT_CMD="uv run python -m agent --incident {incident} --evidence {evidence} --run-dir {run_dir} --approval-policy {approval_policy}" make e2e EVIDENCE=mock`.

## What Sid and Abhinav must expose

Both commands run with the repo root as working directory, must exit 0 on success and non-zero on failure, and must finish within the timeouts in `integration/config.yaml` (`e2e.timeouts`: evidence 180 s, agent 600 s).

**Abhinav: evidence.** `python -m sie.evidence --incident <incident.json> --run-dir <dir>`
- Writes `<dir>/evidence.json` matching [`integration/schemas/evidence.schema.json`](../../integration/schemas/evidence.schema.json) (draft v0.1; change it with us, then P0 moves it to `contracts/`).
- Writes one run-log line per fact to `<dir>/runlog.jsonl` with `verdict_common.runlog.append_runlog`; the fact's `evidence_id` equals that line's `evidence_id`. Component `sie.<something>`.
- Logs: read them through the log pointers (`mcp_read` or `kubectl logs`); `incident.json` never holds log text. If a `logs/` folder sits next to `incident.json` (recorded fixtures), it holds `<pod>_<container>[.previous].log`.
- If your package or CLI name differs, change `components.evidence.real` in `integration/config.yaml`.

**Sid: agent.** `python -m agent --incident <incident.json> --evidence <evidence.json> --run-dir <dir> --approval-policy <policy>`
- Writes `<dir>/verdict.json` matching `contracts/verdict.schema.json`; every `evidence_ids` entry must exist in some line of `<dir>/runlog.jsonl`; every cause must be a label in `faults/causes.yaml`; `fix.patch` must `git apply` cleanly to `platform/manifests/` (paths `a/platform/manifests/...`).
- Appends its own run-log lines (model calls with tokens and cost) to `<dir>/runlog.jsonl`.
- With policy `auto-approve-if-gate-passes` and an approved fix, it calls verify apply-and-check itself: use the command in `$VERDICT_VERIFY_APPLY_CMD` (the pipeline exports it) and write `<dir>/apply.json`. If you'd rather the pipeline apply, set `components.agent.real.agent_applies: false`.
- The E2E holds the cluster lock and exports `VERDICT_CLUSTER_LOCK_HELD`; anything you run must not try to take the lock again while it is set (it would wait until the step times out).
- Never read `results/`, `faults/ground_truth/` or anything outside `<dir>`, the incident and the manifests.

## Interfaces assumed from the platform sessions (CONFIRM)

Copied from what P5's eval harness already codes against, so the two can't drift. All live in `integration/config.yaml`.

| Owner | Assumed |
|---|---|
| P2 faults | `python -m faults inject <variant> --run-id <run>`, `python -m faults clear --run-id <run>`; specs `faults/suite/train/<variant>.yaml` with `family`, `time_to_alert_s`, `verify_contract`; labels `faults/causes.yaml` |
| P4 incident | receiver health `http://localhost:8787/healthz`, start `python -m incident serve`; one `{"incident_id", "path"}` row per incident appended to `runs/incidents.jsonl` |
| P3 verify | `python -m verify apply-and-check --verdict V --run-dir D --out apply.json` (writes [`apply.schema.json`](../../integration/schemas/apply.schema.json)); `python -m verify run --contract C --incident-id I --window-s W --timeout-s T --out verify.json` |
| P5 eval | optional scorer `python -m verdict_eval.score --run-dir D --variant V --out score.json` |
| P1/P3 | `make status` exits 0 only when the cluster is green; output containing `TODO` counts as not implemented |

## Where things go

- `runs/<run_id>/`: what the agent sees: `incident.json`, `evidence.json`, `verdict.json`, `apply.json`, `verify.json`, `runlog.jsonl`. No ground truth, no fault id.
- `results/e2e/<run_id>/`: operator side: `e2e.json` (fault id, every step, facts), `report.txt`, `logs/<step>.log`, `score.json`. Git-ignored.
- `docs/integration/<date>.md`: the evening report; `gates.md` + `gates-state.yaml`: the daily gates.
