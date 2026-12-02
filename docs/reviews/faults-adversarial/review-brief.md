# Adversarial review of the P2 fault suite (before the held-out hash is committed)

You are an adversarial reviewer acting as a **hostile hackathon judge** who suspects the numbers
will be too good. Answer two questions about the fault suite: **does anything look rigged, and can
the answer leak?** Do not be polite; be precise. **Read-only: modify nothing, run nothing that
touches a cluster** (no kubectl, kind, docker, make cluster targets).

## Context (verified by the orchestrator, 2026-12-01)
Verdict Live is an on-call agent for Kubernetes. It will be evaluated, against a plain
Claude + kubectl baseline, on faults injected into Google's Online Boutique v0.10.7 running in a
kind cluster. The baseline and the agent get an `incident.json` built from Alertmanager alerts and
read-only tools (kubectl get/describe/logs, git log/show of `platform/manifests/` with a path
denylist for `faults/`, Prometheus queries). They can patch Deployments, ConfigMaps, Services and
NetworkPolicies, but cannot create, delete, exec or read secrets. A fix is a Git commit or patch;
independent verify contracts decide whether it worked. Held-out variants are pre-registered by
committing SHA-256 hashes before any baseline run.

## Read (repo root: /Users/anishmeruva/verdict-live/.claude/worktrees/p2-fault-suite-71a356)
- The spec: `/Users/anishmeruva/Downloads/P2-fault-suite.md`
- `faults/README.md` (design, rules, integration assumptions), `faults/causes.yaml`,
  `faults/k8s_af.yaml`
- The injector: `faults/engine.py`, `faults/families/*.py`, `faults/authors.py`, `faults/vocab.py`,
  `faults/manifests.py`, `faults/platform.py`, `faults/records.py`, `faults/heldout.py`,
  `faults/validate.py`
- Train variants and ground truth: `faults/suite/train/*.yaml`, `faults/ground_truth/*.yaml`
- Held-out variants: `faults/heldout/*.yaml`, `faults/heldout/ground_truth/*.yaml` (gitignored)
- Tests: `faults/tests/` (especially `test_leak.py`)
- The real cluster manifests and alert rules (P1, read-only):
  `/Users/anishmeruva/verdict-live/.claude/worktrees/p1-cluster-c05166/platform/manifests/`
  (alerts: `monitoring/rules.yaml`; metric names: `../docs/platform/metrics.md` in that worktree)
- Online Boutique v0.10.7 source (to check mechanisms):
  `/private/tmp/claude-501/-Users-anishmeruva-verdict-live--claude-worktrees-p2-fault-suite-71a356/ec0db248-cedc-4018-a1d2-d381d05fbf3f/scratchpad/ob/src/src/`

## Known open items (don't re-report these as findings; do say if they're worse than stated)
- Nothing has been live-tested yet; magnitudes (memory/CPU limits, EXTRA_LATENCY values) are
  uncalibrated.
- `DependencyErrorRate` is requested from P1 but not in `rules.yaml` yet.
- `make sync` waits for rollouts unless P1 honours `VERDICT_SYNC_WAIT=0`.

## Your output (markdown, ≤1500 words)
**Confidentiality rule:** your output will be committed to a repo that teammates read before the
held-out reveal. Never name a held-out id, and never describe a specific held-out variant's family,
target, method or params. Talk about held-out variants only in aggregate (counts, distributions,
patterns), e.g. "3 of 22 held-out variants share X with a train variant".

1. **Rigged?** For each family: is the mechanism real and the magnitude plausible? Is any variant
   impossible for the baseline by construction (needs information only our agent's tools expose),
   or trivially solvable by a shortcut (e.g. "blame the latest commit", "the only pod with
   restarts", "the only object without a verdict/commit annotation")? Is any ground truth unfair:
   a reasonable fix missing from `acceptable_fixes`, a wrong root-cause label, a correct_decision
   a good SRE would dispute? Is the difficulty mix plausible (does the baseline get easy wins)?
2. **Leaks?** Every path by which the answer could reach the agent or baseline: commit messages,
   authors and timing (can a classifier tell injected commits from normal ones over many runs?),
   decoy patterns, object YAML/annotations/labels, names of created objects, the run worktree and
   branch names (`run/<run_id>`, `.worktrees/run`, `refs/verdict-runs/*`), process command lines,
   run logs, the `faults/.runs/` records, file layout, the committed `heldout.sha256`, and the
   relationship between train and held-out (memorizable "service X always has fault Y" patterns).
3. **Pre-registration.** Anything that would let someone change held-out content after the hash
   without detection, or that makes the hash itself leak information.
4. **Question list.** Every decision for the human, deduplicated, each with 2–3 options, your
   recommendation first, marked BLOCKING (before the held-out hash) or LATER.

Rate each finding FATAL / SERIOUS / TOLERABLE with a concrete sequence. Verify claims against the
files; mark anything you could not verify as a guess.
