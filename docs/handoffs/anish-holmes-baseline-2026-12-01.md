# Handoff: ADD-11 HolmesGPT second baseline (2026-12-01)

Branch `anish/holmes-baseline`, cut from `anish/eval` (`fa6a3e2`). Spec: ADD-11
(`11-holmesgpt-baseline.md`). Plan: [docs/plans/anish-holmes-baseline.md](../plans/anish-holmes-baseline.md).
Exact config: [eval/verdict_eval/baselines/holmes/CONFIG.md](../../eval/verdict_eval/baselines/holmes/CONFIG.md).

## Status: paused (2026-12-01, Anish)

The eval runs on the Max plan with no Anthropic API key, and Holmes can only use an API key
(LiteLLM has no Claude Code or Max-plan provider). So Holmes is **built, not run**: PR #24 is a
draft, the Deviations entry says so, and `holmes` is never in the default systems. To resume,
get an API key and a budget, add a dated Deviations entry lifting the pause and naming the
comparison route, then follow "Not done" below.

## Done (offline, checked in the image)

- **Image and versions:** pinned image `verdict-holmes:0.49.0` (`make holmes-image`):
  - HolmesGPT 0.49.0, LiteLLM 1.103.10, kubectl v1.36.4;
  - base image pinned by digest;
  - the plain baseline's kubectl guard is baked in and label-checked.
- **Runner** (inside the image): `holmes ask`'s SDK path, per-call tokens, token and time caps,
  one repair prompt.
- **Adapter** (`make_sut("holmes")`): writes `answer.json` in the baseline's shape and
  `baseline.holmes` run-log lines.
- **Scoring and report:** `holmes` is scored by the baseline's code. The report pairs
  verdict−holmes and baseline−holmes. A container that never reached the model is
  `infra_error` (rerun once).
- **Runbooks:** converted to Holmes skills; the corpus isn't on any branch yet.
- **Paperwork:** CONFIG.md, the PREREGISTRATION.md Deviations entry and TASK.md.
- **Decisions from Anish (2026-12-01):**
  - build the offline parts before the Dec 4 gate;
  - full remediation via Holmes's bash toolset (not the Remediation MCP);
  - a Docker image instead of a host venv.
- **Tests:** 276 unit tests pass, ruff is clean.
- **Checked with a fake Anthropic endpoint in the image:**
  - request shape (`output_config.effort`, `max_tokens`, caching, no thinking or temperature);
  - the token split;
  - which commands the allowlist runs and refuses;
  - key isolation;
  - the skills catalog.
- **Reviews:** the independent Claude review's six Important findings are fixed. The Codex
  review is owed: usage limit on 2026-12-01.

## Not done (needs someone with the cluster, the key and the merged pieces)

1. **Regenerate `.secrets/baseline.kubeconfig`** with P3's target. Every copy on this machine
   predates the current cluster (CA mismatch).
2. **Put the pieces on one checkout:** P2 `faults/`, P3 `verify/` and the kubeconfig, P4
   `mcp_read`/incident, and this branch. `anish/integration` is the likely place.
3. **Set the `claude-opus-5-5` prices** in `config.yaml`. Scoring fails loudly until then.
4. **Export `ANTHROPIC_API_KEY` and run `make holmes-image`.** Then run two train faults by hand
   (`scripts/with-cluster-lock uv run python -m verdict_eval run --systems holmes --split train
   --variants <a>,<b> --n 1`). Save the transcripts to `docs/eval/holmes_examples/` after
   checking them for secrets.
5. **Confirm the runbook corpus path** with Abhinav (`paths.holmes_runbooks`).
6. **Held-out (after Dec 6):** run `budget --systems holmes --split heldout --n 3`. If it's too
   long, log a subset rule in Deviations **before** running. Then `report`.
7. **Decide the model route for the comparison.** `anish/eval` now runs Verdict and the
   baseline through `claude -p` on the Max plan. Holmes can only use an API key, so it needs
   `ANTHROPIC_API_KEY` and real spend. Compare it with the baseline on the `claude_code` route
   (headline) or on the `api` route (same client type)? Log the choice in Deviations before
   the held-out runs.
8. **Codex review:** re-run `codex-review:code` on `anish/eval..anish/holmes-baseline`.
