# eval/ (owner: Anish)

The evaluation that proves the agent works: the eval runner, the scorer, statistics, the baseline harness (plain Claude + kubectl, running as `baseline-patcher`) and the pre-registration. The Python package is `verdict_eval` (in `eval/verdict_eval/`) so it never clashes with the builtin `eval`. It consumes run-log lines (`contracts/runlog.schema.json`), verdicts (`contracts/verdict.schema.json`) and verify results (`contracts/verify.schema.json`), and scores them against `faults/ground_truth/`. Raw outputs go to `results/raw/` (git-ignored).
