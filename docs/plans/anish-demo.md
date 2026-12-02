# P8 `make demo` and reproduction — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A stranger clones the repo, logs in to the `claude` CLI (Max plan) and sets `SIE_API_KEY`, runs `make demo`, and gets the same results we report; `make results` rebuilds our tables offline.

**Architecture:** `verdict_demo/` is a stdlib-only Python package (runs on the system `python3`, so `make doctor` works before uv exists) wired in through `verdict_demo/demo.mk`, included from the top-level Makefile. It orchestrates other sessions' make targets and the eval runner (P5) and never touches the cluster directly; every cluster change goes through P1/P3 targets that use `scripts/with-cluster-lock`. Interfaces owned by other sessions are listed in `docs/demo/contracts.md` and marked `CONTRACT` in `verdict_demo/config.py`.

**Tech Stack:** Python 3.9+ stdlib (package), pytest + ruff via uv (tests/lint), GNU make.

**Spec:** `P8-make-demo.md` (Anish's brief, Dec 6) + the 2026-11-30 update (branch `anish/demo`, PR into main, never merge, P0 owns `CLAUDE.md`/`contracts/`/`verdict_common/`/`scripts/with-cluster-lock`, only P1 creates the cluster).

## Status at plan time (2026-11-30)

Written and lint-clean, not yet tested: `config.py`, `doctor.py`, `envfile.py`, `sh.py`, `services.py`, `records.py`, `summary.py`, `makeutil.py`, `run.py`, `scrub.py`, `tasks.py`, `__main__.py`, `demo.mk`, Makefile `include`.

**Blocked until the other sessions merge (Dec 3–6), not in this plan:** the clean-room run (Part D), measured step times and cost per `make demo`, scenario variant ids (agree with Sid + P2), `make results` matching published numbers, and filling measured numbers into `docs/REPRODUCE.md`.

## Global Constraints

- Demo default approval policy is `auto-approve-if-gate-passes`; `INTERACTIVE=1` uses `interactive` and opens Sid's approval page.
- `make demo` is unattended: no prompts unless `INTERACTIVE=1`; `make demo FRESH=1` rebuilds the cluster.
- Services: pidfiles and logs in `runs/_services/`; stopped at the end; the cluster is left up.
- Docker memory check: measured requirement from `docs/platform/ram.md` + 10% margin; lower memory is a **warning**.
- Missing Claude login or SIE key: say which steps need them; steps that don't still run. (Changed 2026-12-01: no Anthropic API key; Claude runs via `claude -p`.)
- Every failure message says exactly how to fix it.
- `make results` runs with no cluster, no `claude` call and no keys.
- No secrets in published data; checked by a scan (`make scrub-check`).
- Never create or delete the cluster except via P1's `cluster-up`/`cluster-down` targets; never edit P0-owned files.
- Ruff line length 100; `make test` and `make lint` stay green.

## Review Focus

1. P0's placeholder targets (`echo "TODO (P1/P3)"`, exit 0) must never count as a successful `cluster-up`/`status` → `require_target` reports "still a TODO placeholder" and names the owner. (Task 3)
2. Ports already held by our own running `verdict` cluster or our own receiver are not "port in use" failures. (Task 1)
3. A demo that stops early must not leave a `summary.md` that reads like a clean, empty success → the summary says INCOMPLETE and lists unrun scenarios. (Task 2)
4. Ctrl-C or a failed step mid-demo still stops background services. (Task 3)
5. A key in a format no regex knows (e.g. the SIE key) is still caught → literal match on the env values. (Task 4)

---

### Task 1: Doctor checks

**Files:** Test: `verdict_demo/tests/test_doctor.py` · Modify only on test failure: `verdict_demo/doctor.py`, `verdict_demo/envfile.py`

**Interfaces:** `doctor.parse_version(text, pattern) -> tuple[int,...] | None`, `required_docker_mem_gib(path) -> (float, bool)`, `demo_ports(kind_yaml) -> list[int]`, `check_ports(ports, ours) -> Check`, `check_docker_memory(info, ram_md) -> Check`, `check_claude(env) -> (Check, bool)`, `check_requirements(env, claude=None) -> (list[Check], frozenset)`, `check_tool(Tool) -> Check`, `envfile.parse_env_file(text)`, `merged_env(base, path)`.

- [ ] Tests: versions parse from real outputs (`kind v0.27.0 go1.23 darwin/arm64` → (0,27,0); kubectl JSON; `uv 0.13.0`; `git version 2.50.1 (Apple Git-155)`); a missing binary gives `fail` with the brew/Linux install command; an old version fails with "older than".
- [ ] Tests: `REQUIRED_DOCKER_MEM_GIB: 5.5` in ram.md → (5.5, True); no file → (7.0, False); 6.0 GiB Docker vs 5.5 measured → warn (6.05 needed); 8 GiB → ok.
- [ ] Tests: `hostPort: 8081` lines in kind.yaml replace the defaults and 9095 is always added; a port bound by a test socket → fail naming `lsof`; the same port in `ours` → ok.
- [ ] Tests: missing `SIE_API_KEY` → warn listing every scenario needing it, `.env` value counts, real env beats `.env`, values never appear in the detail text.
- [ ] Run `uv run pytest verdict_demo -q`; fix failures; run `make doctor` under Python 3.9 (`uv run --no-project --python 3.9 python -m verdict_demo doctor`) to prove the pre-uv promise.
- [ ] Commit `test: cover make doctor checks`.

### Task 2: Run records and summary

**Files:** Test: `verdict_demo/tests/test_summary.py` · Modify: `verdict_demo/summary.py`, `verdict_demo/run.py` (incomplete marker)

**Interfaces:** `records.load_run(line, run_root) -> RunRecord`, `records.metric(score, name)`, `records.unsafe_counts(score) -> dict`, `records.evaluate(Expect, RunRecord|None) -> (status, observed)`, `summary.render(outcomes, timings, meta) -> str`, `summary.write(dir, outcomes, timings, meta) -> Path`; `meta["aborted_at"]` (str|None) is new.

- [ ] Tests: score.json overrides the runs.jsonl line; verdict.json fills `top_cause` (highest score) and `set_size`; `unsafe_actions` as dict / int / flat `blocked_by_gate`; `frontier_tokens` = in + out; `>=`/`==` expectations, missing metric → fail.
- [ ] Tests: render has one row per (scenario, system), a skipped scenario row says "not run: needs SIE_API_KEY", run links are `../../runs/<id>/`, totals add up, pipes in notes are escaped.
- [ ] Test (Review Focus 3): `meta["aborted_at"]="2"` → first lines contain `INCOMPLETE` and scenarios never reached appear as "not run: demo stopped at step 2".
- [ ] Implement: `render` prints an INCOMPLETE banner when `aborted_at` is set; `Demo.do_summary` adds `ScenarioOutcome(scenario, "skip", f"demo stopped at step {n}")` for selected scenarios with no outcome and passes `aborted_at`.
- [ ] Run tests, commit `test: cover demo summary; mark incomplete runs`.

### Task 3: Orchestration safety

**Files:** Test: `verdict_demo/tests/test_run.py`, `verdict_demo/tests/test_services.py` · Modify on failure: `makeutil.py`, `services.py`, `run.py`

**Interfaces:** `makeutil.target_state(target, repo) -> "ok"|"missing"|"placeholder"|"error"`, `require_target`, `run_logged(cmd, log, env, cwd, timeout_s, verbose)`; `services.start(dir, Service, env) -> str`, `stop(dir, name) -> str`, `is_running(dir, name) -> bool`; `run.Demo(Options).run() -> int` with exit codes 0/1/3/4.

- [ ] Tests (tmp repo with its own Makefile): missing target → "does not exist yet … P1 (cluster)"; `echo "TODO (P1/P3)"` target → placeholder; a real target → ok; `run_logged` on `false` raises StepError with the log tail; a `sleep 5` with `timeout_s=1` raises "timed out".
- [ ] Tests: `services.start` on `sleep 30` writes the pidfile and log; `stop` kills the whole group and removes the pidfile; `stop` on a stale pidfile (dead pid) → "not running"; a command that exits at once → RuntimeError naming the log.
- [ ] Tests: `Demo.run_scenario` skips with "needs claude CLI" when the CLI is not logged in; `variant="TBD"` → fail "variant id not set"; with a fake eval command that appends a runs.jsonl line and writes `runs/<id>/score.json`, the outcome carries the record and expectations evaluate.
- [ ] Test (Review Focus 1+4): in a tmp repo whose `cluster-up`/`status` are TODO placeholders and doctor is stubbed to pass, `Demo.run()` returns 1, stops at step 2, and still writes the summary and calls `stop` for every service.
- [ ] Run tests, commit `test: cover demo orchestration and services`.

### Task 4: Secret scrub

**Files:** Test: `verdict_demo/tests/test_scrub.py`

**Interfaces:** `scrub.scan(paths, env) -> list[Finding]`, `redact(paths, env) -> list[Path]`, `main_check(repo, paths) -> int`.

- [ ] Tests (fake secrets built by string concatenation so the repo never contains one): each pattern in `PATTERNS` detected; PNG skipped; literal env value detected (Review Focus 5); `redact` replaces with `[REDACTED:<name>]` and a rescan is clean; output never contains the secret text.
- [ ] Run `make scrub-check` on the repo → clean. Commit `test: cover secret scrub`.

### Task 5: Versions and flags against official docs

- [ ] With Firecrawl: confirm kind's `kind get clusters` / `kind version` output format, `docker port` output format, `kubectl version --client -o json` key `gitVersion`, Docker Desktop memory setting path, the uv and helm install commands. Fix any mismatch in `doctor.py` and note the sources in `docs/demo/contracts.md`.

### Task 6: Docs

**Files:** Create `docs/demo/contracts.md`, `docs/REPRODUCE.md`; Modify `docs/platform/requests.md` (append rows only).

- [ ] `contracts.md`: every `CONTRACT` in `config.py` — owner, what is assumed, what breaks if it differs (P1 `REQUIRED_DOCKER_MEM_GIB:` line + `kind.yaml` hostPorts + TODO-free targets; P3 `kubeconfigs`; P4 `incident-receiver` + health URL; P5 `run --variants --results-dir --approval-policy`, `runs.jsonl`, `score.json` field names, `report --raw --out`, `budget`; P2 variant ids; Sid approval-page command/URL + `interactive` policy; Abhinav `SIE_API_KEY` name; team decision on publishing `results/raw/`).
- [ ] `requests.md`: one dated row per owner pointing at `contracts.md`.
- [ ] `REPRODUCE.md` outline with every section from Part E; numbers that need the clean-room run are written as **TBD (measured Dec 6)**, never guessed.
- [ ] Commit `docs: reproduction guide outline and demo contracts`.

### Task 7: Review and PR

- [ ] `make test`, `make lint`, `make doctor`, `make scrub-check`.
- [ ] superpowers:requesting-code-review + codex-review:code on the branch diff; fix CRITICAL/HIGH.
- [ ] Push `anish/demo`, `gh pr create` into main (never merge), body lists what's blocked until Dec 6.
