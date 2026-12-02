# Plan: P6 training history (`anish/history`)

Spec: the approved P6 prompt ("Training history generator (Dec 3, runs overnight)").
Written by hand after the fact: work started before the superpowers workflow was requested, so
this plan records the tasks as built plus the ones still blocked.

Scope agreed 2026-11-30/12-01: **offline only** until P1–P4 merge (expected 2026-12-03). No
cluster access. Then: handoff, draft PR, stop.

## Architecture

- `eval/verdict_eval/history/` is the package; `python -m verdict_eval.history {plan,run,validate,summary,package}`.
- Everything that needs P1–P4 goes through one `Platform` protocol (`platform.py`).
  `ClusterPlatform` already uses the P0 helpers (`verdict_common` ids, `cluster_lock` +
  `assert_kind_context`, `append_runlog`); its P1–P4 methods raise `NotWiredError`.
- `simulated.py` is an in-memory platform with a virtual clock. It emits incidents valid against
  `contracts/incident.schema.json` and run-log lines valid against `contracts/runlog.schema.json`,
  so tests and `make history-sim` exercise the real contracts.

## Tasks

| # | Task | Files | Status |
|---|------|-------|--------|
| 1 | Plan math: K = floor(budget / (n × min)), K ≥ 2; ~15% healthy; seeded shuffle; ±30% jitter of onset and USERS | `plan.py` | done |
| 2 | Balance families: split the K budget evenly per family, ≥ 2 repeats per variant | `plan.py` (`allocate_repeats`) | done |
| 3 | Held-out guard: audit hook refuses `faults/heldout/` opens (process-wide, follows symlinks, records swallowed errors) + split check at load and before inject | `guard.py` | done |
| 4 | Sample layout: stage in `<id>.tmp`, leak-check, rename; logs/traces (capped)/metrics/timeline; labels only in `labels.jsonl` | `store.py`, `leaks.py`, `models.py` | done |
| 5 | Runner: lock per sample, reset retried once, always clear, 5 s lock gap, run-log line per sample, resume, abort after 5 failures in a row | `runner.py` | done |
| 6 | Validation: schema, leaks, label rules, join both ways, plan membership, timeline order, ±20% balance (pairwise), healthy share warning, data fingerprint | `validate.py`, `contract.py` | done |
| 7 | Summary + README: counts per family/label, per-family alert rate / time to alert / duration p50-p90 / retries, failures, time, disk, labels sha256, load snippet | `report.py`, `profile.py` | done |
| 8 | Packaging: `history-<date>.tar.zst` via the `zstd` CLI, refuses stale or failed validation | `package.py` | done |
| 9 | CLI + make targets (`history`, `history-plan`, `history-resume`, `history-validate`, `history-summary`, `history-package`, `history-artifacts`, `history-sim`) | `cli.py`, `eval/history.mk` | done |
| 10 | Tests with fixtures (194 passing repo-wide), live OOM test skipped without `RUN_LIVE=1` | `eval/verdict_eval/history/tests/` | done |
| 11 | Wire P1–P4 into `ClusterPlatform` | `platform.py` | **blocked on P1–P4** |
| 12 | Live OOM test, then `make history-plan`, tell the team, overnight `make history` | — | **blocked on 11** |
| 13 | Validate, `make history-artifacts`, commit README/plan/summary, package, report size | — | **blocked on 12** |

Details, decisions and the exact next action: `docs/handoffs/anish-history-2026-12-01.md`.
