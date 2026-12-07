# Console: judge-script labels and evidence pointer (sid/console-judge-labels)

Date: 2026-12-07. Branch `sid/console-judge-labels` off `main` (`4c3dd5f`). Files: `verdict_demo/console/site/index.html`.

## Why

Walking the demo/judge script against the live site found three things present only in prose or in the README, not on the page:

1. the cause-set size, coverage level and decision for a Tier 1 diagnosis,
2. a link from Results to the raw run log the numbers come from,
3. the `make results-check` command that proves the numbers regenerate.

## What changed

- `diagnosisMeta(c)` (next to `diagnosisSentence`) appends one technical parenthetical to Tier 1 diagnoses only:
  `(cause set holds 1 of 2 candidates · coverage guarantee 90% · decision ask_human)`.
  Every value is read from the case: `c.causes` and their `in_set` flags, `c.coverage` (the verdict's
  `coverage_level`, i.e. the guarantee, not an observed score), `c.decision`. Tier 0 rows have no set and are
  unchanged. "cause set" and "coverage" are already glossary terms, so both get tooltips automatically.
- `resultsHtml()` gains one `.caveat` paragraph after the takeaways: every number is generated from the recorded
  runs, the raw log is `results/raw/runs.jsonl` (linked to `main` on GitHub), and `make results-check` rebuilds the
  tables from it and fails if a number differs. No new numbers; only a path and a command.
- `.caveat code` styling so the inline command reads as mono.

## Verified

- `node --check` on the inline script: clean.
- Local server (`python3 verdict_demo/console/serve.py`, port 8800), real Chromium:
  - "Errors everywhere": `… network policy blocks dependency. (cause set holds 1 of 2 candidates · coverage guarantee 90% · decision ask_human)`
  - "Two problems at once": `… missing env var; network policy blocks dependency. (cause set holds 2 of 2 candidates · coverage guarantee 90% · decision ask_human)`
  - Results paragraph renders with the `<code>make results-check</code>` and the JSONL link; at 390 px it wraps
    inside the viewport (`scrollWidth == 390`), row height 223 px.
  - Console: no messages or errors.

## Still open

- The site still shows the cascade case's outcome as "No change was made" (by design: `diff: null`); the case that
  carries a real manifest diff is the live NetworkPolicy one, under "Live: blocked, asked a person".
- `/api/chat` and `/api/budget` are not deployed, so Ask stays scripted in production.
- Site copy `verdict_demo/console/chat_context.md` still says "4 were attempted and blocked" in prose; it is not
  rendered anywhere.
