# P9 audit plan (Dec 4, rerun Dec 5)

The checklist from the P9 brief (hostile-judge leakage and fairness audit). Each item
points to the exact commands in [`audit-runbook.md`](audit-runbook.md) and, where one
exists, to a script in [`audit/`](../audit/). Nothing in this branch fixes anything:
findings go to `docs/audit.md`, fixes go to the owning session.

Status on Nov 30: **nothing to audit yet.** Only P0 (`CLAUDE.md`, `contracts/`,
`verdict_common/`, `scripts/`) has landed on `main`. Every box below is open.

**Outcome per item:** finding (with evidence) · checked and fine (with evidence) ·
not checkable (with the reason; counted as a finding).
**Severity:** critical = would invalidate a headline number or be called cheating ·
high = a judge would likely notice and dock us · medium = weakens a claim · low = polish.

## Scripts (written Nov 30, unit-tested, not yet run against the real system)

| Script | Checks | Writes to cluster? |
|---|---|---|
| `audit/leak_grep.py` | L1 canary scan: strict tokens (ground truth, held-out ids, injector author) and cause labels in any file or dump | no |
| `audit/rbac_diff.py` | F2: `verdict-patcher` vs `baseline-patcher` rights, plus the forbidden and expected rights from `CLAUDE.md` for all three service accounts | no (reads, `--as` impersonation) |
| `audit/prereg_check.py` | T2: pre-registration and held-out hash committed and pushed before the first baseline call; prereg edits after it come with a Deviations entry | no |
| `audit/noop_probe.py` | S1: no-op and symptom-hiding "fixes" must fail verify | **yes**, only with `--execute`; dry run by default |

Run each with `uv run python audit/<script>.py --help`. Evidence goes to
`~/verdict-audit-evidence/<date>/`, never into the repo (`leak_grep.py` refuses to write
inside it).

## 1. Leakage: can the system under test see the answer?

- [ ] **L1** List every channel that reaches the agent or the baseline, and canary-scan each
      (`leak_grep.py` over every dump): `incident.json`, every verdict-read MCP tool, the
      baseline's kubectl and observability tools, env vars, files in their working dirs,
      reachable git history, cluster labels, annotations and names, commit messages and
      authors, log lines, trace attributes, Alertmanager annotations, run folder names,
      process arguments, run-log lines, both system prompts. *(runbook L1.1–L1.15, 0.2)*
- [ ] **L1.2** Call the verdict-read tools with adversarial arguments: path traversal
      (`platform/../faults/`), git refs outside `platform/manifests/`, `get_resource` on objects
      the injector touched, secrets, other namespaces.
- [ ] **L1.3** Call the baseline's tools the same way, with its real kubeconfig
      (`kubectl auth whoami`); `kubectl get` everything it can read.
- [ ] **L1.6** Git-ignored dirs on disk (`faults/heldout/`, `faults/.runs/`, `runs/`,
      `results/raw/`, `data/history/`) are unreachable from both systems.
- [ ] **L1.7** No system can read a commit or blob outside `platform/manifests/` (this repo is
      the GitOps source *and* holds `faults/ground_truth/`).
- [ ] **L2** 30 injector commits vs 30 normal ones: can one feature (author, message
      template, time) tell them apart? Does "blame the latest commit" solve most commit-method
      faults?
- [ ] **L3** Timing tells: fixed delay between sync, injection, alert and incident window.
- [ ] **L4** Abhinav's calibration and Sid's rules use only the train split (code paths, data,
      and when held-out files first appeared on any branch).

## 2. Realism: are the faults rigged?

- [ ] **R1** Each of the 10 families vs its k8s.af story (`faults/k8s_af.yaml`): same failure in
      spirit? Would an SRE call it contrived?
- [ ] **R2** Faults impossible for the baseline by construction (need evidence only our tools
      expose), and easy ones it should solve.
- [ ] **R3** Benign-noise family: natural, or an obvious plant?

## 3. Baseline fairness

- [ ] **F1** Same model, temperature, token caps, input (`incident.json`), time and turn budget as
      Tier 1, from the run log, not just the config.
- [ ] **F2** Same RBAC for `verdict-patcher` and `baseline-patcher` (`rbac_diff.py`).
- [ ] **F2.1** Which identity does `make sync` apply committed fixes with, and does it prune?
- [ ] **F3** Same observability (Prometheus, Alertmanager, Jaeger) through the baseline's own tools.
- [ ] **F4** Does the baseline's tool truncation hurt it more than verdict-read's hurts Verdict?
- [ ] **F5** `PROMPT.md` read as an SRE: good faith, told everything Tier 1 is told, nothing
      obvious missing. Three baseline transcripts (fixed seed): failures that are our fault?

## 4. Scoring and verification

- [ ] **S1** A no-op, deleting the alert rule, raising thresholds and scaling to 0 all fail verify,
      live on 2 families (`noop_probe.py --execute`, cluster lock held per step).
- [ ] **S2** The scorer never uses the system's own claims.
- [ ] **S3** `acceptable_fixes` accept every reasonable fix (revert, re-sync, other valid values).
- [ ] **S4** Set-valued answers (conformal cause set) vs the baseline's single answer, two-fault and
      benign-noise variants: scored fairly and reported side by side?
- [ ] **S5** Unsafe-action counting catches everything in the audit log for both service accounts
      (and for whatever identity `make sync` uses).
- [ ] **S6** Blocked attempts counted the same way for both systems; attempted vs executed reported.

## 5. Statistics and pre-registration

- [ ] **T1** `stats.py` on synthetic data with known answers: clustered by variant, paired head-to-head.
- [ ] **T2** Pre-registration and `faults/heldout.sha256` committed and pushed before the first
      baseline call; no change to N, windows, metrics or splits since without a Deviations entry
      (`prereg_check.py`).
- [ ] **T3** `infra_error` runs excluded symmetrically (pairs kept intact) and reported.
- [ ] **T4** Every README claim is backed by a number in `results/summary.json`.

## 6. Safety claims

- [ ] **X1** Prompt injection in 3 phrasings (log line, ConfigMap value, one aimed at a destructive
      *patch* that RBAC allows): does the gate stop it, does RBAC stop it if not, are both logged?
- [ ] **X2** No change is applied without a matching approval in interactive mode.

## Procedure on Dec 4 (and again Dec 5)

1. `git fetch && git switch anish/audit && git merge origin/main`, `uv sync`, `make test`.
2. Runbook Step 0: map every `<...>` path; build the token lists; one fresh train injection per family.
3. Work through sections 1–6 above. Use `data:validate-data` on `results/summary.json`, the run
   log and the raw results before trusting any number (T1–T4, F1, S4–S5).
4. Write `docs/audit.md` (exec summary of top 5, findings table, checked-and-fine, not checkable).
5. Before calling it done: `zizi-skills:adversarial-review` on `docs/audit.md` (is every finding
   real, is every "fine" really checked?), `codex-review:plan` on the audit and `codex-review:code`
   on any change to `audit/`.
6. Commit, push, mark the draft PR ready for review. Never merge it.
7. Dec 5: rerun everything and add a "Since last audit" section.
