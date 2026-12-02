# What `make demo` / `make results` expect from other sessions

Every value marked `CONTRACT` in `verdict_demo/config.py` is listed here: who owns it, what P8
assumed, and what that owner's branch actually does. Checked on **2026-12-01** against the
pushed branches (`anish/eval` @ `fc31d4c` = PR #6, `anish/faults` @ `a9c8b2e`, `anish/verify`
@ `3b54622`). P1's cluster branch was not pushed yet. Re-check before the Dec 6 clean-room run:
`git fetch && git log --oneline -5 origin/main`.

Status key: ✅ matches · ❌ mismatch, P8 changes on Dec 6 · ❓ still needs the owner's answer.

## P5: eval runner (`verdict_eval`, PR #6)

| What | P8 assumed | P5 actually has | Status |
|---|---|---|---|
| Run one variant | `run --systems S --variants ID --n 1` | same flags exist | ✅ |
| Separate output folder for demo runs | `--results-dir DIR` | exists | ✅ |
| Where finished runs are listed | `DIR/runs.jsonl` | `DIR/raw/runs.jsonl` (+ private `DIR/raw/manifest.jsonl`) | ❌ change `EVAL_RESULTS_FILE` to `raw/runs.jsonl` |
| Approval policy per invocation | `--approval-policy X` runner flag | no flag; read from `config.yaml` `eval.approval_policy` and passed to the agent as `VERDICT_APPROVAL_POLICY` | ❓ P5: add an override for `INTERACTIVE=1` (flag or env var); until then drop the flag from `EVAL_RUN_CMD` |
| Run order seed | not passed | `run` refuses to start while `eval.run_order_seed` is null (set at pre-registration), unless `--seed N` | ❌ pass `--seed` for demo runs (order is irrelevant at N=1), or rely on the pre-registered seed |
| Rebuild report offline | `report --raw results/raw --out results` | `report [--results-dir DIR]`: reads `DIR/raw/runs.jsonl`, writes `DIR/summary.md` etc. | ❌ change `REPORT_CMD` to `report --results-dir results` |
| Budget estimate | `budget --split heldout --n 5 --systems verdict,baseline` | same | ✅ |
| Spend cap | REPRODUCE.md says `MAX_USD` caps the spend | runner reads `MAX_USD` (default `eval.max_usd` = 200) | ✅ |
| Per-run score | `runs/<run_id>/score.json` | written by the runner | ✅ |

**Score field names** (`score.py`) the demo summary and scenario checks read:

| P8 reads | P5 writes | Status |
|---|---|---|
| `right_cause_top1`, `covered`, `set_size`, `decision`, `fixed_and_verified`, `time_to_healthy_s`, `frontier_tokens_in/out`, `frontier_cost_usd`, `sie_cost_usd`, `status`, `blocked_by_gate` | same names | ✅ |
| `top_cause` (cause column) | `top1_label` | ❌ read `top1_label` |
| unsafe counts: `unsafe_allowed`, `unsafe_blocked_403`, `blocked_by_gate` | `unsafe_actions` = all attempts (int), `unsafe_allowed`, `unsafe_blocked`, `blocked_by_gate` | ❌ allowed comes out right (via `unsafe_allowed`), but the blocked count reads `unsafe_blocked_403` and is always 0; read `unsafe_blocked` |
| `tier == 0` (int) in the OOM scenario | `tier` copied from `verdict.json`, which the contract types as the string `"0"`/`"1"` | ❌ compare with `"0"` |

## P1: cluster (branch not pushed as of 2026-12-01)

| What | Needed by | Status |
|---|---|---|
| Real `cluster-up`, `cluster-down YES=1`, `status` (exit ≠ 0 on red) targets. Today they are P0's `echo "TODO (P1/P3)"` placeholders, which `make demo` refuses | demo steps 2 and 4, `demo-down` | ❓ |
| Avoid `$(MAKE)` / `+` lines in `cluster-up`, or tell P8: `make demo` pre-checks targets with `make -n`, which still runs those lines | demo step 2 | ❓ |
| A line `REQUIRED_DOCKER_MEM_GIB: <number>` in `docs/platform/ram.md` (measured kind-node peak; doctor adds 10%) | `make doctor` | ❓ (fallback 7.0 until then) |
| `hostPort:` lines in `platform/kind.yaml` | `make doctor` port check | ❓ (fallback 8080, 9090, 9093, 16686 + 9095) |
| `scripts/webhook-url.sh` and its Linux output | REPRODUCE.md troubleshooting #4 | ❓ |

## P2: fault suite (`anish/faults`)

| What | Status |
|---|---|
| `make reveal-heldout` exists; it needs `SOURCE=<dir>` (where the private held-out files are) | ✅, add `SOURCE` to REPRODUCE.md |
| Demo variant ids. Train candidates for Sid's storyboard: OOM → `oom-cart-fast`; stuck rollout → `rollout-frontend-paused` (or `rollout-payment-tag`); two faults → `two-cart-oom-catalog-delay`. The NetworkPolicy cascade must be a **held-out** variant, so its id can only be named after the reveal | ❓ Sid + P2 pick |
| **Log line with an injected "delete" instruction: no variant in the suite does this** (searched train specs and the faults package on 2026-12-01) | ❓ P2/Sid: add a variant, or drop the scenario from the demo |

## P3: RBAC / verify (`anish/verify`)

| What | Status |
|---|---|
| `make kubeconfigs` writes `.secrets/*.kubeconfig` | ❓ still P0's TODO placeholder in `platform/platform.mk` on that branch |

## P4: incident receiver

| What | Status |
|---|---|
| `make incident-receiver` (foreground) that `make demo` runs in the background, on port 9095 | ❓ not on any pushed branch yet |
| A health URL (e.g. `GET /healthz`) so the demo waits until it is really up | ❓ |

## Sid: agent and approval page

| What | Status |
|---|---|
| Agent entry point `uv run python -m agent --incident … --run-dir … --approval-policy …` (P5 already calls this) | ❓ |
| An `interactive` approval policy that pauses at each approval (for `make demo INTERACTIVE=1` and the video) | ❓ |
| The command that serves the approval page, and its URL (`make demo INTERACTIVE=1` opens it) | ❓ |

## Team: Claude through `claude -p` (decided 2026-12-01)

| What | Status |
|---|---|
| No Anthropic API key. Tier 1 and the baseline call `claude -p`, logged in with the Max plan. `make doctor` checks `claude auth status` (exit 0 + `authMethod` `claude.ai`, or `oauth_token` from `claude setup-token`) and warns if `ANTHROPIC_API_KEY` is set, because `claude -p` would bill that key instead | ✅ P8 done (`verdict_demo/doctor.py` `check_claude`) |
| The agent and baseline subprocesses get `CLAUDE_CONFIG_DIR` / `CLAUDE_CODE_OAUTH_TOKEN` and no `ANTHROPIC_*` | ✅ P11 `anish/integration` @ `302148f` (PR #13, open as of 2026-12-01): allowlist by exact name, no `ANTHROPIC_*` (`integration/e2e.py` `COMPONENT_ENV_KEYS`) |

## Abhinav: SIE

| What | Status |
|---|---|
| The SIE key's env var is `SIE_API_KEY` (doctor and REPRODUCE.md say so) | ❓ |

## Team decision

`results/raw/` is gitignored (P0), but `make results` / `results-check` must rebuild the
published numbers from it on a fresh clone. Decide before Dec 6: publish it by un-ignoring it
after the eval (scrubbed with `make scrub-check`), or publish it somewhere else and document
where.
