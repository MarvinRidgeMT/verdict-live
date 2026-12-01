# Handoff: anish/incident (P4), 2026-11-30

Plan: `docs/plans/anish-incident.md`. Spec: `docs/specs/P4-incident-and-mcp-read.md`.

## Done (committed)
- `mcp_read/`: GET-only data layer (kube, prom, jaeger, git), 11 tools, FastMCP server with
  can-i self-check, 8k caps, evidence-id run-log lines, `.mcp.json`.
- `incident/`: grouping (`assign()` hook), builder, store, notify, FastAPI receiver, `incident.mk`.
- Tests (160 pass before the merge), offline leak scan, live OOM test (skipped).
- Merged `origin/main` (P0 setup + test layout). **Tests have not been re-run since the merge.**

## Findings worth keeping
- Jaeger on P1's cluster is v2.19+ style: `/api/services` and `/api/traces` search return 404;
  only `/api/v3/*`, `/api/traces/{id}` and `/api/dependencies` exist. JaegerClient speaks v3 with
  legacy fallback.
- cartservice emits no traces; builder resolves callers for every affected service.
- `origin/main` locks `mcp` 2.3.0, which has no `mcp.server.fastmcp`: must pin `mcp>=1.20,<2`.

## Next steps (in order)
1. `pyproject.toml`: pin `mcp>=1.20,<2`, add `httpx` to dev; `uv lock && uv sync`.
2. Replace `verdict_common.paths` imports (doesn't exist in P0) with a local module, e.g.
   `mcp_read/paths.py` (REPO_ROOT, runs_dir(), contracts path).
3. Conform to P0's schemas:
   - run-log: `run_id` and `incident_id` must be opaque ids. Missing `RUN_ID` → per-process
     `new_id("adhoc")`; missing or invalid `INCIDENT_ID` → `null`. Validate with
     `verdict_common.ids.is_valid_id`.
   - incident: severity enum (`info|warning|critical|none`, default `none`); fingerprint is 16
     hex (derive sha256[:16] if invalid); bare-pod owner is `null`; phase and event type are
     enums; container state uses camelCase k8s keys (`exitCode`, `finishedAt`; terminated
     `message` stays dropped); `manifests_head` must be a sha (fallback is the `verdict/commit`
     stamp, else the incident is invalid).
4. Move tests to `mcp_read/tests/` and `incident/tests/` (P0 layout, `--import-mode=importlib`);
   drop `tests/conftest.py` (root `conftest.py` handles live skips) but keep the `isolated_runs`,
   `git_repo` and `backends` fixtures plus a sys.path insert for `fakes.py`; use 16-hex
   fingerprints in fixtures.
5. Add `include incident/incident.mk` to the Makefile; run `make test lint`.
6. Write `docs/platform/incident-and-mcp-read.md` (subscribers, env vars, tool signatures).
7. Run requesting-code-review + codex-review, then push and `gh pr create` into main (never merge).
8. When P3 provides `.secrets/reader.kubeconfig` and P2 merges: `RUN_LIVE=1` OOM test, example
   incident.json, median build latency.
