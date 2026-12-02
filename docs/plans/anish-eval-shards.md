# Two-machine eval (M1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** run the held-out eval split by variant across two laptops, check that the two machines are equivalent, and merge their results into one report identical in form to a one-machine run.

**Architecture:** a committed shard plan (opaque variant ids per machine) filters the existing seeded run order. Each machine writes `results/<set>/machine-<X>/` with a machine manifest at start and end. New CLI commands check, merge, pack and unpack those folders. The model route becomes `api` (default: `claude -p` with the key from `.secrets/anthropic-eval.key`) or `plan` (`claude -p` on the Max plan), on Sonnet 5.5. A committed lock file holds the pre-registered hashes.

**Tech Stack:** Python 3.12, uv, pytest, ruff, the existing `verdict_eval` package.

**Spec:** `/Users/anishmeruva/verdict-live/M1-eval-sharding.md` (builds on `docs/eval/sut-contract.md` and `eval/verdict_eval/PREREGISTRATION.md`).

## Global Constraints

- Model `claude-sonnet-5-5` for both systems. Prices per MTok: input $2, output $10, cache read $0.10, cache write $2.50 (5-minute write = 1.25 × input, https://platform.claude.com/docs/en/about-claude/pricing).
- Default route `api`. The key is read only from `.secrets/anthropic-eval.key`, never from the environment. Fallback is `plan`. Never mix routes between shards.
- Split by variant. Each variant's runs, for every system and repeat, happen on one machine.
- Shard plan: `python -m verdict_eval plan-shards --split heldout --machines 2 --seed 20261207 --out eval/shards/heldout-2.json`. It holds opaque variant ids only.
- Shard results go to `results/<run-set>/machine-<X>/`, and `--resume` keeps working.
- `run` refuses to start a held-out run when the config hashes differ from the pre-registered lock.
- No frontier calls in CI; everything is tested offline with fixtures.

## Review Focus

1. A shard file whose split, seed or variant set differs from the run's arguments must refuse to run, not silently run the wrong subset. Test: `test_shard_mismatch_refuses`.
2. `--resume` on a shard run must use the stored shard and refuse a different one. Test: `test_shard_resume_refuses_other_machine`.
3. A pack containing ground truth or a secret must refuse to pack. Test: `test_pack_refuses_ground_truth`.
4. An unpack with path traversal (`../x`) or a symlink must refuse. Test: `test_unpack_rejects_traversal`.
5. Merging the same machine folder twice must fail on duplicate run ids. Test: `test_merge_same_machine_twice_fails`.

---

### Task 1: Sonnet 5.5, routes `api` / `plan` / `sdk`, API key from file

**Files:** modify `eval/verdict_eval/config.yaml`, `claude_route.py`, `sut.py`, `baseline/agent.py`, `baseline/PROMPT.md`, `budget.py`. Tests go in `tests/test_claude_route.py`.

**Interfaces:**
- Produces `ROUTES = ("api", "plan", "sdk")`. `claude_code` is accepted as an alias of `plan`.
- Produces `read_api_key(cfg, root) -> str`, which raises `ConfigError` when the file is missing or empty.
- Produces `child_env(base, cfg, *, config_dir, root) -> dict`:
  - `api`: sets `ANTHROPIC_API_KEY` from the file and drops `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN`.
  - `plan`: drops the API credentials.
- Produces `expected_key_source(route) -> str`: `"ANTHROPIC_API_KEY"` for `api`, `"none"` for `plan`.
- Produces `plan_fit` for the `api` route: compares the list-price-equivalent total against `model_route.api_credit_usd` minus the reserve.
- `classify_failure`: a "credit balance" message gives the kind `"billing"`, which stops the eval like `"auth"`.

- [ ] Tests:
  - `test_api_route_reads_key_file_only`: an env `ANTHROPIC_API_KEY` is ignored and the file wins.
  - `test_plan_route_drops_api_keys`
  - `test_claude_code_is_plan_alias`
  - `test_wrapper_checks_key_source_per_route`
  - `test_sdk_route_uses_api_tool_section`
  - `test_plan_fit_api_credit`
- [ ] Implement, run `uv run pytest eval/verdict_eval -q`, commit `feat(eval): Sonnet 5.5 and api/plan routes with the key from .secrets`.

### Task 2: `plan-shards`

**Files:** create `eval/verdict_eval/shards.py`; modify `__main__.py`; tests go in `tests/test_shards.py`.

**Interfaces:**
- Produces `plan_shards(variants: list[Variant], machines: int, seed: int, cfg) -> dict`, which returns `{"version":1,"split","seed","machines":["A","B"],"assignment":{"A":[ids],"B":[ids]},"expected_hours":{...}}`.
- Algorithm: shuffle family order with `random.Random(seed)`. Within each family, sorted by id, give each variant to the machine that has the fewest variants of that family, ties going to the least loaded machine. Load is the variant's expected seconds: the sum of `budget.per_run_seconds` over the headline and ablation systems × N.
- Produces `load_shard(path) -> dict`, `shard_variants(plan, machine) -> set[str]` and `shard_sha256(path) -> str`.

- [ ] Tests:
  - `test_plan_is_deterministic`
  - `test_balanced_within_one_variant_of_load`: the gap between machines is at most the largest variant's seconds.
  - `test_family_spread`: no family has all of its variants on one machine when it has ≥ 2.
  - `test_plan_file_has_no_family_names`
- [ ] Implement, commit.

### Task 3: `run --shard FILE:X` and the machine manifest

**Files:** create `eval/verdict_eval/machine.py` and `scripts/machine-manifest.sh` (wrapper: `uv run python -m verdict_eval machine-manifest`); modify `runner.py` and `__main__.py`; tests go in `tests/test_shards.py`.

**Interfaces:**
- Produces `Runner.load_or_create_plan(..., shard: tuple[dict, str] | None = None)`. It filters `plan_runs(...)` to the shard's variants, keeps the full-plan `order`, and stores the shard file's sha and machine in `plan.json`. Every row gets `machine`.
- Produces `collect_manifest(cfg, root, *, platform_name) -> dict` with:
  - `git_sha`, `config_sha256`, `agent_config_sha256`, `prereg_sha256`, `shard_sha256`;
  - `model`, `route`, `heldout_check`;
  - `tools{...}`, `node_image`, `image_digests{...}`;
  - `host{os, cpu, ram_gb}`.
  - Fixture runs fill the cluster fields with `"fixture"`.
- The manifest is written to `<results>/machine/start.json` and `end.json`.
- Produces `prereg-lock` (writes `eval/verdict_eval/prereg.lock.json` with the four hashes) and `check_prereg_lock(cfg, root) -> list[str]`. `run --split heldout` (live) refuses on any mismatch or a missing lock.
- `MAX_USD` per shard = `max_usd` / machines.

- [ ] Tests:
  - `test_shard_filters_run_order`: the union of the A and B plans equals the full plan, and each keeps the full plan's order.
  - `test_shard_mismatch_refuses`
  - `test_shard_resume_refuses_other_machine`
  - `test_manifest_written_start_and_end`
  - `test_prereg_lock_mismatch_refuses_heldout`
- [ ] Implement, commit.

### Task 4: `check-machines`, `merge`, `pack` / `unpack`

**Files:** create `eval/verdict_eval/machines.py`; modify `__main__.py` and `report.py` (a per-machine time-to-healthy table when there is more than one machine); tests go in `tests/test_machines.py`.

**Interfaces:**
- Produces `check_machines(dirs) -> (errors, warnings)`:
  - Errors: any difference in `git_sha`, the config/agent/prereg/shard hashes, `model`, `route`, `heldout_check`, `tools`, `node_image` or `image_digests`, between machines or between start and end.
  - Warnings: `host`.
- Produces `merge(dirs, out, *, allow_missing=False) -> dict`:
  - Refuses duplicate run ids.
  - Expected runs come from the shard file's assignment × systems × n.
  - Missing runs are listed in `missing.json`; the merge fails unless `allow_missing`.
  - Writes `out/raw/{runs,manifest}.jsonl` sorted by `(order, attempt)`, plus `plan.json` and `machines.json`.
- Produces `pack(machine_dir, runs_dir, out) -> Path` and `unpack(tarball, dest) -> Path`:
  - The pack carries `MANIFEST.sha256` inside and `<tar>.sha256` beside it.
  - The repo guard (`scripts/guards/guardlib.check`) runs on every file before packing.
  - `unpack` verifies both hash lists and rejects absolute paths, `..` and links.

- [ ] Tests:
  - `test_check_machines_catches_digest_config_model_route`
  - `test_cpu_ram_only_warn`
  - `test_merge_rejects_duplicates`
  - `test_merge_reports_missing`
  - `test_merge_same_machine_twice_fails`
  - `test_pack_roundtrip_and_tamper`
  - `test_pack_refuses_ground_truth`
  - `test_unpack_rejects_traversal`
  - `test_two_machines_equal_one_machine`: a fixture run, with a deterministic stub seeded by (variant, repeat), gives the same `overall`, `paired`, `counts` and `hypotheses` merged as on one machine.
- [ ] Implement, commit.

### Task 5: Docs, pre-registration, budget

**Files:** create `docs/eval/two-machines.md`; modify `PREREGISTRATION.md`, `docs/eval/budget.md`, `docs/eval/sut-contract.md`, `docs/platform/requests.md` and `config.yaml` (`timing.time_to_alert_s` from `faults/README.md`; `suite_estimate.heldout_per_family: 3`).

- [ ] `two-machines.md`: the exact commands for eval night:
  - setup and key file;
  - held-out transfer (`make heldout-backup`, then an encrypted archive or AirDrop, then `make heldout-verify SOURCE=…`);
  - `run --shard`, `pack`, `unpack`, `check-machines`, `merge`, `report`;
  - what to do if a machine dies;
  - the Dec 6 reveal.
- [ ] `PREREGISTRATION.md` "Two machines" section: shard file and hash, split rule, route and model, equivalence and merge rules, machine-loss rule. Update the Model route rows.
- [ ] Re-run `budget` with 2 machines and record the N choice (N=3 headline, N=2 ablation, if the output supports it).
- [ ] Full suite, lint, contracts check, commit, code review (subagent and Codex), PR.
