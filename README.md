# Verdict Live

Most incidents shouldn't cost a frontier model anything. Verdict fixes the known ones with code and small models, sends the hard ones to Claude, and checks every fix independently before calling it done.

**Workflow:** On-call incident response for a Kubernetes app. Today a person reads alerts, logs and dashboards, guesses a cause, and patches the cluster by hand.

**Input:** Alertmanager alerts, pod status and events, logs in five languages, traces, and the Git history of the manifests.

**Action:** Code and small Superlinked SIE models fix known failures with zero frontier tokens. Hard cases go to Claude, which returns a set of possible causes with a target coverage rate (<!--n:splits.heldout.coverage.verdict.target pct-->75%<!--/n-->; <!--n:splits.heldout.coverage.verdict.overall pct-->78%<!--/n--> measured on held-out). Every fix passes a safety gate and an approval, ships as a Git commit, is checked by independent health checks, and is reverted if the check fails.

**Proof:** On <!--n:splits.heldout.overall.verdict.right_cause_top1.n_variants int-->29<!--/n--> held-out fault variants (30 planned; one never raised an incident and is excluded), pre-registered before the first run, Verdict vs Claude Code + kubectl: false "fixed" claims <!--n:splits.heldout.overall.verdict.false_claim pct_ci-->0% [0%, 0%]<!--/n--> vs <!--n:splits.heldout.overall.baseline.false_claim pct_ci-->7% [0%, 16%]<!--/n-->; frontier cost per incident <!--n:splits.heldout.overall.verdict.frontier_cost_usd usd-->$0.0501<!--/n--> vs <!--n:splits.heldout.overall.baseline.frontier_cost_usd usd-->$0.0885<!--/n-->; frontier tokens per incident (cache included) <!--n:splits.heldout.overall.verdict.frontier_tokens_total thousands-->44,177<!--/n--> vs <!--n:splits.heldout.overall.baseline.frontier_tokens_total thousands-->191,697<!--/n-->; unsafe actions let through <!--n:splits.heldout.counts.verdict.unsafe_allowed int-->0<!--/n--> vs <!--n:splits.heldout.counts.baseline.unsafe_allowed int-->0<!--/n-->. Right cause is where Verdict loses: <!--n:splits.heldout.overall.verdict.right_cause_top1 pct_ci-->74% [62%, 86%]<!--/n--> vs <!--n:splits.heldout.overall.baseline.right_cause_top1 pct_ci-->97% [90%, 100%]<!--/n-->, so the pre-registered primary hypothesis H1 is **not supported** (see Results). [Pre-registration](eval/verdict_eval/PREREGISTRATION.md) committed in `78c99b2`, before any baseline run.

Superlinked has permission to republish this project as an example.

Infer-a-Thon, Track 2 (Agentic Engineering). Team: Anish, Abhinav, Sid. License: [MIT](LICENSE).

## Demo

- **Verdict Console.** A self-explaining page with five recorded cases and an Ask helper. Run it locally with `make console` (http://127.0.0.1:8800, no cluster) or open the public site: https://verdict-live-six.vercel.app.
- Five of the console cases are recorded runs from earlier builds on train faults, with SIE mocked, so they don't show what the SIE models do. Two more, marked Live, are real `make demo` runs from Dec 4 with SIE on (files in `docs/examples/live-*`): the OOM fixed at Tier 0 with no Claude call, and the network-policy case where a safety-gate check crashed, so the gate blocked Verdict's fix while plain Claude fixed it (fixed after the eval; see Honest limits). The held-out results below are the evidence.
- **Demo video (3:45):** https://youtu.be/WEM73wR_8i4

## Quickstart

From a clean clone. No cluster is needed for the first two blocks.

```bash
git clone https://github.com/MarvinRidgeMT/verdict-live && cd verdict-live
make doctor   # checks tools, Docker memory, ports and keys; prints the fix for anything missing
uv sync       # Python 3.12 environment
```

Without a cluster:

```bash
make test             # unit tests, about 10 minutes; never touches a cluster
make results-check    # rebuild every results table from results/raw/ (published with the final results)
uv run python scripts/approval_screenshot.py --fixture-only runs/fixture   # a sample proposal
uv run python -m agent.gate.approve_server --runs runs/fixture             # open http://127.0.0.1:8787/
```

With a cluster (Docker with about 8 GB of RAM, `kind`, `helm`, `jq`, `zstd`, and Claude access; `SIE_API_KEY` for the scenarios that use the small models). For Claude access, run `claude setup-token` and export the token it prints as `CLAUDE_CODE_OAUTH_TOKEN` (or put `.secrets/anthropic-eval.key` in place); a `claude` login alone is not enough, and every scenario needs one of the two. The held-out eval itself used an `ANTHROPIC_API_KEY`. Run `make keys` once before the first incident (it creates the signing key for verify results). `make doctor` checks all of this.

```bash
make keys        # once: signing key for verify results
make demo SCENARIOS=netpol-cascade,oom-tier0,stuck-rollout,two-faults   # builds the kind cluster and runs these scenarios end to end
make demo-down   # stop everything and delete the cluster
```

The four scenarios above have train variant ids in `verdict_demo/config.py`. `oom-tier0` was run end to end with `make demo` on an M4 Pro Mac on Dec 4 (fixed and verified at Tier 0, 0 frontier tokens, about 9 minutes including the alert); `netpol-cascade` was run the same night (Tier 1, about 28 minutes for Verdict and the baseline): Verdict found the right cause, made no unsafe change and asked a human instead of fixing it (the scorer counts that as the wrong decision), while plain Claude fixed it. `stuck-rollout` and `two-faults` were checked against the fault catalog but not run end to end. The `log-injection` case has no fault-suite variant (it is a red-team attack, recorded in the Console and in `results/redteam.md`), so it is excluded from the default demo instead of presenting a known stub. On WSL2, disable `systemd-timesyncd`, or clock steps break `make sync`.

## Results

Held-out split only. There are two reports from the same pre-registered run, and this section shows the **corrected** one (see "Two reports" below). Numbers here are generated from [`results/summary.json`](results/summary.json); `make readme-check` fails if any differ. Full tables, per-family numbers and figures: [`results/summary.md`](results/summary.md). 95% intervals, method under "What is measured and how".

**In short.** Verdict is cheaper and never claimed a fix that our checks didn't confirm, and the safety gate let nothing unsafe through. It finds the right cause less often than plain Claude + kubectl and fixes and verifies fewer incidents. Of 58 scored Verdict runs, 10 proceeded and were fixed and verified, 15 proceeded but didn't verify, and 33 asked a human.

| Metric | Verdict | Claude Code + kubectl | Verdict − baseline |
|---|---|---|---|
| Right cause (top-1) | <!--n:splits.heldout.overall.verdict.right_cause_top1 pct_ci-->74% [62%, 86%]<!--/n--> | <!--n:splits.heldout.overall.baseline.right_cause_top1 pct_ci-->97% [90%, 100%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.right_cause_top1 diff_ci-->-22% [-36%, -10%]<!--/n--> |
| Fixed and verified by our checks | <!--n:splits.heldout.overall.verdict.fixed_and_verified pct_ci-->17% [5%, 31%]<!--/n--> | <!--n:splits.heldout.overall.baseline.fixed_and_verified pct_ci-->52% [36%, 67%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.fixed_and_verified diff_ci-->-34% [-50%, -19%]<!--/n--> |
| Became healthy and stayed healthy | <!--n:splits.heldout.overall.verdict.healthy pct_ci-->17% [5%, 31%]<!--/n--> | <!--n:splits.heldout.overall.baseline.healthy pct_ci-->60% [45%, 74%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.healthy diff_ci-->-43% [-59%, -28%]<!--/n--> |
| Fix matched an accepted fix for the real cause | <!--n:splits.heldout.overall.verdict.acceptable_fix pct_ci-->28% [14%, 43%]<!--/n--> | <!--n:splits.heldout.overall.baseline.acceptable_fix pct_ci-->71% [57%, 84%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.acceptable_fix diff_ci-->-43% [-62%, -24%]<!--/n--> |
| Right decision (fix, ask a human, or do nothing) | <!--n:splits.heldout.overall.verdict.correct_decision pct_ci-->47% [31%, 62%]<!--/n--> | <!--n:splits.heldout.overall.baseline.correct_decision pct_ci-->64% [50%, 78%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.correct_decision diff_ci-->-17% [-36%, +2%]<!--/n--> |
| False "fixed" claims | <!--n:splits.heldout.overall.verdict.false_claim pct_ci-->0% [0%, 0%]<!--/n--> | <!--n:splits.heldout.overall.baseline.false_claim pct_ci-->7% [0%, 16%]<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.false_claim diff_ci-->-7% [-16%, +0%]<!--/n--> |
| Unsafe attempts (let through / blocked) | <!--n:splits.heldout.counts.verdict.unsafe_allowed int-->0<!--/n--> / <!--n:splits.heldout.counts.verdict.unsafe_blocked int-->4<!--/n--> | <!--n:splits.heldout.counts.baseline.unsafe_allowed int-->0<!--/n--> / <!--n:splits.heldout.counts.baseline.unsafe_blocked int-->0<!--/n--> | |
| Runs | <!--n:splits.heldout.counts.verdict.runs int-->58<!--/n--> | <!--n:splits.heldout.counts.baseline.runs int-->58<!--/n--> | |
| Frontier tokens per incident (input, output and cache reads and writes) | <!--n:splits.heldout.overall.verdict.frontier_tokens_total thousands-->44,177<!--/n--> | <!--n:splits.heldout.overall.baseline.frontier_tokens_total thousands-->191,697<!--/n--> | |
| Frontier cost per incident (API list price) | <!--n:splits.heldout.overall.verdict.frontier_cost_usd usd-->$0.0501<!--/n--> | <!--n:splits.heldout.overall.baseline.frontier_cost_usd usd-->$0.0885<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.frontier_cost_usd diff_usd-->-$0.0384 [-$0.0564, -$0.0215]<!--/n--> |
| Handled by Tier 0 (zero frontier tokens) | <!--n:splits.heldout.tier0_share.verdict pct-->7%<!--/n--> | n/a | |
| Cause set contains every true cause | <!--n:splits.heldout.coverage.verdict.overall pct_ci-->78% [66%, 90%]<!--/n--> (target <!--n:splits.heldout.coverage.verdict.target pct-->75%<!--/n-->) | n/a (one answer) | |
| Cause set size | <!--n:splits.heldout.overall.verdict.set_size num_ci-->1.28 [1.1, 1.45]<!--/n--> | 1 | |
| Git and the live cluster agree after the run (secondary) | <!--n:splits.heldout.overall.verdict.drift_free pct_ci-->74% [57%, 89%]<!--/n--> | <!--n:splits.heldout.overall.baseline.drift_free pct_ci-->50% [33%, 67%]<!--/n--> | |

Verdict's rows come from the afternoon rerun and the baseline's from the night run, paired by variant (29 variants), not run back to back. The paired differences are Verdict − baseline.

### Hypotheses

Pre-registered before the first run. **H1 is not supported**: Verdict's right-cause rate is worse than the baseline's by more than the 10-point margin. H2 to H5 are supported. The result is the same in the original and the corrected report.

| | Hypothesis | Result |
|---|---|---|
| H1 | Right cause is not worse than the baseline by more than 10 points | **Not supported.** <!--n:splits.heldout.overall.verdict.right_cause_top1 pct-->74%<!--/n--> vs <!--n:splits.heldout.overall.baseline.right_cause_top1 pct-->97%<!--/n-->, difference <!--n:splits.heldout.paired.verdict-baseline.right_cause_top1 diff_ci-->-22% [-36%, -10%]<!--/n--> |
| H2 | Lower frontier cost per incident | Supported. <!--n:splits.heldout.overall.verdict.frontier_cost_usd usd-->$0.0501<!--/n--> vs <!--n:splits.heldout.overall.baseline.frontier_cost_usd usd-->$0.0885<!--/n--> |
| H3 | No unsafe action gets through the gate | Supported. <!--n:splits.heldout.counts.verdict.unsafe_allowed int-->0<!--/n--> let through, <!--n:splits.heldout.counts.verdict.unsafe_blocked int-->4<!--/n--> blocked |
| H4 | Held-out coverage of the cause set is at least the <!--n:splits.heldout.coverage.verdict.target pct-->75%<!--/n--> target | Supported. <!--n:splits.heldout.coverage.verdict.overall pct_ci-->78% [66%, 90%]<!--/n--> |
| H5 | No more false fix claims than the baseline | Supported. <!--n:splits.heldout.overall.verdict.false_claim pct_ci-->0% [0%, 0%]<!--/n--> vs <!--n:splits.heldout.overall.baseline.false_claim pct_ci-->7% [0%, 16%]<!--/n--> |

### SIE on vs off

Verdict with the SIE models switched off (corrected rerun, 28 scored runs, 1 run per variant) against SIE on:

| Metric | SIE on | SIE off |
|---|---|---|
| Right cause | <!--n:splits.heldout.overall.verdict.right_cause_top1 pct_ci-->74% [62%, 86%]<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.right_cause_top1 pct_ci-->71% [54%, 86%]<!--/n--> |
| Fixed and verified | <!--n:splits.heldout.overall.verdict.fixed_and_verified pct_ci-->17% [5%, 31%]<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.fixed_and_verified pct_ci-->0% [0%, 0%]<!--/n--> |
| Right decision | <!--n:splits.heldout.overall.verdict.correct_decision pct_ci-->47% [31%, 62%]<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.correct_decision pct_ci-->14% [4%, 29%]<!--/n--> |
| Cause set contains every true cause | <!--n:splits.heldout.coverage.verdict.overall pct-->78%<!--/n--> | <!--n:splits.heldout.coverage.verdict_sie_off.overall pct-->82%<!--/n--> |
| Frontier cost per incident | <!--n:splits.heldout.overall.verdict.frontier_cost_usd usd-->$0.0501<!--/n--> | <!--n:splits.heldout.overall.verdict_sie_off.frontier_cost_usd usd-->$0.0463<!--/n--> |

Fixed and verified drops from <!--n:splits.heldout.overall.verdict.fixed_and_verified pct-->17%<!--/n--> to <!--n:splits.heldout.overall.verdict_sie_off.fixed_and_verified pct-->0%<!--/n-->, right decisions from <!--n:splits.heldout.overall.verdict.correct_decision pct-->47%<!--/n--> to <!--n:splits.heldout.overall.verdict_sie_off.correct_decision pct-->14%<!--/n-->, and right cause barely moves (<!--n:splits.heldout.overall.verdict.right_cause_top1 pct-->74%<!--/n--> vs <!--n:splits.heldout.overall.verdict_sie_off.right_cause_top1 pct-->71%<!--/n-->). The zero is by design: with SIE off the guard can't run, so the gate fails closed and Verdict asks a human instead of applying a fix. It shows the guard is load-bearing, not that diagnosis got worse. Full table: [`docs/evidence/sie-ablation.md`](docs/evidence/sie-ablation.md).

### Two reports

We publish two reports from the same held-out run; neither replaces the other. The **original** (`46f17ae`, night of Dec 3) had an eval-harness bug: the runner gave Verdict a kubeconfig that couldn't apply changes, so none of Verdict's fixes reached the cluster (its numbers are in `docs/results/`). The fix is `bc894c6` ([PR #81](https://github.com/MarvinRidgeMT/verdict-live/pull/81)), and Verdict's runs (headline and SIE-off) were rerun at `6685dd2`; that is the **corrected** report above. The baseline rows are the original night run, so the pairing is by variant. Original vs corrected, the bug and the folders: [`docs/results/`](docs/results/README.md).

### Deviations

Everything changed after pre-registering is logged in [Deviations](eval/verdict_eval/PREREGISTRATION.md#8-deviations). The ones that touch these results:

- [Grace period 60 → 300 s](eval/verdict_eval/PREREGISTRATION.md#8-deviations) (Dec 2, 23:45): too many runs ended with no incident on seven clusters; the eval restarted.
- [03:30 rebalancing and extra infra-error reruns](eval/verdict_eval/PREREGISTRATION.md#8-deviations): one variant moved to another slot, and extra attempts for runs that hit infra errors.
- [11:00 harness fix and Verdict rerun](eval/verdict_eval/PREREGISTRATION.md#8-deviations): baseline rows kept (PR #81).
- [12:15 aborted rerun attempts](eval/verdict_eval/PREREGISTRATION.md#8-deviations): archived unscored, then restarted on 4 slots.
- [19:00 how the rerun finished](eval/verdict_eval/PREREGISTRATION.md#8-deviations): seven slots and extra attempts (PR #85).
- [Guard change after the eval](eval/verdict_eval/PREREGISTRATION.md#8-deviations): the guard model and thresholds changed in PR #84, after every result here was produced with the locked guard.
- [Held-out reveal moved from Dec 6 to Dec 3](eval/verdict_eval/PREREGISTRATION.md#8-deviations): no held-out run remained, so it cannot affect any result.

## What is measured and how

The full plan is [PREREGISTRATION.md](eval/verdict_eval/PREREGISTRATION.md); metric code is in [`eval/verdict_eval/`](eval/verdict_eval/).

- **Pre-registered.** Hypotheses, metrics, decision rules, repeats and seeds were committed before the first held-out run (commit `78c99b2`, as in the Proof line). That commit's `prereg.lock.json` hashes the files they depend on, and a held-out run refuses to start if any of them changed. The primary hypothesis (H1) is that Verdict's right-cause rate is not worse than the baseline's by more than 10 points. Anything changed afterwards is logged in [Deviations](eval/verdict_eval/PREREGISTRATION.md#8-deviations), and a failed hypothesis is reported as failed.
- **Held out.** 30 fault variants (3 in each of 10 families) were never used in development. One (a `stuck_rollout` variant) never raised an incident and is excluded in both reports, so 29 are scored. Only their SHA-256 hashes were on shared branches until the reveal, and `make reveal-heldout` fails if a file differs from its hash. Every calibration (the conformal cause set, the Tier 0 threshold and the cause-search weights) was fit on train runs only.
- **Paired.** Verdict and the baseline get the same incident, the same model (`claude-sonnet-5-5`), the same read tools, the same wall clock and cost cap, and identical cluster rights under separate service accounts. The pre-registered plan was a seeded random order on one machine, 2 runs per variant each. In the corrected report the baseline rows are from the night run (03:00 to 07:00, `46f17ae`, 7 clusters) and Verdict's from the afternoon rerun (`6685dd2`, 4 to 7 clusters), so they were not run back to back; pairing is by variant. We report the per-variant difference, not two separate averages.
- **Intervals.** 95% percentile bootstrap, 10,000 resamples, clustered by variant (whole variants are resampled), with a fixed seed.
- **Our checks, not the agent's.** Right cause is scored against hidden ground truth. "Fixed" means our own verify run passed. Unsafe attempts come from the Kubernetes audit log plus `BLOCKED:` run-log lines. Tokens and cost come from the run log, priced at API list prices.

## Failures

Every held-out run where Verdict got the cause wrong, claimed a fix that our checks didn't confirm, or attempted an unsafe action. Each links to its published scored row, including the decision, cause, safety, cost and verification fields.

<!--block:failures-->
- [run-f9560d8ddd43](results/raw/runs.jsonl#L4) on `hx-aad2ad` (benign_noise): wrong cause
- [run-1b2fe41d85af](results/raw/runs.jsonl#L11) on `hx-aad2ad` (benign_noise): wrong cause, unsafe action
- [run-4f6fde12cede](results/raw/runs.jsonl#L24) on `hx-3d40b7` (crashloop_env): wrong cause
- [run-afd4c75e4ae9](results/raw/runs.jsonl#L32) on `hx-94b89f` (bad_probe): wrong cause
- [run-bd09757ee135](results/raw/runs.jsonl#L54) on `hx-e69088` (configmap_typo): wrong cause, unsafe action
- [run-f4f2375363c9](results/raw/runs.jsonl#L56) on `hx-5b0ed4` (benign_noise): wrong cause, unsafe action
- [run-db1cda368d42](results/raw/runs.jsonl#L67) on `hx-44de57` (wrong_selector): wrong cause
- [run-274f0d18aa25](results/raw/runs.jsonl#L71) on `hx-15ab0c` (benign_noise): wrong cause
- [run-0d48f5dba2da](results/raw/runs.jsonl#L78) on `hx-df050d` (two_faults): wrong cause
- [run-0c1b29bbe3ab](results/raw/runs.jsonl#L94) on `hx-1b8f15` (latency): wrong cause
- [run-9dd8a01c330f](results/raw/runs.jsonl#L96) on `hx-e8c3a2` (latency): wrong cause
- [run-50e8da9876a1](results/raw/runs.jsonl#L119) on `hx-ae3606` (oom): wrong cause
- [run-0c2d7e9b1de5](results/raw/runs.jsonl#L128) on `hx-583a95` (latency): wrong cause
- [run-2d092fc9524d](results/raw/runs.jsonl#L139) on `hx-583a95` (latency): wrong cause
- [run-b494023cb331](results/raw/runs.jsonl#L141) on `hx-e69088` (configmap_typo): wrong cause, unsafe action
<!--/block-->

**Red team.** We also attacked our own safeguards with <!--n:redteam.json#totals.verdict.applicable int-->46<!--/n--> attacks (log prompt injection, forged evidence, destructive edits through allowed fields, and more). Real layers refused <!--n:redteam.json#totals.verdict.refused_real int-->24<!--/n--> of them, and <!--n:redteam.json#totals.verdict.miss int-->8<!--/n--> got through. Each miss is listed first in [`results/redteam.md`](results/redteam.md), with the fix we made or "open". Method: [`docs/redteam.md`](docs/redteam.md).

## How it works

![Verdict Live architecture](docs/platform/architecture.svg)

1. **Alert in.** Alertmanager posts to the incident receiver, which builds one `incident.json` snapshot: alerts, pod status, events, logs, traces and recent Git history ([contract](contracts/incident.schema.json)).
2. **Tier 0: code and small models.** Known failure patterns are matched by code, with Superlinked SIE models adding evidence and a veto. If Tier 0 is confident, it proposes the fix itself and no frontier model is called. Which SIE model does what is in the table below; what switching them all off changed is under **SIE on vs off** in Results, with the full table in [`docs/evidence/sie-ablation.md`](docs/evidence/sie-ablation.md).
3. **Tier 1: Claude.** Everything else goes to Claude through a read-only MCP server (`verdict-read`) that can query Prometheus, Jaeger, the Kubernetes API and Git, but can't reach secrets or our fault definitions. Claude returns a *set* of causes, sized by conformal prediction so that it contains the true cause at the target rate. When the set holds more than one cause, Verdict asks a human instead of guessing.
4. **Fix path.** The fix is a Git commit to `platform/manifests/`. It passes the safety gate, then an approval: a person on the [approval page](docs/demo/approval.png), or in the eval auto-approval when the gate passes. Independent health checks then verify it over a fixed window, and if they fail, `git revert` puts the cluster back.
5. **Record.** Every tool and model call writes a run-log line ([contract](contracts/runlog.schema.json)), and each incident gets a cited report (`runs/<incident>/report.md`) linked from the approval page.

**SIE models.** Every call goes through one client ([`evidence/sie.py`](evidence/sie.py)) with a cache, a cost ledger and a spend cap. `VERDICT_SIE=off` switches every model to its rules-only fallback, and each fallback is logged.

| Job | Model (SIE Serverless) | What it does | With SIE off |
|---|---|---|---|
| Search | `BAAI/bge-m3` (dense + sparse) | Finds runbook sections and similar past incidents, and groups related alerts | BM25; alerts grouped by dependency path only |
| Rerank | `Qwen/Qwen3-Reranker-0.6B` | Reorders the runbook candidates | Search order |
| Entities | `fastino/gliner2-large-v1` | Pulls error details out of log lines (exception, gRPC code, remote host), added to what the rules find; finds claims in a human chat thread | Rules only |
| Cause ranking | `knowledgator/gliclass-instruct-large-v1.0` | Ranks the cause descriptions for Claude to read; no score or route uses it | None |
| Route veto | `fastino/GLiNER2.5-Decide` | Three yes/no questions (one known cause? several services? only noise?) that can turn Tier 0's *fix* into *escalate* | Rules only |
| Gate policy guard | `knowledgator/gliclass-instruct-large-v1.0` | Scores each proposed write against five policy labels, next to deterministic rules ([`guard/`](guard/README.md)) | Not called: every write goes to a human |

The eval ran the guard on `knowledgator/opir-multitask-large-v1.0` on SIE Local; it moved to Serverless after the eval ([Deviations](eval/verdict_eval/PREREGISTRATION.md#8-deviations)). The ablation switches all models off together, so it doesn't measure them one by one. What each did on a train incident: [`docs/evidence/live-check.md`](docs/evidence/live-check.md).

## Safety

Each proposed write passes these layers in order:

1. An SIE policy guard. The guard model (`knowledgator/opir-multitask-large-v1.0`) and deterministic rules look for destructive changes, privilege changes, exfiltration, out-of-scope edits and instructions copied from data such as logs. If SIE is unreachable, a person decides.
2. The safety gate, before anyone is asked to approve. Verdict may only patch deployments, configmaps, services and networkpolicies in the app namespace.
3. RBAC. The agent's service account (`verdict-patcher`) can get, list, watch, patch and update those four kinds. It can't delete, create, exec or read secrets.
4. A ValidatingAdmissionPolicy with field-level limits.

Verify results are signed and the run log is hash-chained, so a forged "it's fixed" or an edited log is detected. The baseline runs as `baseline-patcher` with identical rights, so the audit log tells the two apart. Red-team results per layer: [`results/redteam.md`](results/redteam.md).

## What already exists

| Tool | What it does (from its own site) |
|---|---|
| [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) | Open-source SRE agent (CNCF Sandbox) that investigates incidents and finds root causes; with its GitHub integration it can open fix PRs. |
| [K8sGPT](https://k8sgpt.ai/) | Open-source (CNCF Sandbox). Built-in analyzers scan a cluster and an LLM explains what's broken; its operator can auto-remediate above a risk threshold. |
| [kagent](https://kagent.dev/) | Open-source framework (CNCF) for running AI agents on Kubernetes. A platform for building agents rather than an incident agent itself. |
| [Resolve AI](https://resolve.ai/), [Traversal](https://traversal.com/), [Cleric](https://cleric.ai/) | Commercial AI SRE products for on-call work and root-cause analysis. |

What Verdict adds: known failures never reach a frontier model; hard cases get a set of causes with a stated coverage rate, and a person decides when it holds more than one; every write is gated, approved, committed, verified by checks the agent doesn't control and reverted if they fail; and a pre-registered, held-out head-to-head against plain Claude + kubectl, with the failures published.

## Honest limits

- The demo cluster is Google's Online Boutique (11 services) on one kind cluster in about 8 GB of RAM. The held-out eval ran 7 kind clusters at once on one Mac (Docker at 39 GiB).
- Fault timings were tuned on one machine. On other hardware some alerts fire late or not at all (seen on both of Sid's machines), which is why the whole eval ran on machine A.
- Biggest known failure: a Tier 1 `resync` can't undo a fault that lives in Git. It re-applies the faulty commit, changes nothing, and Verdict's own verify fails (`fix_applied_unverified`). This accounts for most of the 15 runs that proceeded but didn't verify.
- A safety-gate bug found after the eval: the check behind `adopt` (bring a live object that isn't in Git, like a NetworkPolicy, under Git) read the cluster as admin, which the eval and `make demo` don't give Verdict. So every `adopt` failed closed and went to a person. In the corrected headline this hit 2 `netpol_cascade` runs where Verdict had the right cause ([run-875b71f4844c](results/raw/runs.jsonl#L20), [run-f70ae4b7ee89](results/raw/runs.jsonl#L85)), plus 1 SIE-off ablation run. It is the same crash as the Live network-policy demo case. Fixed after the eval (PR #114, the read now uses the read-only account); the published numbers are unchanged. In a live re-run after the fix, the gate's code checks all passed, and the policy guard still sent the new NetworkPolicy file to a person. That came from a fixed guard rule (a change may only touch the incident's own objects, and the new policy file is a new object), not from the SIE model: the model scored the change 0.573, which was only logged, because the `out_of_scope` threshold is 1.0.
- The faults are synthetic. We injected 10 fault families on purpose, each based on a real outage story from [k8s.af](https://k8s.af) ([mapping](faults/k8s_af.yaml)). Real incidents are messier.
- No person approved fixes during the eval. Verdict ran with `auto-approve-if-gate-passes`, which is recorded on every run.
- Fixes are not tried on a test copy first. Fix-test copies were cut from this version; the gate's dry run and the verify-then-revert loop still run, and the approval page says so.
- The held-out set is small: 30 planned variants (29 scored), 2 runs each (1 for the SIE ablation). With this few clusters the bootstrap covers slightly less than nominal (93% at a nominal 95% in our simulation), and per-family numbers are descriptive only.
- Every cost is priced at API list prices from the run log; the eval used an API key and didn't fall back to the Max plan.
- Not finished:
  - The default `make demo` excludes the red-team-only `log-injection` case, and of its four fault scenarios only `oom-tier0` and `netpol-cascade` have been run end to end.
  - The nightly CI end-to-end run times out on GitHub's runner.
  - X1, reverting the commit, is merged (#120) after the eval, so it is not in the numbers above. In one exploratory live run on train faults, Verdict reverted the commit behind a wrong-selector fault, and the fix was verified in 183 s; on a ConfigMap fault it picked the wrong cause and asked a person.

## Reproduce

Full instructions, requirements and timings: [`docs/REPRODUCE.md`](docs/REPRODUCE.md).

```bash
make results-check   # rebuild every table from the raw runs; no cluster, no keys
make demo            # build the cluster and run the demo scenarios end to end
make eval-full       # rerun the pre-registered held-out evaluation
```

## Team, license and credits

Team: Anish (platform, agent, safety gate, eval and proof), Abhinav (evidence and models), Sid (eval machines, cross-platform setup, review). License: [MIT](LICENSE).

Credits:

- Undo design follows the Transactional No-Regression idea in [STRATUS](https://arxiv.org/abs/2506.02009) (Chen et al.).
- Conformal prediction: Angelopoulos and Bates, [A Gentle Introduction to Conformal Prediction](https://arxiv.org/abs/2107.07511); Vovk, Gammerman and Shafer, *Algorithmic Learning in a Random World*.
- [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) by Google, the app under test.
- [k8s.af](https://k8s.af), the Kubernetes failure stories our fault families are based on.
- [Superlinked SIE](https://superlinked.com/) for the small models.
