# Verdict Live: instructions for Claude Code sessions

Team: **Anish** (platform and proof, plus the agent, safety gate, approval page and the README/submission story, which were Sid's until Dec 2), **Abhinav** (evidence and models), **Sid** (runs eval machines B and C). Deadline: Dec 7. Each owner keeps a section below; append yours, don't rewrite someone else's.

## Token budget (every session)

Usage is shared and limited; keep each session cheap:
- Run targeted tests (`uv run pytest <path> -q`); run the full suite once, right before opening the PR.
- Never print long output into the conversation: pipe through `| tail -40`; read logs with `tail -n 50` or `grep`, never whole files.
- Read only the files and line ranges you need; don't re-read files you already have.
- Docs, small fixes and merges: no subagents, no multi-stage review loops. Keep subagent-driven development and Codex review for cluster, gate, eval or agent-core changes.
- When a task is done or context passes ~60%, write `docs/handoffs/<branch>-<date>.md` and stop; a fresh session continues from it.
- After opening a PR, run `gh pr merge --auto --merge <number>` so it merges itself once `fast-ci` is green.

## Platform (Anish)

Verdict Live is an on-call (SRE) agent for Kubernetes. Alerts come in, it reads the evidence, then either fixes known failures with code and small models (Tier 0, zero frontier-model tokens) or escalates hard cases to Claude (Tier 1), which returns a *set* of possible causes with a statistical coverage guarantee. Every fix is a Git commit, passes a safety gate, gets human approval, is verified by independent health checks, and is reverted automatically if verification fails. We prove it works with a pre-registered, held-out head-to-head against plain Claude + kubectl.

**System under test:** a kind cluster named `verdict` (context `kind-verdict`) running Google's Online Boutique (microservices-demo, pinned release tag recorded in `platform/VERSIONS.md`), Prometheus + Alertmanager + kube-state-metrics, OpenTelemetry Collector with spanmetrics, and Jaeger. Laptop budget is about 8 GB RAM.

**GitOps rule:** manifests live in `platform/manifests/`. A commit is a change, a merged commit is an approval, `git revert` is the undo. `make sync` applies HEAD to the cluster.

**Service accounts:**
- `verdict-reader`: get/list/watch only, no secrets.
- `verdict-patcher` and `baseline-patcher`: identical rights, get/list/watch plus patch/update on deployments, configmaps, services and networkpolicies in the app namespace. **No delete, no create, no exec, no secrets.** They are separate accounts so the audit log can tell the agent and the baseline apart.

**Fault suite rules:** 10 families with train and held-out variants. Ground truth in `faults/ground_truth/` must **never** be reachable by the agent or baseline through any tool, file path, env var, label, annotation, commit message or log line. Held-out files are not on shared branches until Dec 6; only their hashes are.

**Contracts** (drafts, `schema_version` 0.1; see `contracts/README.md`):
- `contracts/incident.schema.json`: incident snapshot (Anish → Abhinav, Sid)
- `contracts/runlog.schema.json`: one line per tool/model call (everyone → eval)
- `contracts/verdict.schema.json`: agent output (agent → eval; both Anish)
- `contracts/verify.schema.json`: health-check result (Anish)

Bump `schema_version` on any breaking change and tell the team.

**Layout (Anish's directories):** `platform/` (no `__init__.py`: it would shadow stdlib `platform`), `faults/`, `verify/`, `incident/`, `mcp_read/`, `eval/` (package `verdict_eval`), `contracts/`, `scripts/`, `docs/platform/`, `verdict_common/`, and since Dec 2 also `agent/` (incl. the safety gate and the approval page, `agent/gate/approve_server.py`) and the README. Abhinav owns `evidence/` and `guard/`. Sid runs eval machines B and C (machine A is Anish's Mac; see `eval/verdict_eval/PREREGISTRATION.md` §7) and reports machine results in `docs/platform/requests.md`. Python 3.12 via uv (`uv sync`); packages are listed in `pyproject.toml`. Platform make targets live in `platform/platform.mk`.

**Shared helpers:**
- `verdict_common.cluster`: `assert_kind_context()`, `cluster_lock()`.
- `verdict_common.runlog`: `append_runlog(path, **fields)`, `args_digest(args)`.
- `verdict_common.ids`: `new_id(prefix)` → `inc-3f9a1c0b7e2d`. IDs are opaque.

**Rules for every session:**
- Run every command that changes the cluster through `scripts/with-cluster-lock` (or the `cluster_lock()` context manager). It refuses with exit 2 unless the context is `kind-verdict`, waits up to 30 minutes for the lock, and exits 75 if it times out. Details:
  - Nesting is safe: make recipes and scripts may call `$(LOCK)` / `cluster_lock()` again inside a locked command; they re-enter instead of deadlocking.
  - The wrapped command gets `KUBECONFIG` pointing at a private copy holding only `kind-verdict`, so a context switch elsewhere can't redirect it.
  - The wrapped command (and anything it spawns) holds the lock until it exits, and SIGTERM/SIGHUP to the wrapper are forwarded to it. So never wrap long-lived background processes (`port-forward &`, watchers): they would hold the lock indefinitely.
  - Waiters see only `pid=<n> <program name>`. To say more, set `VERDICT_LOCK_LABEL` (or `cluster_lock(holder=...)`) using opaque IDs only. Never put fault names, variants or causes on a command line or in a label: other processes can see them.
- Every action has a `make` target. Scripts are idempotent.
- Never run destructive commands outside `kind-verdict`. Never touch other kube contexts.
- Tests that need the cluster are marked `@pytest.mark.live` (run with `make test-live`). Use the `kind_cluster` fixture for read-only live tests and `locked_cluster` (holds the cluster lock) for tests that change the cluster.
- Test layout: unit tests sit next to the code in `<package>/tests/test_*.py` (e.g. `faults/tests/`, `eval/verdict_eval/tests/`), so each session only touches its own directory. Top-level `tests/` holds only cross-package tests (contracts, end-to-end). No `__init__.py` in test dirs (pytest uses `--import-mode=importlib`); shared fixtures go in that package's `tests/conftest.py`, repo-wide ones in the root `conftest.py`.
- Every tool or model call that matters for evaluation writes a run-log line.
- Don't edit Abhinav's directories (`evidence/`, `guard/`); open a note in `docs/platform/requests.md` instead. Requests addressed to Sid for the agent, gate or approval page now go to Anish.
- Commit small and often on your `anish/<topic>` branch.
