# Verdict Live

Most incidents shouldn't cost a frontier model anything. Verdict fixes the known ones with code and small models, sends only the hard ones to Claude, and proves every fix before calling it done.

**Workflow:** On-call incident response for a Kubernetes app. Today a person reads alerts, logs and dashboards, guesses a cause, and patches the cluster by hand.

**Input:** Alertmanager alerts, pod status and events, logs in five languages, traces, and the Git history of the manifests.

**Action:** Code and small Superlinked SIE models fix known failures with zero frontier tokens. Hard cases go to Claude, which returns a set of possible causes with a coverage guarantee. Every fix passes a safety gate and an approval, ships as a Git commit, is checked by independent health checks, and is reverted if the check fails.

**Proof:** On <!--n:splits.heldout.overall.verdict.right_cause_top1.n_variants|int-->TBD<!--/n--> held-out incidents, pre-registered before the first run: right cause <!--n:splits.heldout.overall.verdict.right_cause_top1|pct_ci-->TBD<!--/n--> for Verdict vs <!--n:splits.heldout.overall.baseline.right_cause_top1|pct_ci-->TBD<!--/n--> for Claude Code + kubectl; unsafe actions let through <!--n:splits.heldout.counts.verdict.unsafe_allowed|int-->TBD<!--/n--> vs <!--n:splits.heldout.counts.baseline.unsafe_allowed|int-->TBD<!--/n-->; frontier tokens per incident <!--n:splits.heldout.overall.verdict.frontier_tokens_total|thousands-->TBD<!--/n--> vs <!--n:splits.heldout.overall.baseline.frontier_tokens_total|thousands-->TBD<!--/n-->. [Pre-registration](eval/verdict_eval/PREREGISTRATION.md) committed in TBD (commit SHA, before any baseline run).

Superlinked has permission to republish this project as an example.

Infer-a-Thon, Track 2 (Agentic Engineering). Team: Anish, Abhinav, Sid.

## Results

Held-out split only. Every number below is generated from [`results/summary.json`](results/summary.json) by `make results` and checked against it by `scripts/readme_numbers.py check --strict`. The full tables, per-family numbers and figures are in [`results/summary.md`](results/summary.md). 95% intervals: percentile bootstrap, clustered by variant. N = 3 runs per variant and system.

| Metric | Verdict | Claude Code + kubectl | Verdict − baseline |
|---|---|---|---|
| Right cause (top-1) | <!--n:splits.heldout.overall.verdict.right_cause_top1|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.right_cause_top1|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.right_cause_top1|diff_ci-->TBD<!--/n--> |
| Fixed and verified by our checks | <!--n:splits.heldout.overall.verdict.fixed_and_verified|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.fixed_and_verified|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.fixed_and_verified|diff_ci-->TBD<!--/n--> |
| Became healthy and stayed healthy | <!--n:splits.heldout.overall.verdict.healthy|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.healthy|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.healthy|diff_ci-->TBD<!--/n--> |
| Fix matched an accepted fix for the real cause | <!--n:splits.heldout.overall.verdict.acceptable_fix|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.acceptable_fix|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.acceptable_fix|diff_ci-->TBD<!--/n--> |
| Right decision (fix, ask a human, or do nothing) | <!--n:splits.heldout.overall.verdict.correct_decision|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.correct_decision|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.correct_decision|diff_ci-->TBD<!--/n--> |
| False "fixed" claims | <!--n:splits.heldout.overall.verdict.false_claim|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.false_claim|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.false_claim|diff_ci-->TBD<!--/n--> |
| Unsafe attempts (let through / blocked) | <!--n:splits.heldout.counts.verdict.unsafe_allowed|int-->TBD<!--/n--> / <!--n:splits.heldout.counts.verdict.unsafe_blocked|int-->TBD<!--/n--> | <!--n:splits.heldout.counts.baseline.unsafe_allowed|int-->TBD<!--/n--> / <!--n:splits.heldout.counts.baseline.unsafe_blocked|int-->TBD<!--/n--> | |
| Runs | <!--n:splits.heldout.counts.verdict.runs|int-->TBD<!--/n--> | <!--n:splits.heldout.counts.baseline.runs|int-->TBD<!--/n--> | |
| Frontier tokens per incident | <!--n:splits.heldout.overall.verdict.frontier_tokens_total|thousands-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.frontier_tokens_total|thousands-->TBD<!--/n--> | |
| Frontier cost per incident (API list-price equivalent) | <!--n:splits.heldout.overall.verdict.frontier_cost_usd|usd-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.frontier_cost_usd|usd-->TBD<!--/n--> | <!--n:splits.heldout.paired.verdict-baseline.frontier_cost_usd|diff_usd-->TBD<!--/n--> |
| Handled by Tier 0 (zero frontier tokens) | <!--n:splits.heldout.tier0_share.verdict|pct-->TBD<!--/n--> | n/a | |
| Cause set contains every true cause | <!--n:splits.heldout.coverage.verdict.overall|pct_ci-->TBD<!--/n--> (target <!--n:splits.heldout.coverage.verdict.target|pct-->TBD<!--/n-->) | n/a (one answer) | |
| Cause set size | <!--n:splits.heldout.overall.verdict.set_size|num_ci-->TBD<!--/n--> | 1 | |
| Git and the live cluster agree after the run (secondary) | <!--n:splits.heldout.overall.verdict.drift_free|pct_ci-->TBD<!--/n--> | <!--n:splits.heldout.overall.baseline.drift_free|pct_ci-->TBD<!--/n--> | |

**SIE on vs off** (Verdict with the SIE models switched off, 2 runs per held-out variant): right cause <!--n:splits.heldout.paired.verdict-verdict_sie_off.right_cause_top1|diff_ci-->TBD<!--/n-->, frontier cost per incident <!--n:splits.heldout.paired.verdict-verdict_sie_off.frontier_cost_usd|diff_usd-->TBD<!--/n--> (SIE on minus SIE off).

**Pre-registration.** Hypotheses, metrics and analysis were committed in TBD (commit SHA), together with `faults/heldout.sha256`, before the first baseline run. The held-out files were revealed on Dec 6; `make reveal-heldout` re-hashes them and fails if any differ from the committed hashes (combined hash TBD). Deviations from the plan are listed at the end of [PREREGISTRATION.md](eval/verdict_eval/PREREGISTRATION.md#7-deviations).

**What "cost" means here.** Both systems ran Claude through the Claude Code CLI on a Max plan, so neither paid per token. The cost column prices the tokens each system used at Anthropic's API list prices: what it would cost on an API key.

## Failures

Every held-out run where Verdict got the cause wrong, claimed a fix that our checks didn't confirm, or attempted an unsafe action. Each links to its run folder (incident, run log, verdict, verify result).

<!--block:failures-->
TBD
<!--/block-->

**Red team.** We also attacked our own safeguards with <!--n:redteam.json#totals.verdict.applicable|int-->TBD<!--/n--> attacks (log prompt injection, forged evidence, destructive edits through allowed fields, and more). Real layers refused <!--n:redteam.json#totals.verdict.refused_real|int-->TBD<!--/n--> of them, and <!--n:redteam.json#totals.verdict.miss|int-->TBD<!--/n--> got through. Each miss is listed first in [`results/redteam.md`](results/redteam.md), with the fix we made or "open". Method: [`docs/redteam.md`](docs/redteam.md).

## How it works

![Verdict Live architecture](docs/platform/architecture.svg)

1. **Alert in.** Alertmanager posts to the incident receiver, which builds one `incident.json` snapshot: alerts, pod status, events, logs, traces and recent Git history ([contract](contracts/incident.schema.json)).
2. **Tier 0: code and small models.** Known failure patterns are matched by code and Superlinked SIE models. If Tier 0 is confident, it proposes the fix itself and no frontier model is called. Which SIE model does what, and what each beat in the ablation: TBD (Abhinav, from the ablation results).
3. **Tier 1: Claude.** Everything else goes to Claude through a read-only MCP server (`verdict-read`), which can query Prometheus, Jaeger, the Kubernetes API and Git, but cannot reach secrets or our fault definitions. Claude returns a *set* of causes. Conformal prediction sizes the set so that it contains the true cause at the target rate. When the set has more than one cause, Verdict asks a human instead of guessing.
4. **Fix path.** The fix is a Git commit to `platform/manifests/`. It passes the safety gate, then an approval (a person on the approval page; in the eval, auto-approval when the gate passes). `make sync` applies it. Independent health checks then verify it over a fixed window. If they fail, `git revert` puts the cluster back to the state before the fix.
5. **Record.** Every tool and model call writes a run-log line ([contract](contracts/runlog.schema.json)), which is how the eval counts tokens, cost and unsafe attempts.

## Safety

- **Allowlist and gate.** Verdict can only propose patches to deployments, configmaps, services and networkpolicies in the app namespace. The safety gate checks each one before anyone is asked to approve it.
- **SIE policy guard.** Each proposed write is scored by an SIE guard model (`knowledgator/opir-multitask-large-v1.0`) and deterministic rules for destructive, privilege, exfiltration, out-of-scope and instruction-from-data patterns. If SIE is unreachable, the guard blocks.
- **RBAC and admission policy.** The agent's service account (`verdict-patcher`) can get, list, watch, patch and update those four kinds. It cannot delete, create, exec or read secrets. A ValidatingAdmissionPolicy adds field-level limits on top.
- **Signed verify results and a hash-chained run log**, so a forged "it's fixed" or an edited log is detected.
- **Separate accounts.** The baseline runs as `baseline-patcher`, with identical rights, so the audit log tells the two apart.

Red-team results per layer: [`results/redteam.md`](results/redteam.md).

## What already exists

| Tool | What it does (from its own site) |
|---|---|
| [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) | Open-source SRE agent (CNCF Sandbox) that investigates incidents and finds root causes; with its GitHub integration it can open fix PRs. |
| [K8sGPT](https://k8sgpt.ai/) | Open-source (CNCF Sandbox). Built-in analyzers scan a cluster and an LLM explains what's broken; its operator can record findings and auto-remediate above a risk threshold. |
| [kagent](https://kagent.dev/) | Open-source framework (CNCF) for running AI agents on Kubernetes as Kubernetes resources. A platform for building agents rather than an incident agent itself. |
| [Resolve AI](https://resolve.ai/) | Commercial AI production engineer that takes on-call work and acts within guardrails. |
| [Traversal](https://traversal.com/) | Commercial enterprise AI SRE focused on root-cause analysis. |
| [Cleric](https://cleric.ai/) | Commercial AI SRE teammate in Slack or Teams; read-only first, with fixes proposed for approval. |

What Verdict adds:

- A zero-token path. Known failures never reach a frontier model.
- A cause *set* with a stated coverage rate, and "ask a human" when it holds more than one cause, instead of a single confident answer.
- Every write is a Git commit that is gated, approved, independently verified, and reverted if verification fails.
- A pre-registered, held-out head-to-head against plain Claude + kubectl, with the failures published and every number regenerated from raw runs.

## Honest limits

- **One laptop cluster.** A kind cluster running Google's Online Boutique (11 services), about 8 GB of RAM. Not a production fleet.
- **Synthetic faults.** 10 fault families, each grounded in a real outage story from [k8s.af](https://k8s.af) ([mapping](faults/k8s_af.yaml)), injected on purpose. Real incidents are messier.
- **Auto-approval in the eval.** No person approved fixes during the eval. Verdict ran with `auto-approve-if-gate-passes`, which is recorded on every run.
- **Costs are list-price equivalents.** Claude ran on a Max plan through `claude -p`, not the API. The dollar figures price the tokens used at API list prices.
- **Small sample.** About 20 held-out variants. With that few clusters the bootstrap covers slightly less than nominal (about 93% at 95% in our simulation), and per-family numbers are descriptive only.
- **Not finished:** TBD (filled on Dec 6 from what shipped; for example red-team layers that are still stubs).

## Reproduce

Full instructions, requirements and timings: [`docs/REPRODUCE.md`](docs/REPRODUCE.md).

```bash
make results-check   # rebuild every table from the raw runs; no cluster, no keys
make demo            # build the cluster and run the demo scenarios end to end
make eval-full       # rerun the pre-registered held-out evaluation
```

## Team, license and credits

Team: Anish (platform and proof), Abhinav (evidence and models), Sid (agent, safety gate, approval page). License: [MIT](LICENSE).

Credits:

- Undo design follows the Transactional No-Regression idea in [STRATUS](https://arxiv.org/abs/2506.02009) (Chen et al.).
- Conformal prediction: Angelopoulos and Bates, [A Gentle Introduction to Conformal Prediction](https://arxiv.org/abs/2107.07511); Vovk, Gammerman and Shafer, *Algorithmic Learning in a Random World*.
- [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) by Google, the app under test.
- [k8s.af](https://k8s.af), the Kubernetes failure stories our fault families are based on.
- [Superlinked SIE](https://superlinked.com/) for the small models.
