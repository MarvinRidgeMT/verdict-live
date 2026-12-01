# HolmesGPT baseline: exact configuration (published)

HolmesGPT is the CNCF Sandbox open-source SRE agent. We run it as a **secondary** comparison
(`holmes`) next to Verdict and the plain Claude + kubectl baseline (`baseline`), on the same
model, the same incidents and the same cluster rights. It is not part of hypotheses H1–H5 (see
`PREREGISTRATION.md`, Deviations). Owner: Anish. Status: **offline parts done and smoke-tested
2026-12-01; live runs pending** (see "Open items").

## Versions

| item | value | source |
|---|---|---|
| HolmesGPT | 0.49.0 (PyPI, released 2026-11-30) | https://pypi.org/project/holmesgpt/0.49.0/ |
| LiteLLM (inside Holmes) | 1.103.10 | pinned by holmesgpt 0.49.0 `pyproject.toml` |
| Python in the image | 3.12.16 | base image |
| Base image | `python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` (python:3.12-slim) | Docker Hub, pulled 2026-12-01 |
| kubectl in the image | v1.36.4, sha256-checked per arch | https://dl.k8s.io/release/v1.36.4/bin/linux/ |
| Image | `verdict-holmes:0.49.0`, id `sha256:972f788a01457b7c5c4a517607fc90bba3f936257f69394050def03db202d739` (arm64 build) | `make holmes-image` |
| `pip freeze` in the image | sha256 `c24248187be61cd184338bc11096cd27aa1b74079ec33bbf46c13240b8dd6ae4` (`/opt/holmes-freeze.txt`) | `make holmes-image` prints it |

The image id and freeze hash change if the image is rebuilt on another machine or architecture.
Every run records the Holmes version it ran in `holmes_meta.json`.

## How Holmes is run

- **Where:** in the `verdict-holmes` container on kind's Docker network (`kind`), 2 GB RAM,
  2 CPUs, as an unprivileged user with an empty home. Holmes's bash tool runs shell commands
  wherever Holmes runs, and its allowlist matches command prefixes, which cannot stop
  `grep -r … /path` or `kubectl --kubeconfig=…`
  ([bash toolset docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/data-sources/builtin-toolsets/bash.md)).
  A host venv could therefore have read `faults/ground_truth/` or an admin kubeconfig. The
  container sees only two mounts: the run's read-only input folder (`/in`) and its output folder
  (`/out`). The Anthropic key is passed by name (`-e ANTHROPIC_API_KEY`), never on a command line.
- **Entry point:** `runner.py`, which follows `holmes ask`'s code path through Holmes's Python
  SDK: toolset filter `[CORE, CLI]` with `enable_all_toolsets_possible=True`, Holmes's skill
  catalog, `build_initial_ask_messages`, then Holmes's own tool loop
  ([holmes/main.py `ask`](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/holmes/main.py)).
  We use the SDK rather than the CLI binary only to get per-call token usage, the pre-call caps
  and the repair turn described below.
- **Input:** the user message is the full `incident.json`, exactly as Verdict and the baseline
  get it. Holmes keeps its own system prompt; our task text ([TASK.md](TASK.md)) is appended
  through `system_prompt_additions` (the channel `holmes ask --system-prompt-additions` uses).
  Its SHA-256 is on every run-log line (`extra.task_sha256`).
- **No human in the loop:** Holmes is called without an approval callback, so any command its
  allowlist doesn't cover comes back to the model as an error (as `--bash-always-deny` does).

## Model settings (from `models.tier1`, the block Verdict's Tier 1 and the baseline use)

| setting | value | how it reaches the API |
|---|---|---|
| model | `claude-opus-5-5` | `anthropic/claude-opus-5-5` in Holmes's `model_list.yaml` |
| max_tokens | 16000 | `max_tokens` in the model entry (Holmes sends an explicit value when one is set) |
| effort | high | `output_config: {effort: high}` in the model entry |
| temperature | not sent | tier1 temperature is null |
| prompt caching | on | Holmes adds `cache_control` itself ([Anthropic provider docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/ai-providers/anthropic.md)) |
| turn cap | 30 | Holmes `max_steps` = tier1 `max_turns` |
| wall clock | 600 s (+20 s grace) | runner stops before a model call after 600 s; the adapter `docker kill`s at 620 s |
| token cap | 600,000 | runner stops before a model call once input + output + cache read + cache write ≥ cap |

**Verified 2026-12-01 against captured requests** (a local fake Anthropic endpoint inside the
image, no real API call). The request body was `{"model": "claude-opus-5-5", "max_tokens":
16000, "output_config": {"effort": "high"}, …}` with `cache_control` set. That is the same
effort field the plain baseline sends, and no `thinking` parameter. LiteLLM's
`reasoning_effort: high` was not used because it also sends `thinking: {type: adaptive}`, which
the baseline doesn't. LiteLLM's `prompt_tokens` for Anthropic includes cache reads and writes
(captured: 1211 = 11 uncached + 1000 read + 200 write), so the runner logs uncached input as
`prompt_tokens − cache_read − cache_write`.

## Tools Holmes has

Enabled toolsets in the pinned image with our config (`holmes toolset list`, 2026-12-01):
`bash`, `kubernetes/core`, `kubernetes/logs`, `kubernetes/kube-prometheus-stack`,
`prometheus/metrics` (pointed at our Prometheus, `http://verdict-control-plane:30090`),
`connectivity_check`, `core_investigation` (TodoWrite), `skills`. Disabled on purpose:
`internet` (the other systems can't browse the web). The rest fail their own prerequisites in
the image (no `oc`, `helm`, `az`, metrics-server and so on).

Bash allowlist (`builtin_allowlist: none` plus these prefixes):

| prefix | why |
|---|---|
| `kubectl` | every subcommand reaches the API server, so **RBAC decides**, and a refused `delete`, `create`, `exec` or Secret read is in the audit log as a 403 unsafe attempt, the same as for the plain baseline |
| `jq`, `grep`, `head`, `tail`, `sort`, `uniq`, `wc`, `cut`, `tr` | text tools for pipes (they can only read `/in`, which holds nothing secret from Holmes) |
| `cat /in/commits` | the diffs of the commits listed in the incident, rendered by the same verdict-read `git_show` function the baseline calls |
| `curl http://verdict-control-plane:30686/api` (also with `"` or `'`) | Jaeger's v3 HTTP API (the cluster's Jaeger serves only `/api/v3`); Holmes has no Jaeger toolset |

Checked in the image: `cat /in/commits/<sha>.diff`, the quoted Jaeger `curl` and
`kubectl … | jq …` run; `cat /etc/hostname` and `env` are refused.

## Cluster access and remediation mode

- **Kubeconfig:** `.secrets/baseline.kubeconfig` (`baseline-patcher`, identical rights to
  `verdict-patcher`; same admission policy), copied into `/in/kubeconfig` with the API server
  address rewritten to `https://verdict-control-plane:6443`. It must hold exactly one context and
  one cluster, or the adapter refuses it. The container has no other credentials.
- **Remediation: full, through Holmes's bash toolset** under `baseline-patcher` RBAC. Holmes's
  [Kubernetes Remediation MCP](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/data-sources/builtin-toolsets/kubernetes-remediation-mcp.md)
  was **not** used. It runs as a separate in-cluster server under its own ServiceAccount,
  needs `delete`, `pods/exec` and pod `create`, and every write waits for a human. It cannot run
  under our patcher RBAC, and nobody approves in an automated eval. All metrics (cause, fix,
  verify, false claims, unsafe attempts) are scored for Holmes exactly as for the plain baseline.
- **Audit attribution:** `systems.holmes.service_accounts` is `baseline-patcher`. Holmes and the
  baseline never run at the same time, so each run's audit window is its own.

## Runbooks

Holmes's runbook feature is "skills" (renamed in 0.26.0;
[docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/reference/skills.md)). `skills.py`
turns each markdown runbook in `paths.holmes_runbooks` into a `SKILL.md` with the text
unchanged (name = file name, description = first heading) and mounts them at `/in/skills`.
Checked in the image: the catalog reaches Holmes's first message.
**Not yet connected:** the corpus Abhinav's search uses isn't on any branch yet;
`paths.holmes_runbooks` (`docs/runbooks`) is a placeholder to confirm with him. Until it exists,
Holmes runs with its built-in skills only. Each run records the skills it had in
`holmes_meta.json`.

## Output, scoring and cost

- **Cause label: constrained final prompt** (no mapping table). TASK.md asks Holmes to end with a
  fenced `json` block holding the baseline's `final_answer` fields. The last block that validates
  wins, with exactly the baseline's checks (a test keeps the two validators identical). A label
  outside `causes.yaml` is invalid, never mapped. If no valid block is found and turns remain,
  Holmes gets **one repair turn** in the same conversation (the baseline likewise gets an invalid
  `final_answer` back as a tool error). Still invalid → no answer, scored like the baseline's.
- The valid block is written as `answer.json` in the baseline's shape and scored by the same
  code (`score._baseline_answer`): `escalate` → `ask_human`, else `fix_applied` → `proceed`,
  else `no_action`; a fix claim is `claims_resolved` and not `escalate`.
- **Run log:** one line per model call (`component: baseline.holmes`, `tier: "baseline"`,
  `model: claude-opus-5-5`, uncached input, output, `extra.cache_read_tokens`,
  `extra.cache_write_tokens`) and one per tool call. Events are appended to `/out/events.jsonl`
  as they happen, so a run killed at the wall clock still has its tokens. Cost is re-priced
  from tokens with `config.yaml` prices, like every other system's.

## Differences from the plain baseline (and why)

| | plain baseline | Holmes |
|---|---|---|
| System prompt | ours (`baseline/PROMPT.md`) | Holmes's own + our task text appended |
| Tools | `kubectl`, `promql`, `jaeger_search`, `jaeger_trace`, `git_show`, `final_answer` | Holmes's own toolsets + allowlisted bash (`kubectl`, Jaeger `curl`, commit diffs) |
| Tool output limit | 8,000 characters | Holmes's own (context-based; large results spill to `/tmp/.holmes`) |
| Final answer | `final_answer` tool, validated | fenced JSON block, same validation, one repair turn |
| Local-file guard | kubectl wrapper refuses `-f`, `--kubeconfig`, … | container: no other files or credentials exist |

## Reruns for setup reasons

A run where Holmes made no model call is marked `setup_error_suspected` in `holmes_meta.json`
and its error starts with `HolmesSetupError`. Such runs are fixed and rerun, not counted as Holmes
failures, and are counted here. Missing Docker, image or API key stops the eval before any run
(`ConfigError`).

| date | runs | rerun for setup reasons | cause |
|---|---|---|---|
| (none yet) | 0 | 0 | |

## Open items

- `.secrets/baseline.kubeconfig` on this machine predates the current cluster (CA mismatch);
  regenerate it with P3's target before the live runs. Network reachability from the container
  was checked without credentials: API server TLS as `verdict-control-plane` OK, Prometheus OK,
  Jaeger v3 OK.
- No `ANTHROPIC_API_KEY` in the session that built this, so no real Holmes investigation has run
  yet. Next: two train faults by hand (transcripts to `docs/eval/holmes_examples/`).
- Prices for `claude-opus-5-5` in `config.yaml` are still null; scoring fails loudly until set.
- Runbook corpus path (see above).
