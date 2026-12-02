# Baseline examples

Transcripts of the baseline (plain Claude + kubectl) run by hand on 2 train faults, to show it is competent. **Not recorded yet:** the live cluster (P1), the fault injector (P2) and verdict-read (P4) are needed first.

To record, once the cluster is up:

```bash
uv run python -m verdict_eval run --systems baseline --split train --variants <oom-variant>,<crashloop-variant> --n 1 --seed 1 --results-dir results/baseline_examples
```

Then copy each `runs/<run_id>/transcript.md` and `answer.json` here, plus the `score.json` lines.
