# P10 CI and Repo Guards Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fast CI on every push/PR, a nightly/manual e2e workflow, and repo guards (held-out, secrets, ground-truth paths, large files) that run identically in pre-commit, `make ci` and GitHub Actions.

**Architecture:** All checks live in repo scripts (`scripts/guards/`, `scripts/ci/`); the workflow, `make ci` and pre-commit only call them, so local and CI results match. Each CI step skips with a visible notice when the code it checks doesn't exist yet. Guards scan the full history reachable from HEAD in CI (the repo goes public, so history matters), staged files in pre-commit.

**Tech Stack:** GitHub Actions, uv/Python 3.12, pytest, ruff, jsonschema, gitleaks 8.30.1, kubeconform 0.8.0, kustomize 5.8.3, pre-commit 4.7.0 (via `uvx`, no lockfile change).

**Spec:** `../../P10-ci-and-repo-guards.md` (main checkout) plus Anish's update: PR into `main`, never merge; P0 owns CLAUDE.md, contracts/, verdict_common/, with-cluster-lock.

## Global Constraints
- Fast CI target: under 5 minutes. Steps skip gracefully when their directory doesn't exist.
- Never use API keys in CI for the agent or baseline. No frontier spend in CI.
- Held-out: fail on any file under `faults/heldout/` or held-out ground truth, or any file whose sha256 is in `faults/heldout.sha256`, unless it's the reveal made by `make reveal-heldout` (marker + hash check).
- Secrets: gitleaks tuned for `sk-ant-`, SIE keys, kubeconfig tokens, `.secrets/`; block `*.kubeconfig` and `.env`.
- Ground-truth path guard: agent-facing code must not reference `faults/ground_truth`, `faults/heldout`, `faults/.runs`; allowlist `faults/`, `verdict_eval/` (`eval/`), tests.
- Large files: block files over 5 MB (5 MiB = 5,242,880 bytes).
- Don't run commands that change repo settings; write them down in `docs/platform/repo-settings.md`.
- Don't edit CLAUDE.md, contracts/, verdict_common/, scripts/with-cluster-lock. Don't touch pyproject/uv.lock (other sessions edit them; conflicts).
- Pinned tool downloads are checked against sha256 values committed in `scripts/ci/tools.sh`.

## Review Focus
1. Held-out file committed, then deleted in a later commit on the same branch: history mode must still fail (test `test_history_mode_flags_heldout_deleted_later`).
2. Empty files (`.gitkeep`) and an empty-file hash in `heldout.sha256`: must not flag every empty file (test `test_empty_files_never_match_manifest`).
3. Ground-truth path built by joining strings (`Path("faults") / "ground_truth"`): must be flagged (test `test_gt_guard_catches_path_join`).
4. Reveal marker added by hand without matching hashes, or before 2026-12-06: must fail (tests `test_reveal_with_unlisted_file_fails`, `test_reveal_before_date_fails`).
5. Binary files / non-UTF-8 content in GT scan: must not crash (test `test_gt_guard_skips_binary`).

---

### Task 1: Guard library (held-out, hash copies, secret paths, GT references, large files)

**Files:** Create `scripts/guards/guardlib.py`; Test `tests/test_guards.py` (adds `scripts/guards` to `sys.path`).

**Interfaces (produces):**
- `MAX_FILE_BYTES = 5 * 1024 * 1024`, `REVEAL_NOT_BEFORE = date(2026, 12, 6)`, `MANIFEST_PATH = "faults/heldout.sha256"`, `REVEAL_MARKER = "faults/heldout/REVEALED"`
- `@dataclass(frozen=True) FileEntry(path: str, data: bytes)`; `Finding(guard: str, path: str, message: str)`
- `Manifest.parse(text: str) -> Manifest` with `.by_path: dict[str,str]`, `.hashes: frozenset[str]`; sha256sum format, `#` comments, `./`/`*` stripped, relative paths prefixed with `faults/heldout/`.
- `is_heldout_path(path) -> bool`: under `faults/`, a component equal to or starting with `heldout` (except `faults/heldout.sha256`), or under `faults/.runs/`.
- `check(files: Sequence[FileEntry], manifest: Manifest, reveal: bool, today: date) -> list[Finding]` — runs all five guards: `heldout`, `heldout-hash`, `secret-path`, `gt-path`, `large-file`.

- [ ] Write failing tests: held-out path flagged; `faults/heldout.sha256` allowed; reveal with listed hashes on/after 2026-12-06 passes; Review Focus 2–5; hash copy under another name flagged with manifest path in message; `.env`, `.env.local`, `x.kubeconfig`, `.secrets/k` flagged, `.env.example` allowed; GT string in `agent/run.py` flagged, same in `faults/x.py`, `eval/verdict_eval/x.py`, `tests/x.py`, `docs/x.md` allowed; 5 MiB + 1 byte flagged, exactly 5 MiB allowed.
- [ ] Run `uv run pytest tests/test_guards.py` → FAIL (module missing).
- [ ] Implement `guardlib.py`.
- [ ] Run → PASS. Commit `feat(guards): add held-out, secret-path, gt-path and large-file guards`.

### Task 2: Guard CLI over files, tree and history

**Files:** Create `scripts/guards/check.py`; Test `tests/test_guard_cli.py` (builds a temp git repo).

**Interfaces:** `check.py files PATH...` (pre-commit; reveal = marker on disk AND `VERDICT_REVEAL_HELDOUT=1`), `check.py tree` (tracked files in worktree; reveal = marker tracked), `check.py history [REV]` (every blob added/modified in any commit reachable from REV; reveal = marker in that commit's tree; manifest from REV). Exit 0 clean / 1 findings; one line per finding `GUARD <guard> <path>[@<commit>]: <message>`.

- [ ] Failing tests: clean repo exits 0; Review Focus 1; `files` mode reveal without env var fails.
- [ ] Implement with `git log --raw --no-abbrev --root -m` + `git cat-file --batch`.
- [ ] PASS. Commit `feat(guards): add guard CLI for staged files, tree and history`.

### Task 3: Secrets guard and pinned tools

**Files:** Create `.gitleaks.toml`, `scripts/guards/secrets.sh` (`staged` | `history`), `scripts/ci/tools.sh` (installs gitleaks/kubeconform/kustomize into `.tools/bin`, sha256-verified, linux-amd64 and darwin-arm64/amd64); add `.tools/` to `.gitignore`.

- [ ] Write `.gitleaks.toml` (`[extend] useDefault = true`; rules `verdict-anthropic-key` `sk-ant-[A-Za-z0-9_-]{20,}`, `verdict-sie-key`, `verdict-kubeconfig-token`, `verdict-kubeconfig-key-data`; path rule `.secrets/`).
- [ ] Verify against gitleaks docs/`--help`: a generated fake `sk-ant-` key in a temp repo is caught, the repo itself is clean.
- [ ] Commit `feat(guards): add gitleaks config and pinned tool installer`.

### Task 4: Contract sample validation

**Files:** Create `scripts/ci/contracts_check.py`; Test `tests/test_contracts_check.py`.

**Interfaces:** `find_samples(root) -> list[Path]` (`*.json`/`*.jsonl` under any `samples/` or `fixtures/` dir, plus `contracts/examples/`; skips `.venv`, `node_modules`, `.git`); `schema_for(path, schemas) -> Path | None` (first token of the file name split on `.`, `_`, `-`); `validate(path, schema) -> list[str]` (jsonl: per line). CLI exits 1 on any error, prints skipped files with no schema.

- [ ] Failing tests: `samples/verdict.json` invalid → error; `fixtures/runlog.jsonl` with one bad line → error naming the line; `samples/evidence.json` (no schema) → skipped, not error.
- [ ] Implement, PASS, commit `feat(ci): validate contract examples and team samples`.

### Task 5: CI runner, workflows, make targets, pre-commit

**Files:** Create `scripts/ci/run.sh` (steps `lint test contracts faults manifests guards secrets all`), `scripts/ci/ci.mk` (targets `ci`, `hooks`, `guards`, `reveal-heldout`), `scripts/guards/reveal_heldout.py`, `scripts/ci/e2e.sh`, `scripts/ci/scrub_runs.py` (+ test), `.github/workflows/ci.yml`, `.github/workflows/e2e.yml`, `.pre-commit-config.yaml`; Modify `Makefile` (one `include` line).

- [ ] `ci.yml`: push (all branches) + pull_request; `permissions: contents: read`; concurrency cancel; one job `fast-ci`, `fetch-depth: 0`, setup-uv with cache, one workflow step per `run.sh` step.
- [ ] `e2e.yml`: `workflow_dispatch` + nightly cron; reads `/proc/meminfo`; ≥ 15 GiB → full flow, else `make cluster-up && make status` with `VERDICT_PROFILE=lite`; detects stub targets and missing commands and writes an honest job summary; scrubs and uploads `runs/`; `ANTHROPIC_API_KEY: ""`.
- [ ] `make ci` passes locally; `make hooks` installs pre-commit.
- [ ] Commit `ci: add fast CI, e2e workflow, make ci/hooks and pre-commit`.

### Task 6: Docs, repo settings, templates

**Files:** `docs/platform/ci.md`, `docs/platform/repo-settings.md`, `.github/pull_request_template.md`, `.github/CODEOWNERS`, `.github/ISSUE_TEMPLATE/contract-change.md`.

- [ ] Write docs (badge snippet, what runs where, `make ci`, reveal bypass, RAM decision, `gh` commands). Commit `docs: CI guide, repo settings and templates`.

### Task 7: Prove it

- [ ] Push `anish/ci`; fast CI green; note run time.
- [ ] Push three throwaway branches off `anish/ci` (bad contract example, fake held-out file, fake `sk-ant-` key); each fast-CI run fails at the right step; record URLs; delete the branches.
- [ ] Code review (requesting-code-review + codex-review:code), fix, open PR into `main`.
