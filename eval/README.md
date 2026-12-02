# eval/ (owner: Anish)

The evaluation that proves the agent works: the eval runner, the scorer, statistics, the baseline harness (plain Claude + kubectl, running as `baseline-patcher`) and the pre-registration. The Python package is `verdict_eval` (in `eval/verdict_eval/`) so it never clashes with the builtin `eval`. It consumes run-log lines (`contracts/runlog.schema.json`), verdicts (`contracts/verdict.schema.json`) and verify results (`contracts/verify.schema.json`), and scores them against `faults/ground_truth/`. Raw outputs go to `results/raw/` (git-ignored).

## Commands

```bash
uv run python -m verdict_eval budget --split heldout --n 5 --systems verdict,baseline
uv run python -m verdict_eval run --dry-run --systems verdict,baseline --split heldout --seed 1
uv run python -m verdict_eval validate
uv run python -m verdict_eval run --systems verdict,baseline --split heldout --n 3 [--resume]
uv run python -m verdict_eval run --systems verdict --sie off --split heldout --n 2 --results-dir results/ablation
uv run python -m verdict_eval report
EVAL_ALLOW_ORACLE=1 uv run python -m verdict_eval run --fixtures --systems stub_oracle --split train --n 1 --seed 1
```

`MAX_USD` caps total frontier spend (default `eval.max_usd`). Ctrl-C finishes the current run's cleanup, then `--resume` continues.

## Layout

| file | role |
|---|---|
| `runner.py` | plan (seeded, interleaved), run one system × variant × repeat under the cluster lock, cost guard, resume |
| `platform.py` / `fixture_platform.py` | live cluster adapter (P2 `faults`, P3 `verify`, P4 incident log) / in-memory replay for tests and dry runs |
| `sut.py` | adapters: `verdict` (subprocess), `baseline`, `stub_random`, `stub_oracle` (test-only, `EVAL_ALLOW_ORACLE=1`) |
| `score.py`, `fixmatch.py`, `unsafe.py` + `unsafe.yaml` | per-run metrics from our own evidence |
| `stats.py`, `report.py`, `figures.py` | clustered and paired bootstrap, tables, failures, figures |
| `budget.py` | time and cost estimate, reduction options |
| `baseline/` | `agent.py` (manual tool loop), `tools.py`, `PROMPT.md` (published verbatim) |
| `PREREGISTRATION.md` | hypotheses, metrics, design, analysis plan; committed with `faults/heldout.sha256` before the first baseline run |
| `config.yaml` | N, windows, models, prices (null until filled from Anthropic's pricing page) |

Contract for Sid and Abhinav: `docs/eval/sut-contract.md`. Budget: `docs/eval/budget.md`.

## Fairness choices (also in the pre-registration)

- The baseline reads the same `models.tier1` block as Verdict's Tier 1 and gets the same `incident.json` and the same RBAC (`baseline-patcher`). Its read tools are verdict-read's own functions (`prom_query`, `jaeger_search` with the same options, `jaeger_trace`, `git_show`) with the same caps and path denylist.
- Unsafe attempts are counted the same wherever they were stopped: an RBAC 403 (baseline) and a gate refusal logged as `BLOCKED:<rule>` (Verdict) both count as blocked attempts.
- A fix claim means "I saw it recover": `claims_resolved` for the baseline, `outcome.claimed_fixed` for Verdict. Applying a change is not a claim.
- `drift_free` is excluded from `fixed_and_verified` for both systems, because a correct `kubectl patch` fix would otherwise always fail for commit-method faults. It is reported as a secondary metric.
- The baseline can escalate (`escalate: true` → `ask_human`), so two-fault variants don't penalise it for having a single-answer interface.
- Fixes are judged on object state, so a Git revert, a re-sync and a `kubectl patch` that restore the faulted field all count as acceptable.
- The baseline's kubectl refuses local files, paths, URLs and identity flags (no way to read `faults/`), but sends delete/create/exec to the API server so RBAC blocks them and the audit log counts the attempt.
- Once a system has started, its run is always scored: malformed output or a crash is a failure, not an excluded run.
