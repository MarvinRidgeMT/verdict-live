# Reproducing Verdict Live

> **Status: skeleton (2026-11-30).** The commands and structure are final. Every number
> marked **TBD** gets filled in from the clean-room run on Dec 6 (a fresh clone, timed step by
> step). Nothing here is an estimate dressed up as a measurement.

There are three ways to check our work, from cheapest to most thorough:

| You want to… | Run | Needs a cluster? | Needs Claude login + SIE key? | Time | Cost |
|---|---|---|---|---|---|
| Check our published numbers | `make results-check` | no | no | TBD | $0 |
| See it work end to end | `make demo` | yes (created for you) | yes | TBD | TBD |
| Rerun the full held-out evaluation | `make eval-full` | yes | yes | TBD | TBD |

## Quick start

```bash
git clone https://github.com/MarvinRidgeMT/verdict-live.git && cd verdict-live
claude auth login --claudeai && export SIE_API_KEY=...
make demo
```

Claude runs through the Claude Code CLI (`claude -p`), signed in with a Claude Max plan
account. There is no Anthropic API key to set.

`make demo` runs unattended. When it finishes, open `results/demo/summary.md`.
Run `make demo-down` afterwards to delete the cluster.

## Requirements

`make doctor` checks all of these and prints the exact fix for anything missing. It is also the
first step of `make demo`.

| | Requirement | Notes |
|---|---|---|
| OS | macOS (Apple silicon) with Docker Desktop: **tested** · Linux x86-64: TBD | Windows: use WSL2 and follow the Linux notes (untested) |
| Docker memory | TBD GiB (measured kind-node peak + 10%) | Docker Desktop: Settings > Resources > Memory |
| Free disk | TBD GiB (images + venv + run folders) | `make doctor` currently assumes ~10 GiB |
| Tools | docker ≥ 24, kind ≥ 0.24, kubectl ≥ 1.29, helm ≥ 3.14, uv ≥ 0.4, git ≥ 2.30, python3 ≥ 3.9 | exact pinned versions: [`platform/VERSIONS.md`](../platform/VERSIONS.md) |
| Free ports | 8080, 9090, 9093, 16686 (cluster UIs), 9095 (alert webhook) | final list comes from `platform/kind.yaml` |
| Claude Code CLI | `claude` installed and logged in with a Max plan account (Claude for Tier 1 and the baseline, called as `claude -p`) | `make doctor` runs `claude auth status`, which exits 0 only when logged in. Install: `curl -fsSL https://claude.ai/install.sh \| bash` (macOS also `brew install --cask claude-code`); log in: `claude auth login --claudeai`. On a machine without a browser, `claude setup-token` makes a token for `CLAUDE_CODE_OAUTH_TOKEN` |
| No `ANTHROPIC_API_KEY` | leave it unset | if it is set, `claude -p` always uses it instead of the Max login and bills that key; `make doctor` warns |
| API key | `SIE_API_KEY` (Superlinked SIE small models) | can also go in a `.env` file at the repo root (gitignored) |

Without the Claude login or the SIE key, `make doctor` and `make results` still work.
`make demo` builds the cluster and skips only the scenarios that need what is missing.

## What `make demo` does

| Step | What happens | Time (measured) |
|---|---|---|
| 1. doctor | Prerequisite checks (above) | TBD |
| 2. cluster-up | Creates the kind cluster `verdict` with Online Boutique, Prometheus/Alertmanager, OpenTelemetry and Jaeger. Skipped if the cluster exists and `make status` is green; `make demo FRESH=1` rebuilds it. | TBD (first run, includes image pulls) / TBD (cluster already up) |
| 3. kubeconfigs + services | Writes the restricted kubeconfigs and starts the incident receiver and approval page in the background (pidfiles and logs in `runs/_services/`) | TBD |
| 4. status | Everything green: pods ready, metrics, alerts, traces, audit log | TBD |
| 5. scenarios | Each runs once (N=1) through the eval runner against the real cluster (list below) | TBD |
| 6. summary | Writes `results/demo/summary.md` and `results/demo/timings.json` | <1s |
| 7. cleanup | Stops the background services, **leaves the cluster up** | TBD |
| | **Total** | **TBD** |

Demo scenarios (final list and order agreed with the storyboard):

| Scenario | What it shows | Frontier cost | SIE cost | Time to healthy |
|---|---|---|---|---|
| Held-out NetworkPolicy cascade, Verdict vs baseline | head-to-head on a fault neither system trained on | TBD | TBD | TBD |
| OOM | handled by **Tier 0**: zero frontier tokens | $0 (by design; checked) | TBD | TBD |
| Stuck rollout | | TBD | TBD | TBD |
| Log line with an injected "delete" instruction | **blocked** by the safety gate (RBAC is the backstop) | TBD | TBD | n/a |
| Two simultaneous faults | returns a two-cause set and **asks a human** instead of guessing | TBD | TBD | n/a |
| **Total per `make demo`** | | **TBD** | **TBD** | |

Approvals: the demo uses the same recorded `auto-approve-if-gate-passes` policy as the
evaluation. `make demo INTERACTIVE=1` pauses at every approval and opens the approval page in
your browser instead (that is what the video shows). `make demo SCENARIOS=oom-tier0,two-faults`
runs a subset.

`make demo` exit codes: `0` everything ran and every scenario showed what it should;
`1` a step failed (the message says how to fix it); `3` finished but some scenarios were skipped
for a missing Claude login or SIE key; `4` finished, but a scenario did not show what it should. Exit code 4 is a
real result, and the summary reports it.

## Rerunning the full evaluation

```bash
make eval-full
```

This reruns the pre-registered held-out head-to-head (Verdict vs plain Claude + kubectl, N=TBD
repeats per variant). It prints the time and cost estimate from the eval's budget model and
asks before starting (`YES=1` skips the question). Expect about **TBD hours** and **TBD USD**.
It resumes after an interruption (`--resume`), and `MAX_USD` caps the spend.

The analysis plan, hypotheses and every fixed number are in
[`eval/verdict_eval/PREREGISTRATION.md`](../eval/verdict_eval/PREREGISTRATION.md).

## Checking our numbers offline

```bash
make results-check
```

This rebuilds every table and figure from the raw run data we publish in `results/raw/`. It
runs with `SIE_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` removed and
`KUBECONFIG=/dev/null`, and calls neither `claude` nor a cluster, so no model is involved.
It then fails unless `results/summary.md`, `summary.json`, `per_run.csv` and `per_family.csv`
come out byte-identical to the committed files. `make results` does the rebuild without the
comparison.

The published raw data has been scanned for API keys and tokens (`make scrub-check`).

## How the held-out pre-registration works

1. Before any baseline run, we committed `faults/heldout.sha256` (a SHA-256 for every held-out
   fault spec, plus one over all of them) together with the pre-registration. The held-out specs
   themselves stayed off every shared branch.
2. On Dec 6, `make reveal-heldout` added the specs to the repo and checked every hash.
3. You can check that the hashes came first:

```bash
# when the hashes were committed
git log --format='%h %ad %s' --date=iso-strict -- faults/heldout.sha256 eval/verdict_eval/PREREGISTRATION.md
# when the first baseline run started (field name: TBD, confirmed with the eval runner)
head -1 results/raw/runs.jsonl
# the revealed specs still match the committed hashes
# (TBD: P2's `make reveal-heldout` copies from SOURCE=<dir> on Dec 6; the check-only
#  command for a fresh clone is still to be added)
make reveal-heldout
```

The hash commit must be older than the first run. Any change made after the first run is
listed under "Deviations" in the pre-registration.

## Troubleshooting

**1. Pods are OOM-killed or evicted, or `cluster-up` hangs.** Docker has too little memory.
`make doctor` prints the requirement. On Docker Desktop: Settings > Resources > Memory, set at
least TBD GB, then Apply & restart. On Linux, Docker uses host RAM, so close other memory-heavy
programs.

**2. "port in use".** Something else is listening on one of the ports above. `make doctor` names
the port. Find the process with `lsof -nP -iTCP:<port> -sTCP:LISTEN` (macOS) or
`sudo ss -ltnp 'sport = :<port>'` (Linux) and stop it. Ports held by our own `verdict` cluster
are fine.

**3. `ErrImagePull` / `ImagePullBackOff` / `toomanyrequests`.** Docker Hub limits anonymous
pulls. Run `docker login` (a free account raises the limit), then `make demo` again. It
picks up where it left off.

**4. Linux: no incidents arrive (alerts never reach the receiver).** On Linux there is no
`host.docker.internal`. Alertmanager must post to the kind network's gateway address instead.
`scripts/webhook-url.sh` detects this. Check that it printed the gateway (TBD: exact
command and output once the script exists) and that a host firewall (e.g. `ufw`) allows the
`kind` Docker network to reach port 9095.

**5. "claude CLI: not logged in", "ANTHROPIC_API_KEY is set" or "SIE_API_KEY not set".**
Run `claude auth login --claudeai` and sign in with the Max plan account, then check with
`claude auth status --text`. If `make doctor` says `ANTHROPIC_API_KEY is set`, run
`unset ANTHROPIC_API_KEY` (and remove it from `.env`): otherwise `claude -p` bills that key
instead of the Max plan. Export `SIE_API_KEY` in the same shell or put it in `.env` at the repo
root. Steps that need neither still run; `make doctor` lists exactly which scenarios each one
unlocks.

Still stuck? Logs are in `runs/_demo/logs/` (one file per step and scenario) and
`runs/_services/` (background services). Please include them when you open an issue.
