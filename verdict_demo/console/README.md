# Verdict Console

`make console` builds `site/data.js` from the recorded runs in `docs/examples/` and serves the
console on http://127.0.0.1:8800 (`serve.py`, stdlib only). The public site
(https://verdict-live-six.vercel.app) is the same `site/` folder without the server, so it has
the replay player but no live view and no live chat. Design notes: `DESIGN.md`, `PRODUCT.md`.

## Live mode during `make demo-live`

Open **http://127.0.0.1:8800/live** while the cases run (keep `make console` running in a
second terminal on the same machine). It shows up to three runs side by side, one per cluster
slot, with the same map, steps, log and end card as the replay player, fed by the runs' own
`runlog.jsonl` as lines are written; each `sie.*` call shows its model, time and cost. Runs that
start late appear on their own; finished runs keep their end card for two hours, until a newer
run in the same slot replaces them. With no runs the page shows the command to start them.

- Where runs are found (`live.py`): `runs/<run_id>/runlog.jsonl` in the main checkout (slot 1)
  and in each slot worktree, `.claude/worktrees/cluster-<n>/runs/` (`make cluster-slot N=<n>`).
  `VERDICT_LIVE_ROOTS=<runs dir>:<runs dir>:...` replaces that list (slot = position).
  Baseline runs (plain Claude) are not shown.
- The page polls `GET /api/live?from=<run_id>:<line>,...` once a second and gets only new lines.
- Only whitelisted fields reach the browser: the replay's line fields plus latency, and a case
  summary from the agent's own `incident.json`, `verdict.json`, `verify.json`, `undo.json`.
  Harness files (`score.json`, `timeline.json`, ...), `extra`, secrets and env are never read
  or sent. Report lines and the harness's restore line are hidden, as in the replay.
- Knobs: `VERDICT_LIVE_WINDOW_S` (default 7200: how long a run stays listed),
  `VERDICT_LIVE_STALE_S` (default 1200: no new line for that long marks a run "stopped").

Tests: `uv run pytest verdict_demo/console/tests` (Python, plus `node --test` on
`tests/player.test.js` when node is installed).
