# Handoff: anish/demo — P8 `make demo` and reproduction (2026-11-30)

Paused by Anish on 2026-11-30: P8 is scheduled for **Dec 6**, after P1–P7 merge. This session
delivered only `make doctor`, a `docs/REPRODUCE.md` skeleton and a first architecture diagram,
plus the (unit-tested, not live-run) demo tooling it had already written. **It never touched the
cluster.**

## Status

- DONE: `make doctor`. Verified 2026-11-30 by running `make doctor` on Anish's Mac (Docker Desktop,
  arm64): correctly reports kind and helm missing (with `brew install` fixes), Docker memory
  7.7 GiB vs 7.7 GiB needed (fallback budget, ram.md not measured yet), ports held by P1's live
  `verdict` cluster counted as fine, both API keys missing (warn, lists skipped scenarios), disk,
  clean git tree. Exit 1 because kind/helm are missing. Also runs under Python 3.9 (macOS's
  built-in python3), verified with `uv run --no-project --python 3.9 python -m verdict_demo doctor`.
- DONE: `docs/REPRODUCE.md` skeleton. Every section from the brief's Part E; every unmeasured
  number is **TBD**.
- DONE: `docs/platform/architecture.svg` (+ `architecture.md` notes). Hand-written SVG, checked
  visually via a Quick Look PNG render.
- WRITTEN, UNIT-TESTED ONLY (paused): `make demo`, `demo-down`, `results`, `results-check`,
  `eval-full`, `scrub-check`, `scrub` in `verdict_demo/`. 25 unit tests pass. **Never run against
  a cluster or the eval runner**; those don't exist yet.
- NOT STARTED: plan Tasks 3–7 (orchestration/services/scrub tests, docs-vs-official-docs check,
  `docs/demo/contracts.md`, `docs/platform/requests.md` rows, code review). See
  `docs/plans/anish-demo.md`.
- BLOCKED until Dec 6: clean-room run (Part D), measured times/costs in REPRODUCE.md, scenario
  variant ids, `make results` matching published numbers.

## Decisions

- `verdict_demo/` is **stdlib-only, Python 3.9+**, run with the system `python3`. Why: `make doctor`
  must explain missing tools (including uv) on a fresh machine, before the venv exists.
- It is linted for py39 via `verdict_demo/ruff.toml`. Why: ruff's py311 autofix had rewritten
  `datetime.timezone.utc` to `datetime.UTC` (3.11+), which would have crashed `make demo` on
  macOS's python3. Caught and fixed in `b16e5dc`.
- Scenario/service/command config is plain Python data in `verdict_demo/config.py` (not YAML/TOML).
  Why: same stdlib constraint. Everything another session owns is marked `CONTRACT` there.
- Make targets live in `verdict_demo/demo.mk`, included with one line from P0's Makefile. Why:
  avoid editing P0-owned files beyond the include.
- `make demo` refuses P0's `echo "TODO (P1/P3)"` placeholder targets instead of treating exit 0
  as success.
- Docker memory below requirement +10% is a **warning**, not a failure (brief says "warn").
- The required memory is read from a line `REQUIRED_DOCKER_MEM_GIB: <n>` in
  `docs/platform/ram.md`. **P1 has to add that line** (fallback until then: 7.0 GiB).
- The diagram is a hand-written SVG. Why: no renderer installed, Homebrew can't write to
  `/opt/homebrew` on this Mac, and the diagram skill's default (kroki.io) would upload private
  architecture to a third party.
- `make demo` exit codes: 0 ok, 1 step failed, 3 skipped scenarios (missing keys), 4 a scenario
  didn't show what it should.

## Changes

Branch `anish/demo` (pushed; draft PR into main, see the PR list). Commits on top of `origin/main`:
`7e8b6b0` feat: make doctor/demo/reproduction targets · `f45ab74` test: doctor ·
`b16e5dc` fix: py3.9 + incomplete summaries · merge of origin/main (`7da3c49`) ·
`ecd8135` docs: REPRODUCE.md skeleton · `8b1dd38` docs: architecture diagram · this handoff.
Files: `verdict_demo/**`, `Makefile` (+1 include line), `pyproject.toml` (package + testpath),
`docs/REPRODUCE.md`, `docs/platform/architecture.{svg,md}`, `docs/plans/anish-demo.md`, this file.

## Verification

- `make test`: 66 passed, 2 skipped (live). `make lint`: clean. `make scrub-check`: clean (68 paths).
- `make doctor` on the real machine (see Status).
- UNVERIFIED: `make demo` beyond step 1 (it stopped correctly at doctor); background services
  start/stop; scenario runs; `make results`, `eval-full`, `demo-down`; Linux behaviour of doctor.
- Assumed, not checked against official docs yet (plan Task 5): output formats of `kind version`,
  `docker port`, `kubectl version --client -o json`; minimum tool versions are conservative floors.

## Blockers

- P1 `cluster-up`/`status`/`cluster-down` real targets, `platform/kind.yaml`, `REQUIRED_DOCKER_MEM_GIB:` line in ram.md. Unblocked by: P1 merge.
- P3 `make kubeconfigs`. Unblocked by: P3 merge.
- P4 `make incident-receiver` (+ health URL). Unblocked by: P4 merge.
- P5 runner flags `--variants`, `--results-dir`, `--approval-policy`; `runs.jsonl` + `score.json` field names; `report --raw --out`; `budget`. Unblocked by: P5 merge + agreeing the flags.
- Sid: approval-page command/URL and an `interactive` approval policy. Abhinav: confirm the env var is `SIE_API_KEY`.
- Scenario variant ids (all `TBD` in config.py). Unblocked by: storyboard agreed with Sid + P2's suite.
- Team decision: `results/raw/` is gitignored but `make results` needs it published.

## Code review (2026-11-30): open findings for Dec 6

Reviewed by an independent reviewer subagent and Codex. Verdict: fix before merge. Anish chose
to fix only the `make doctor` bugs now (`01e2f88`: busy loopback ports reported free on macOS;
a failing version command was only a warning). Fix these in the paused code before the
clean-room run, each with a unit test (most were reproduced by the reviewer with snippets):

1. `run.py` `step()`/`run()`: only StepError/KeyboardInterrupt are caught. Any other exception skips `aborted_at`, so the summary looks clean and empty. If the summary write raises, services are never stopped. Fix: catch `Exception` per step as a failure, and put the service stop in its own nested `finally`.
2. `makeutil.run_logged`: timeout/Ctrl-C terminate only `make`/`uv`, so children keep running, and `proc.wait(timeout=…)` can raise uncaught TimeoutExpired. Fix: `start_new_session=True`, `killpg` SIGTERM → SIGKILL.
3. `services.py` pidfiles hold only a PID. After a reboot a stale pidfile can point at an unrelated app (every macOS app leads its own process group): `stop()` would SIGTERM it, and `start()` says "already running". Fix: store start time + argv (+ a token) and verify them before signalling.
4. `scrub.py`: the `private-key` pattern removes only the BEGIN line; the key body survives and a rescan passes. Match the whole BEGIN…END block on the full file text (`re.S`). Also `scrub-check`/`scrub`/`eval-full` ignore `.env`: use `envfile.merged_env`.
5. `makeutil`/`run.py`: failure log tails go unredacted into the terminal, `summary.md` and `timings.json`. Redact them with `scrub` patterns + env literals, or print only the log path.
6. `config.py` OOM scenario expects `tier == 0` (int), but `contracts/verdict.schema.json` types `tier` as the string `"0"`. It can never pass. Normalise or expect `"0"`.
7. `tasks.results --check`: missing outputs are silently dropped. With none left, `git status --porcelain --` lists the whole repo, giving a false pass. git failure is ignored too. Require every file and check git's exit code.
8. `tasks.demo_down`: reports success when `kind get clusters` itself fails.
9. `makeutil.target_state` uses `make -n`, which still runs `$(MAKE)` and `+` recipe lines. If P1 writes `cluster-up` with `$(MAKE)`, the pre-check runs it (or fails on the lock before the cluster exists). Match P0's exact `echo "TODO (P1/P3)"` or agree a sentinel with P1.
10. Minor: gitignore `results/demo/` (otherwise doctor warns "dirty tree" after one run); delete `verdict_demo/tests/__init__.py` (CLAUDE.md rule); steps 6/7 timings never reach the summary; validate `SCENARIOS=` before step 1; `records.py` crashes on `score: null`; REPRODUCE.md promises `MAX_USD` and "picks up where it left off", neither implemented.

Declined (low value for a single-user demo): locking against two concurrent demos; `run_id` path-traversal hardening (IDs come from our own eval runner).

## Update 2026-12-01

- `docs/demo/contracts.md` written (plan Task 6): every CONTRACT checked against the pushed branches. P5's eval (PR #6) differs from P8's assumptions in five places: `raw/runs.jsonl` path, no `--approval-policy` runner flag, the `--seed` requirement, `report --results-dir`, and the score field names `top1_label` / `unsafe_blocked` / string `tier`. Each has its Dec 6 change listed there.
- No fault variant plants an injected "delete" instruction in a log line; that demo scenario has nothing to run yet.
- Requests filed in `docs/platform/requests.md` for P1, P5, P2+Sid, P3/P4, Sid/Abhinav and the team.
- Paused code still unchanged, per Anish ("doctor fix only").
- Later on 2026-12-01, by Anish's request: **no Anthropic API key any more**, Claude runs through `claude -p` on the Max plan. `make doctor` now checks `claude auth status --json` (docs: code.claude.com/docs/en/cli-reference; exit 0 = logged in; `authMethod` `claude.ai` or `oauth_token` = subscription) and warns if `ANTHROPIC_API_KEY` is set (in `-p` mode it always wins over the login, per code.claude.com/docs/en/authentication). Scenarios need `config.CLAUDE` instead of the key (`Scenario.needs`, `Report.available`); scrub and the offline env cover `CLAUDE_CODE_OAUTH_TOKEN`. Verified: 39 unit tests, ruff, py3.9 import, `make doctor` on Anish's Mac (reports "installed, but not logged in" from inside the desktop app session; UNVERIFIED from his own logged-in terminal).

## Next action

On Dec 6 (or when P1 merges), from this worktree:

```bash
git fetch origin && git merge origin/main && make doctor && uv run pytest verdict_demo -q
```

then continue `docs/plans/anish-demo.md` at **Task 3** (orchestration tests), then Task 6
(`docs/demo/contracts.md`). Do the clean-room run (brief Part D) only after P1–P5 are on main,
and coordinate with whoever holds the cluster: only P1 creates or recreates it.

## Skills Review

- ✅ superpowers:writing-plans: plan at `docs/plans/anish-demo.md`; executed natively.
- ⚠️ superpowers:test-driven-development: most code was written before its tests (doctor tests passed first try, so no red step). The summary INCOMPLETE banner was done properly red → green. Tasks 3–4 tests are still missing.
- ✅ engineering:documentation: REPRODUCE.md leads with the 3-command quick start; nothing guessed.
- ⚠️ diagrams:diagram: followed its design steps, but rendered by hand instead of via Kroki (privacy + no local renderer). Wrote the SVG and source notes to `docs/platform/`, not `diagrams/`, as asked.
- ✅ superpowers:requesting-code-review / codex-review:code: run 2026-11-30; doctor bugs fixed (01e2f88), the rest listed under "Code review" above.
- ⚠️ zizi-skills:source-driven-development: not done; tool output formats are from memory plus local runs. Plan Task 5.
- Environment: ruff's py311 autofix silently introduced a 3.11-only API into code meant for 3.9. That's now caught by `verdict_demo/ruff.toml`. Homebrew lacks write permission on `/opt/homebrew` (needs `sudo chown -R $(whoami) /opt/homebrew` by Anish if he wants brew installs; not done).
