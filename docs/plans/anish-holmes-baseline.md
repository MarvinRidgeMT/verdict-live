# HolmesGPT second baseline (ADD-11) implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add HolmesGPT as a third system (`holmes`) in the eval harness, with the same model, inputs, budget and cluster rights as the plain baseline, and report it as a secondary third column next to Verdict and the baseline.

**Architecture:** HolmesGPT 0.49.0 runs in a pinned Docker image on the `kind` network, so its shell tool can see only what we mount (no repo, no ground truth). A small runner inside the image uses Holmes's Python SDK exactly as `holmes ask` does, records per-call token usage through a LiteLLM callback, and writes `holmes_result.json`. The host adapter (`HolmesSut` in `sut.py`) builds the inputs, runs the container under the wall clock, parses the final JSON block into the baseline's `answer.json` shape, and writes run-log lines.

**Tech Stack:** Python 3.12 (uv, host side), Docker 29, HolmesGPT 0.49.0 (PyPI, 2026-11-30) with LiteLLM 1.103.10 inside the image, kubectl, pytest.

**Spec:** `/Users/anishmeruva/Downloads/11-holmesgpt-baseline.md` (ADD-11). Branch `anish/holmes-baseline`, cut from `anish/eval` at `fa6a3e2`.

## Global Constraints

- Same model block as Tier 1 and the plain baseline: `models.tier1` in `eval/verdict_eval/config.yaml` (model, max_tokens, effort, prompt caching, max_turns 30, wall_s 600, token_cap 600000). Never a second copy of these values.
- Same incident input: the full `incident.json` as the first user message.
- Kubernetes access through `.secrets/baseline.kubeconfig` only (`baseline-patcher`, same RBAC and admission policy as the baseline). No other kubeconfig, context or token is reachable from the container.
- Ground truth (`faults/ground_truth/`, `faults/heldout/`, `faults/.runs/`), `runs/`, `results/`, `eval/` never reachable from Holmes: not mounted, not in env, not in any file name or argument.
- Cluster-changing commands only through `scripts/with-cluster-lock`; context `kind-verdict` only.
- One run-log line per model call and per tool call (`component: baseline.holmes`, `tier: "baseline"`, schema `contracts/runlog.schema.json`); opaque ids from `verdict_common.ids`.
- Pinned versions recorded in `eval/verdict_eval/baselines/holmes/CONFIG.md`; every non-obvious value carries its source URL in a comment.
- Holmes is a **secondary** comparison: logged under PREREGISTRATION.md "Deviations", never a change to H1–H5.

## Decisions taken from the docs (source: holmesgpt.dev / repo tag 0.49.0)

1. **Isolation: Docker, not a host venv.** Holmes's bash toolset runs `grep`, `jq`, `kubectl` etc. on the host it runs on, so a host venv could read `faults/ground_truth/` or `~/.kube/config` (prefix allowlists cannot stop `grep -r x /path` or `kubectl --kubeconfig=...`; see `docs/data-sources/builtin-toolsets/bash.md`). The pinned image is the "own environment" the spec asks for.
2. **Remediation: Holmes's bash toolset with an allowlist of `kubectl` prefixes, run with `--bash-always-deny` semantics** (`bash.md`, "Command Approval"). The Kubernetes Remediation MCP can't run under our RBAC: it is a separate in-cluster server with its own ServiceAccount that needs `delete`, `pods/exec` and `create` on pods, and every write waits for a human (`kubernetes-remediation-mcp.md`). If the bash route fails in Task 5, fall back to **diagnosis-only** (allowlist without write verbs) and score cause metrics only.
3. **Runbooks: Holmes "skills"** (runbooks were renamed in 0.26.0; `docs/reference/skills.md`), loaded from `custom_skill_paths`, one directory with a `SKILL.md` (frontmatter `name`, `description`) per runbook.
4. **Cause label: constrained final prompt.** The task text tells Holmes to end with one fenced `json` block holding the baseline's `final_answer` fields. If it is missing or invalid, one repair turn in the same conversation asks for the block again (the baseline also gets its invalid `final_answer` back as a tool error).
5. **Entry point: the SDK path that `holmes ask` uses** (`holmes/main.py` `ask`: `create_toolcalling_llm(toolset_tag_filter=[CORE, CLI], enable_all_toolsets_possible=True)`, `build_initial_ask_messages`, `ai.call`), so we get per-call usage and the repair turn.

## Review Focus

- Holmes tries `kubectl ... --kubeconfig=<other>` or `--context`, `--token`, `-s`: the container has no other credentials, and the kubeconfig holds one context; the attempt fails and is visible in the transcript.
- Holmes output has two fenced JSON blocks, or prose after the block, or a label not in `causes.yaml`: the parser takes the last valid block; an unknown label means an invalid answer after the repair turn, never a guessed mapping.
- The container outlives the wall clock: the adapter kills it (`docker kill`) at `sut_wall_s + sut_grace_s` and scores `timeout`; no container is left running.
- Docker or image missing, API key missing, kind network missing: the run is `infra_error` (not a Holmes failure) and counted in "runs needing a rerun".
- Token cap crossed mid-run: the runner stops before the next model call, records `stop_reason: token_cap`, and still writes whatever answer exists.

---

### Task 1: Pinned image and runner

**Files:**
- Create: `eval/verdict_eval/baselines/__init__.py`, `eval/verdict_eval/baselines/holmes/__init__.py`
- Create: `eval/verdict_eval/baselines/holmes/Dockerfile` (base `python:3.12-slim` by digest; `pip install holmesgpt==0.49.0`; kubectl matching the cluster's server version, by checksum; `pip freeze > /opt/holmes-freeze.txt`)
- Create: `eval/verdict_eval/baselines/holmes/runner.py` (runs **inside** the image; stdlib + holmes only)
- Create: `eval/verdict_eval/baselines/holmes/Makefile` targets via `platform`-style include, or a `make holmes-image` target in the root `Makefile`
- Test: `eval/verdict_eval/baselines/holmes/tests/test_runner_parse.py`

**Interfaces:**
- Produces: image tag `verdict-holmes:0.49.0`; container contract: reads `/in/incident.json`, `/in/task.md`, `/in/holmes_config.yaml`, `/in/skills/`, `/in/kubeconfig`; writes `/out/holmes_result.json` = `{"stop_reason": str, "turns": int, "answer_text": str | None, "calls": [{"turn": int, "input_tokens": int, "output_tokens": int, "cache_read": int, "cache_write": int, "latency_ms": float, "finish_reason": str}], "tool_calls": [{"turn": int, "tool": str, "args": dict, "ok": bool, "summary": str}], "messages": list, "holmes_version": str}`.
- Produces: pure helpers in `runner.py`, importable on the host for tests: `usage_from_response(resp) -> dict`, `over_cap(calls: list[dict], cap: int) -> bool`.

- [ ] Step 1: Failing tests: `usage_from_response` maps an Anthropic-style LiteLLM usage (`prompt_tokens`, `completion_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`) to uncached input = prompt − read − write; `over_cap` counts input+output+read+write.
- [ ] Step 2: Run `uv run pytest eval/verdict_eval/baselines/holmes/tests/test_runner_parse.py -v`, expect FAIL (module missing).
- [ ] Step 3: Implement the helpers; the runner wraps the LLM's `completion` with a pre-call token-cap check and a LiteLLM success callback that appends to `calls`; `max_steps` = `max_turns`.
- [ ] Step 4: Tests PASS.
- [ ] Step 5: `docker build` the image; `docker run --rm verdict-holmes:0.49.0 holmes version` prints 0.49.0. Commit.

### Task 2: Host adapter `HolmesSut`

**Files:**
- Create: `eval/verdict_eval/baselines/holmes/adapter.py`, `eval/verdict_eval/baselines/holmes/TASK.md` (published task text: the baseline PROMPT.md's role, rules and reporting sections, adapted to Holmes's tools, ending with the fenced-JSON contract; placeholders `{{CAUSE_LABELS}}`, `{{METRICS_REFERENCE}}` as in the baseline)
- Modify: `eval/verdict_eval/sut.py` (`make_sut("holmes")` → `HolmesSut`), `eval/verdict_eval/config.yaml` (`systems.holmes`, `paths.holmes_skills`, `timing.sut_expected_s.holmes`, `expected_tokens.holmes`)
- Modify: `eval/verdict_eval/score.py` (`normalize_answer`: `holmes` uses the baseline shape), `runner.py` / `budget.py` (`FRONTIER` includes `holmes`), `report.py` (`PAIRS` adds `("verdict", "holmes")`, `("baseline", "holmes")`)
- Test: `eval/verdict_eval/baselines/holmes/tests/test_adapter.py`

**Interfaces:**
- Consumes: Task 1 container contract; `verdict_eval.baseline.agent.validate_final_answer`, `cause_labels`, `render_prompt`-style label/metrics rendering.
- Produces: `parse_final_block(text: str, labels: list[str]) -> tuple[dict | None, list[str]]`; `render_task(cfg, root) -> tuple[str, str]` (text, sha256); `holmes_config(cfg) -> dict`; `docker_command(ctx, workdir: Path) -> list[str]`; `runlog_lines(result: dict, ctx, model: str, task_sha: str) -> None`; `class HolmesSut` with `name = "holmes"`, `account = "baseline"`.

- [ ] Step 1: Failing tests: `parse_final_block` takes the last valid fenced json block; rejects unknown label; `holmes_config` sets model `anthropic/<tier1 model>`, `max_steps` 30, bash allowlist with only `kubectl` read and write prefixes and `builtin_allowlist: none`, Prometheus URL `http://verdict-control-plane:30090`; `docker_command` mounts nothing under the repo except the per-run input dir and output dir, passes only `ANTHROPIC_API_KEY`, and never contains a variant id, family or `ground_truth`; `runlog_lines` writes schema-valid lines with `component: baseline.holmes`; `HolmesSut.run` with a fake docker runner writes `answer.json` in the baseline shape and returns `timed_out` when the fake exceeds the wall clock.
- [ ] Step 2: Run them, expect FAIL.
- [ ] Step 3: Implement. The per-run input dir is created under the run folder (`runs/<run_id>/holmes_in/`), with the baseline kubeconfig rewritten to `https://verdict-control-plane:6443`.
- [ ] Step 4: Tests PASS; `uv run pytest eval -q` all green (existing 132 + new).
- [ ] Step 5: Commit.

### Task 3: Runbooks as skills

**Files:**
- Create: `eval/verdict_eval/baselines/holmes/skills.py`
- Test: `eval/verdict_eval/baselines/holmes/tests/test_skills.py`

**Interfaces:**
- Produces: `runbooks_to_skills(src: Path, out: Path) -> list[str]` (one `<out>/<slug>/SKILL.md` per runbook markdown file; returns skill names). Called by `HolmesSut` when `paths.holmes_runbooks` exists; otherwise no custom skills and a warning in CONFIG.md.

- [ ] Step 1: Failing test: two markdown runbooks → two skill dirs with frontmatter `name` = slug of file stem, `description` = first heading; body unchanged; a file under a `ground_truth` path is refused.
- [ ] Step 2–4: FAIL, implement, PASS. Step 5: Commit.

### Task 4: CONFIG.md and pre-registration deviation

**Files:**
- Create: `eval/verdict_eval/baselines/holmes/CONFIG.md` (versions, image digest, freeze hash, full holmes config, task text sha256, isolation, remediation mode, skills source, how tokens and cost are logged, what differs from the plain baseline and why)
- Modify: `eval/verdict_eval/PREREGISTRATION.md` §7 Deviations (dated entry: secondary system `holmes`, N and variants, reason, no held-out result seen)

- [ ] Step 1: Write both. Step 2: Commit.

### Task 5: Two train faults by hand (live)

Needs, on one checkout: P2 `faults/`, P3 `.secrets/baseline.kubeconfig`, P4 incident receiver, a real Anthropic key and a price for the Tier 1 model in `config.yaml`.

- [ ] Step 1: Smoke: `docker run` the image with only the kubeconfig and ask a read-only question; confirm the API server and Prometheus are reachable from the container, and that `kubectl get secrets -n boutique` is denied by RBAC (403).
- [ ] Step 2: Pick 2 train variants (one cause-only family, one needing a patch). Run each through the eval: `scripts/with-cluster-lock uv run python -m verdict_eval run --systems holmes --split train --variants <a>,<b> --n 1`.
- [ ] Step 3: Save transcripts under `docs/eval/holmes_examples/` (redacted of nothing secret; check first), with `score.json`.
- [ ] Step 4: If a run failed for setup reasons, fix and rerun; count reruns in CONFIG.md.

### Task 6: Held-out run and analysis (after Dec 6)

- [ ] Step 1: `budget --systems holmes --split heldout --n 3`; if over time, choose a stated subset (seeded, whole families) and log it in Deviations before running.
- [ ] Step 2: Run, then `report`; the head-to-head table gains a `holmes` column, paired intervals for verdict−holmes and baseline−holmes (clustered bootstrap, existing `stats.py`).
- [ ] Step 3: Commit results summary; push; open PR into `main`.

## Changes after the independent review (2026-12-01)

- Bash allowlist: `curl`/`cat` replaced by two helpers baked into the image (`jaeger-api`, `commit-diff`); the image's `kubectl` is the plain baseline's own guard (`refusal_reason`). The API key is removed from the runner's environment and the runner is non-dumpable.
- `wall_cap` inside the container is a `timeout`; a container that never reached the model raises `SutSetupError` → `infra_error` (rerun once); model API errors stay scored.
- Oversized tool results spill to disk as in `holmes ask`; effort is sent as `output_config` for any value; tier1 without caching is refused; `git_show` errors and diff size are handled like the baseline's tool.
- Preflight (Docker, image, guard label, key, kind network) runs before the first run.
