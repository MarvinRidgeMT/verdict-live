# Handoff: ADD-10 ITBench-AA external test, 2026-12-01 (updated 2026-12-02)

Decision (Anish, 2026-12-01): offline prep only; no model runs before the Dec 4 gate. The work merged to main in PR #19 (2026-12-02); review follow-ups are on `anish/itbench-followups`. Timebox (1.5 days) reached; Task 10 is next.

## Done (plan `docs/plans/anish-itbench.md`, Tasks 1–9)
- **License:** CC-BY-4.0 dataset, Apache-2.0 upstream; revision `76df38a8`. Details, data caveats and the comparability statement are in `docs/eval/itbench.md`.
- **Code** in `eval/verdict_eval/itbench/`:
  - ground-truth loader;
  - scorer (precision at full recall, task bootstrap 95% interval, strict plus a lenient sensitivity mode);
  - snapshot index for both file formats;
  - offline kube/prom/jaeger/no-Git backends, with verdict-read served unchanged over snapshots;
  - incident adapter over P4's builder, and the verdict→entities mapping;
  - CLI: `prepare`/`serve`/`incident`/`score`.
- **Real-data check of every answer against its snapshot,** done before any run:
  - It found two scorer bugs, both fixed. 11 root causes are given by an exact `name` (a perfect answer would have scored 0 there), and one filter (`*.*`) is not a valid regex.
  - Reachable ceiling through our tools: **25/40 strict, 36/40 lenient**. Most of the gap is Chaos Mesh resources, which are visible only through `get_events(namespace="chaos-mesh")`.
- **Independent review:** ran, and all 5 Important findings were fixed. Event watch-stream duplicates had inflated counts. Metrics with mixed series in the flat snapshots are now refused. A missing run now scores 0. The readers fail closed outside `frozen_clock`. The newer verdict-read was re-merged. Minors fixed too (neutral agent-visible wording, PromQL hardening, round staleness).
- **Codex second-model review:** 5 rounds, **approved** on 2026-12-02 (`anish/itbench-followups`). Fixed along the way:
  - verdict mapping now reads contract v1.0 `cause_label` + `target`;
  - symlinked inputs refused; one cache file per scenario, fingerprinted by its inputs;
  - required columns checked, and rejected rows counted (bad JSON shape, bad attributes or tags, no identity);
  - log-source note added after grep/tail; bounded log tail;
  - PromQL series and row caps (exact matchers applied in SQL); regex allowlist with at most 2 choice points;
  - Jaeger bulk fetch plus an error index; failed builds cleaned up, builders locked; `--n-boot` validated.
- **Request to Sid** filed in `docs/platform/requests.md`: Verdict must name entities (`<label>@namespace/Kind/name`).

## Before Task 10 (after the Dec 4 gate)
- **Re-download the data**, then check the `rejected=` counts `prepare` prints (the row rules got stricter after the first full index). The 29 GB download and the 24 GB index lived inside the worktree and were deleted with it when the branch was cleaned up. Put them somewhere stable, e.g. `~/verdict-live/data/itbench`, and pass `--snapshots` / `--cache`:
  ```bash
  REV=76df38a82288f75ba9e41dc8c515033332497473; D=~/verdict-live/data/itbench
  uvx --from huggingface_hub hf download ArtificialAnalysis/ITBench-AA --repo-type dataset --revision $REV --include "sre/*/ground_truth.yaml" --include "sre/data.jsonl" --local-dir $D/$REV/ground_truth
  uvx --from huggingface_hub hf download ArtificialAnalysis/ITBench-AA --repo-type dataset --revision $REV --include "sre/*" --exclude "*/ground_truth.yaml" --exclude "sre/data.jsonl" --local-dir $D/$REV/snapshots
  uv run python -m verdict_eval.itbench --snapshots $D/$REV/snapshots --cache $D/cache prepare
  ```
- **Sid's agent:** must accept an incident plus a verdict-read server and emit entity-form causes.
- **Baseline (PR #6 line):** needs an ITBench mode with the same offline tools; its `kubectl` tool needs an offline emulation.
- **Runs:** 3 repeats with `MAX_USD` set, scored with `score --repeats 3`. Report `results/itbench.md` with strict *and* lenient scores, the ceiling, per-task results, costs and the caveats.
