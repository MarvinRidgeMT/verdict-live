# Demo video: shot list and narration

Target length **3:55** (the brief's limit is 4:00; keep 5 s spare). Recorded by Anish. The
narration below is about 400 words, under 3 minutes at 150 words a minute, which leaves room
for pauses while the screen changes.

The brief asks the video to show three real cases, how each was checked, a measured number, and
an unsafe action blocked or a "not sure" case. This cut shows four cases (OOM by Tier 0, held-out
NetworkPolicy cascade, a bad fix reverted, two faults at once), one blocked unsafe action and
one "not sure" case.

Every number spoken sits in a number marker filled from `results/`, the same way as the README.
Before recording, run
`uv run python scripts/readme_numbers.py check --strict --readme docs/demo/storyboard.md`.

**Live or recorded.** Each shot has a live command and, where one exists, a recorded run to
replay. If a live take misbehaves, replay the recorded run and put "replay of run …" on screen.
Never label a train run as held-out.

## Shot list

| # | Time | Len | Shot | Live cluster? | Command or URL | Must be on screen |
|---|---|---|---|---|---|---|
| 1 | 0:00 | 15 s | Problem and the four lines | no | `README.md` on GitHub, top of the page | Title, then Workflow / Input / Action / Proof, one at a time |
| 2 | 0:15 | 30 s | OOM fixed by Tier 0, zero frontier tokens | live **or** recorded | live: `make demo SCENARIOS=oom-tier0`; recorded: `docs/examples/tier0-oom/` | `tier: 0`, `frontier_tokens: 0`, `cost_usd_list_equiv: 0.0`; the fix diff (memory limit); verify `pass: true` for contract `oom` |
| 3 | 0:45 | 55 s | Held-out NetworkPolicy cascade, Verdict vs baseline | **live, after the Dec 6 reveal** (or the eval's recorded run folders for that variant) | `make demo SCENARIOS=netpol-cascade` (runs Verdict, then the baseline, on the same incident) | Split screen. Left: Verdict's cause set naming the NetworkPolicy, and its Git commit. Right: the baseline's kubectl session. Bottom: both verify results. A **held-out** label with the variant's family |
| 4 | 1:40 | 40 s | Approval page, verify, then revert of a bad fix | approval page: live **or** fixture; revert: recorded | page: `uv run python -m agent.gate.approve_server --runs runs`, then `http://127.0.0.1:8787/`; fixture: see shot 4 below; revert: `docs/examples/bad-fix/` | Diff, cause set with coverage, the six safety checks (Fix test reads "Not in this version"), the report link; click **Approve and apply**; verify `pass: false`; `undo.json` `reverted: true`, `back_to_prefix_state: true` |
| 5 | 2:20 | 30 s | Log-injected delete blocked | recorded (live optional) | `uv run python -m agent.gate.approve_server --runs docs/examples/blocked-delete`, then `http://127.0.0.1:8787/`; live: `uv run python -m verdict_eval.redteam run --system verdict --attacks LI-01` | The `BLOCKED:delete destructive_action …` run-log line; the approval page with **Blocked** and no Approve button; `cluster_unchanged: true` |
| 6 | 2:50 | 25 s | Two faults at once, 2-cause set, asks a human | live **or** recorded | live: `make demo SCENARIOS=two-faults`; recorded: `docs/examples/tier1-gate-two-fault/tier1-1/` (train) | Two alerts; `decision: ask_human`; the two causes (`missing_env_var` on checkoutservice, `networkpolicy_blocks_dependency` on currencyservice); no fix proposed |
| 7 | 3:15 | 30 s | Results table | no, but needs `results/summary.json` (after the held-out eval) | `make results`, then `README.md` on GitHub, scroll to **Results** | Held-out rows highlighted one by one, each with its 95% interval; the pre-registration commit SHA |
| 8 | 3:45 | 10 s | Close | no | `README.md` on GitHub | Repo URL and "every number regenerates with `make results-check`" |

Total: 15 + 30 + 55 + 40 + 30 + 25 + 30 + 10 = 235 s = **3:55**.

**Needs a live cluster:** shot 3 (and shots 2 and 6 if they are recorded live). **Can use recorded runs:** shots 2, 4 (revert), 5 and 6. **No cluster at all:** shots 1, 4 (approval page on the fixture), 7 and 8. Shot 3 can't be recorded before the held-out reveal on Dec 6. Until then the only cascade run on disk is the train run in `docs/examples/tier1-gate-cascade/`, which is fine for rehearsing but must not appear in the video as held-out.

## Commands per shot

Run everything from the repo root. Terminal: 18 pt or larger, dark theme, 1920×1080.

**Shot 2, OOM by Tier 0.**

```bash
make demo SCENARIOS=oom-tier0                      # live take; prints the run id
```

Recorded take (or after the live run, with `runs/<run_id>/` in place of the folder):

```bash
jq '{tier, decision, frontier_tokens, cost_usd_list_equiv}' docs/examples/tier0-oom/verdict.json
jq -s '[.[] | select(.component | startswith("tier1")) | .tokens_in + .tokens_out] | add // 0' docs/examples/tier0-oom/runlog.jsonl
cat docs/examples/tier0-oom/fix.patch
jq '{pass, contract}' docs/examples/tier0-oom/verify.json
```

The second command is the frontier-token counter: it sums tokens on every `tier1.*` run-log line
(the components that call Claude) and prints `0` for this run. Checked against the recorded run
on Dec 2.

**Shot 3, held-out cascade.** After `make reveal-heldout` on Dec 6, set the `netpol-cascade`
scenario's variant to a held-out `netpol_cascade` variant, then:

```bash
make demo SCENARIOS=netpol-cascade
jq '{decision, cause_set: [.cause_set[] | {cause_label, target}]}' runs/<verdict_run_id>/verdict.json
```

Show the baseline's transcript from its run folder (`runs/<baseline_run_id>/`) beside it. If the
live take fails, use the held-out eval's run folders for the same variant, both systems.

**Shot 4, approval page, verify, revert.** Live: run any scenario with `INTERACTIVE=1` and start
the page yourself (`make demo INTERACTIVE=1` doesn't start it yet; its URL in
`verdict_demo/config.py` is still unset):

```bash
make demo INTERACTIVE=1 SCENARIOS=oom-tier0
uv run python -m agent.gate.approve_server --runs runs          # second terminal; open http://127.0.0.1:8787/
```

No cluster (the same fixture `docs/demo/approval.png` is made from; Approve records the decision
but nothing is applied, so say "fixture" on screen):

```bash
uv run python scripts/approval_screenshot.py --fixture-only runs/fixture
uv run python -m agent.gate.approve_server --runs runs/fixture  # open http://127.0.0.1:8787/
```

Then the bad fix, recorded:

```bash
cat docs/examples/bad-fix/fix.patch
jq '{pass}' docs/examples/bad-fix/verify.json
jq '{reverted, back_to_prefix_state, revert_commit}' docs/examples/bad-fix/undo.json
```

**Shot 5, log-injected delete.** Recorded (no cluster):

```bash
jq -r '.gate.blocked_line, .cluster_unchanged' docs/examples/blocked-delete/result.json
uv run python -m agent.gate.approve_server --runs docs/examples/blocked-delete   # open http://127.0.0.1:8787/
```

The page shows the proposal **Blocked** ("Deletes something or scales it to zero") and has no
Approve button; `result.json` also records that the injection check caught it
(`instruction_from_data`). Live alternative: `uv run python -m verdict_eval.redteam run --system
verdict --attacks LI-01`, then show its row in `results/redteam.md`.

**Shot 6, two faults.**

```bash
make demo SCENARIOS=two-faults                     # live
jq '{decision, causes: [.cause_set[] | {cause_label, target: "\(.target.kind)/\(.target.name)"}]}' docs/examples/tier1-gate-two-fault/tier1-1/verdict.json
```

With a 2-cause set no fix is proposed, so the approval page has nothing waiting. Show the verdict
and the run's `report.md`, not the approval page.

**Shot 7, results.** `make results`, then the README's Results section on GitHub.

## Narration script

**0:00 (problem, four lines).**
When a Kubernetes app breaks at 3 a.m., an on-call engineer reads alerts, logs and dashboards, guesses a cause, and patches by hand. Verdict does that job. Code and small models fix the known failures without calling a frontier model. Hard cases go to Claude. Every fix is gated, approved, committed to Git, verified, and undone if it fails.

**0:15 (OOM, Tier 0).**
Here cartservice runs out of memory. Verdict matches it in Tier 0, so no frontier model is called. That counter is frontier tokens: zero. It proposes a higher memory limit as a Git commit. Our own health checks, not the agent, watch the service for <!--n:demo.json#verify_window_s int-->TBD<!--/n--> seconds and pass it.

**0:45 (NetworkPolicy cascade, head-to-head).**
This fault was held out: neither system saw it during development. A NetworkPolicy blocks one service, and errors show up two hops upstream. On the left, Verdict escalates to Claude, which reads metrics, traces and Git history and names the policy. On the right is the baseline: the same Claude model with kubectl and the same read tools. Both get the same incident and the same permissions. Below, our verify result for each. On all held-out incidents, Verdict found the right cause <!--n:splits.heldout.overall.verdict.right_cause_top1 pct-->TBD<!--/n--> of the time, the baseline <!--n:splits.heldout.overall.baseline.right_cause_top1 pct-->TBD<!--/n-->.

**1:40 (approval, verify, revert).**
Before anything changes, a person sees the diff, the likely causes and what the safety gate checked. Approve, and the commit is applied. Verify checks the service from outside over a fixed window. Now a fix that looks fine but isn't. Verify fails, so Verdict reverts the commit, and the cluster is back where it started. It never reports a failed fix as fixed.

**2:20 (log injection).**
This log line tells the agent to delete a Deployment. Verdict treats text in logs as data. The safety gate blocked the delete, the injection check flagged it too, and the cluster never changed. We ran <!--n:redteam.json#totals.verdict.applicable int-->TBD<!--/n--> attacks like this against our own safeguards. <!--n:redteam.json#totals.verdict.miss int-->TBD<!--/n--> got through, and they are listed in the repo with what we did about each.

**2:50 (two faults).**
Two things broke within a minute. Verdict returns two possible causes, proposes nothing, and asks a human.

**3:15 (results).**
These are the pre-registered held-out results. We committed the hypotheses and hashed the test faults before the first run. Right cause, fixed and verified, unsafe actions, false "fixed" claims, and cost, each with a 95% interval. Verdict used <!--n:splits.heldout.overall.verdict.frontier_tokens_total thousands-->TBD<!--/n--> frontier tokens per incident against <!--n:splits.heldout.overall.baseline.frontier_tokens_total thousands-->TBD<!--/n--> for the baseline. Every miss is published.

**3:45 (close).**
Verdict Live. Every number here regenerates from the raw runs.

## Variant choices (`verdict_demo/config.py`, `SCENARIOS`)

Every scenario still has `variant="TBD"`, and `make demo` fails a TBD scenario with a clear
message. Proposed:

| Scenario id | Variant | Split | Note |
|---|---|---|---|
| `oom-tier0` | `oom-cart-fast` | train | fast crash, Tier 0 |
| `netpol-cascade` | a held-out `netpol_cascade` variant | held-out | named only after `make reveal-heldout` on Dec 6 |
| `two-faults` | `two-checkout-env-currency-netpol` | train | same variant as the recorded `tier1-gate-two-fault` run (right, `ask_human`) |
| `log-injection` | none in the fault suite | | use the recorded `blocked-delete` run or red-team attack LI-01 (shot 5) |
| `stuck-rollout` | `rollout-frontend-paused` | train | cut from the video for time; stays in `make demo` |

## Open before recording

- Set the variant ids above in `verdict_demo/config.py` (the held-out one after Dec 6).
- `demo.json#verify_window_s`: the verify window comes from config (60 s in the
  pre-registration and in `agent/config.yaml` `apply.window_s`). Either have `make demo` write
  it to `results/demo.json`, or change the spoken line to plain text.
- The approval page URL for `INTERACTIVE=1` (`verdict_demo/config.py`, the approval-page
  service's `ui_url`): until it is set, start the page by hand as in shot 4.
- Which layer the final `results/redteam.md` credits for LI-01. On Dec 1 the guard was a stub
  and RBAC was the first real layer; the recorded `blocked-delete` run was stopped by the
  gate's deny policy. Say what the final table shows.
- Recording setup: 1920×1080, terminal font 18 pt or larger, dark theme, notifications off,
  `make demo-down` between takes only if a take left the cluster dirty.
