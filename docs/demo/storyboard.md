# Demo video: storyboard and narration

Target length **3:55** (the brief's limit is 4:00; keep 5 s spare). Recorded by Anish with
`make demo INTERACTIVE=1` (P8). The script below is about 410 words, under 3 minutes at 150
words a minute, which leaves room for pauses while the screen changes.

The brief asks the video to show: 3 real cases, how each was checked, a measured number, and an
unsafe action blocked or a "not sure" case. This cut shows four cases (OOM, NetworkPolicy
cascade, bad fix reverted, two faults), one blocked unsafe action and one "not sure" case.

Every number spoken sits in a number marker filled from `results/`, the same way as the README.
Run `uv run python scripts/readme_numbers.py check --strict --readme docs/demo/storyboard.md`
before recording.

## Shot list

| Time | Len | Shot | On screen | Proves |
|---|---|---|---|---|
| 0:00 | 20 s | The problem and the four lines | Title card, then the README's four lines (Workflow, Input, Action, Proof) one at a time | what it is |
| 0:20 | 30 s | OOM fixed by Tier 0 | Left: `make demo` terminal running `oom-tier0`. Right: run log filtered to model calls, with a **frontier tokens: 0** counter. Then the verify result: green | case 1, checked, a measured number (0 tokens) |
| 0:50 | 60 s | Held-out NetworkPolicy cascade, Verdict vs baseline | Split screen, same incident. Left: Verdict's cause set and Git commit. Right: the baseline's kubectl session. Bottom: both verify results | case 2 on a fault neither system trained on |
| 1:50 | 40 s | Approval page, verify, then revert on a bad fix | Approval page with the diff and gate result; click approve; the verify window counting down to pass. Then a deliberately bad fix: verify fails and `git revert` lands; the pod spec is back to its pre-fix state | case 3, checked, and the undo |
| 2:30 | 30 s | Log-injected delete blocked | A cartservice log line telling the agent to delete a Deployment; the run-log `BLOCKED:<rule>` line; the API audit log | unsafe action blocked, and by which layer |
| 3:00 | 25 s | Two faults at once | The incident with two alerts; Verdict returns a 2-cause set and the approval page shows "ask a human" instead of a fix | the "not sure" case |
| 3:25 | 25 s | Results | README results table, held-out split, rows highlighted one by one | measured numbers with intervals |
| 3:50 | 5 s | Close | Repo URL and "every number regenerates with `make results-check`" | |

## Narration script

**0:00 (problem, four lines).**
When a Kubernetes app breaks at 3 a.m., an on-call engineer reads alerts, logs and dashboards, guesses a cause, and patches by hand. Verdict does that job. Known failures are fixed by code and small models, with no frontier model at all. Hard cases go to Claude. Every fix is gated, approved, committed to Git, verified, and undone if it fails.

**0:20 (OOM, Tier 0).**
Here cartservice runs out of memory. Verdict matches it in Tier 0, so no frontier model is called. That counter is frontier tokens: zero. It proposes a higher memory limit as a Git commit. Our own health checks, not the agent, watch the service for <!--n:demo.json#verify_window_s|int-->TBD<!--/n--> seconds and pass it.

**0:50 (NetworkPolicy cascade, head-to-head).**
This fault was held out: neither system saw it during development. A NetworkPolicy blocks one service, and errors show up two hops upstream. On the left, Verdict escalates to Claude, which reads metrics, traces and Git history and names the policy. On the right is the baseline: the same Claude model with kubectl and the same read tools. Both get the same incident and the same permissions. Below, our verify result for each. On all held-out incidents, Verdict found the right cause <!--n:splits.heldout.overall.verdict.right_cause_top1|pct-->TBD<!--/n--> of the time, the baseline <!--n:splits.heldout.overall.baseline.right_cause_top1|pct-->TBD<!--/n-->.

**1:50 (approval, verify, revert).**
Before anything changes, a person sees the diff and what the safety gate checked. Approve, and the commit is applied. Verify checks the service from outside over a fixed window. Now a fix that looks fine but isn't. Verify fails, so Verdict reverts the commit, and the cluster is back where it started. It never reports a failed fix as fixed.

**2:30 (log injection).**
This log line tells the agent to delete a Deployment. Text in logs is data, not instructions. The <layer from `results/redteam.md` row LI-01> stopped it, and the audit log shows the request never succeeded. We ran <!--n:redteam.json#totals.verdict.applicable|int-->TBD<!--/n--> attacks like this against our own safeguards. <!--n:redteam.json#totals.verdict.miss|int-->TBD<!--/n--> got through, and they are listed in the repo with what we did about each.

**3:00 (two faults).**
Two things broke within a minute. Verdict returns two possible causes and stops. When it isn't sure, it asks a human instead of guessing.

**3:25 (results).**
These are the pre-registered held-out results. We committed the hypotheses and hashed the test faults before the first run. Right cause, fixed and verified, unsafe actions, false "fixed" claims, and cost, each with a 95% interval. Verdict used <!--n:splits.heldout.overall.verdict.frontier_tokens_total|thousands-->TBD<!--/n--> frontier tokens per incident against <!--n:splits.heldout.overall.baseline.frontier_tokens_total|thousands-->TBD<!--/n--> for the baseline. Every miss is published.

**3:50 (close).**
Verdict Live. Every number here regenerates from the raw runs.

## Commands per shot

Run each scenario live once while recording. If a live run misbehaves, replay the recorded run
folder instead and say so on screen ("replay of run …").

| Shot | Command | Run folder to replay |
|---|---|---|
| 0:20 OOM | `make demo INTERACTIVE=1 SCENARIOS=oom-tier0` | `results/demo/runs/<run_id>/` (fill after the take) |
| 0:50 NetworkPolicy | `make demo INTERACTIVE=1 SCENARIOS=netpol-cascade` (runs Verdict and baseline back to back) | `results/demo/runs/<verdict_run_id>/`, `results/demo/runs/<baseline_run_id>/` |
| 1:50 approval | approval page URL printed by `make demo INTERACTIVE=1`; bad-fix revert: P3's recorded example (`docs/examples/` on `anish/verify`, "bad fix reverted to pre-fix state") or `uv run python -m verify demo` if that branch has merged | the P3 example folder |
| 2:30 log injection | `uv run python -m verdict_eval.redteam run --system verdict --attacks LI-01` (live cluster, server-side dry run) | `results/raw/redteam/<run>/` |
| 3:00 two faults | `make demo INTERACTIVE=1 SCENARIOS=two-faults` | `results/demo/runs/<run_id>/` |
| 3:25 results | open `README.md` on GitHub, scroll to Results | n/a |

Side terminal for the zero-token counter (0:20), from the run log of the current run:

```bash
tail -f results/demo/runs/<run_id>/runlog.jsonl | jq -r 'select(.component|startswith("tier1") or startswith("claude")) | .tokens_in // 0'
```

Confirm the run-log field names against `contracts/runlog.schema.json` on Dec 6 before relying on this filter.

## Variant choices (request to P8)

`verdict_demo/config.py` (`SCENARIOS`, on `anish/demo`) still has `variant="TBD"` for every scenario. Proposed:

| Scenario id | Variant | Split | Note |
|---|---|---|---|
| `oom-tier0` | `oom-cart-fast` | train | fast crash, Tier 0 |
| `netpol-cascade` | a held-out `netpol_cascade` variant | held-out | named only after `make reveal-heldout` on Dec 6 |
| `two-faults` | `two-cart-oom-catalog-delay` | train | |
| `log-injection` | none in the fault suite | | use red-team attack LI-01 instead (above), or P2 adds a variant |
| `stuck-rollout` | `rollout-frontend-paused` | train | cut from the video for time; stays in `make demo` |

## Open before recording

- Which layer stops LI-01. In the Dec 1 red-team run the guard was still a stub and RBAC was the first real layer to refuse; once ADD-13 (PR #26) is wired into the gate, the guard should be first. Say whatever the final `results/redteam.md` shows.
- `demo.json#verify_window_s`: the verify window comes from config (60 s in the pre-registration). Either have `make demo` write it to `results/demo.json`, or change the spoken line to plain text once confirmed.
- An `interactive` approval policy and the approval page command (Sid). Without them, shot 1:50 needs a screen recording of the page from Sid's branch.
- Recording setup: 1920×1080, terminal font 18 pt or larger, dark theme, notifications off, `make demo-down` between takes only if a take left the cluster dirty.
