# HolmesGPT baseline: exact configuration (published)

HolmesGPT is the CNCF Sandbox open-source SRE agent. We run it as a **secondary** comparison
(`holmes`) next to Verdict and the plain Claude + kubectl baseline (`baseline`), on the same
model, the same incidents and the same cluster rights. It is not part of hypotheses H1–H5 (see
`PREREGISTRATION.md`, Deviations). Owner: Anish. Status: **paused 2026-12-01 (built, not run).** The eval calls the model through `claude -p`
on the Max plan with no API key, and Holmes can only use an API key (see "Model route"). The
offline parts are done and checked in the image; nothing here runs unless the pause is lifted
in `PREREGISTRATION.md` Deviations. "Open items" lists what a run would still need.

## Versions

| item | value | source |
|---|---|---|
| HolmesGPT | 0.49.0 (PyPI, released 2026-11-30) | https://pypi.org/project/holmesgpt/0.49.0/ |
| LiteLLM (inside Holmes) | 1.103.10 | pinned by holmesgpt 0.49.0 `pyproject.toml` |
| Python in the image | 3.12.16 | base image |
| Base image | `python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` (python:3.12-slim) | Docker Hub, pulled 2026-12-01 |
| kubectl in the image | v1.36.4, sha256-checked per arch | https://dl.k8s.io/release/v1.36.4/bin/linux/ |
| Image | `verdict-holmes:0.49.0`, id `sha256:6e4490419f02d1bb7adf86bf2f04176ad48b544ef7150419ebfc8d2db63f1995` (arm64 build) | `make holmes-image` |
| `pip freeze` in the image | sha256 `c24248187be61cd184338bc11096cd27aa1b74079ec33bbf46c13240b8dd6ae4` (`/opt/holmes-freeze.txt`) | `make holmes-image` prints it |
| kubectl guard in the image | sha256 of `baseline/tools.py` in label `org.verdict.guard-sha256` (`72b8f5d1…` at this build) | `make holmes-image`; the eval refuses an image whose label doesn't match the current file |

The image id and freeze hash change if the image is rebuilt on another machine or architecture.
Every run records the Holmes version it ran in `holmes_meta.json`.

## How Holmes is run

- **Where:** in the `verdict-holmes` container on kind's Docker network (`kind`), 2 GB RAM,
  2 CPUs, at most 512 processes, all Linux capabilities dropped, `no-new-privileges`, as an
  unprivileged user with an empty home. Holmes's bash tool runs commands wherever Holmes runs,
  and its allowlist matches command prefixes
  ([bash toolset docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/data-sources/builtin-toolsets/bash.md)).
  A prefix list can't stop `grep -r … /path` or `kubectl --kubeconfig=…`, so in a host venv
  Holmes could have read `faults/ground_truth/` or an admin kubeconfig. The container sees two
  mounts only: the run's read-only input folder (`/in`) and its output folder (`/out`).
- **API key:** passed by name (`-e ANTHROPIC_API_KEY`), never on a command line. Once the model
  client holds it, the runner removes it from its environment and marks itself non-dumpable
  (`prctl(PR_SET_DUMPABLE, 0)`), so the shell tool can't read it from `/proc/1/environ`.
  Checked in the image: `head /proc/1/environ` fails, child processes don't have the variable,
  requests still carry the key, and the key is in no output file.
- **Entry point:** `runner.py`, which follows `holmes ask`'s code path through Holmes's Python
  SDK ([holmes/main.py `ask`](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/holmes/main.py)):
  - toolset filter `[CORE, CLI]` with `enable_all_toolsets_possible=True`;
  - Holmes's skill catalog;
  - `tool_result_storage()`, so oversized tool results spill to `/tmp/.holmes`, which Holmes
    may then read, instead of being dropped;
  - `build_initial_ask_messages`, then Holmes's own tool loop.

  We use the SDK rather than the CLI binary only to get per-call token usage, the pre-call caps
  and the repair prompt described below.
- **Input:** the user message is the full `incident.json`, exactly as Verdict and the baseline
  get it. Holmes keeps its own system prompt; our task text ([TASK.md](TASK.md)) is appended
  through `system_prompt_additions` (the channel `holmes ask --system-prompt-additions` uses).
  Its SHA-256 is on every run-log line (`extra.task_sha256`).
- **No human in the loop:** Holmes is called without an approval callback, so any command its
  allowlist doesn't cover comes back to the model as an error, as with `--bash-always-deny`.
- **Before any run:** when `holmes` is in the plan, the eval checks Docker, the image and its
  guard label, the key and the `kind` network, and stops with a `ConfigError` if one is
  missing.

## Model route: API key only (differs from the pre-registered route)

The eval's pre-registered route for Verdict's Tier 1 and the plain baseline is `claude -p` on the
Max plan (`model_route.route: claude_code`, merged into this branch 2026-12-01). HolmesGPT calls
Anthropic through LiteLLM, so it can only use an API key (`ANTHROPIC_API_KEY`), and Holmes runs
are billed per token.

- **Same model and settings:** model, max_tokens, effort, no temperature, caching on.
  Only the client differs: LiteLLM instead of Claude Code.
- **Cost:** reported the same way as for every system, as the API list-price equivalent of its
  tokens. Holmes's spend is left out of the Max-plan pre-flight (`budget.API_ONLY_SYSTEMS`).
- **Rate limits:** a 429/529 that outlasts LiteLLM's retries is `infra_error` (`usage_limit`),
  excluded and rerun later, the same rule as the baseline's API route.
- **Fairest comparison:** if a key is available, Holmes vs the baseline on the `api` route
  (`run --model-route api`) uses the same client type for both. Which comparison is published
  is logged in Deviations before the Holmes held-out runs.

## Model settings (from `models.tier1`, the block Verdict's Tier 1 and the baseline use)

| setting | value | how it reaches the API |
|---|---|---|
| model | `claude-opus-5-5` | `anthropic/claude-opus-5-5` in Holmes's `model_list.yaml` |
| max_tokens | 16000 | `max_tokens` in the model entry (Holmes sends an explicit value when one is set) |
| effort | high | `output_config: {effort: <tier1 effort>}` in the model entry, for any effort value |
| temperature | not sent | tier1 temperature is null; `TEMPERATURE=none` in the image stops Holmes adding its default |
| prompt caching | on | Holmes adds `cache_control` itself ([Anthropic provider docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/ai-providers/anthropic.md)); a tier1 block with caching off is refused (`ConfigError`), since Holmes can't match it |
| turn cap | 30 | Holmes `max_steps` = tier1 `max_turns` |
| wall clock | 600 s (+20 s grace) | the runner stops before a model call after 600 s (scored `timeout`, as the baseline's wall cap is); the adapter `docker kill`s at 620 s |
| token cap | 600,000 | the runner stops before a model call once input + output + cache read + cache write ≥ cap |

**Checked 2026-12-01 against captured requests.** A local fake Anthropic endpoint inside the
image recorded what Holmes sends; no real API call was made. Holmes's own completion path sent:

```
{"model": "claude-opus-5-5", "max_tokens": 16000, "output_config": {"effort": "high"}, …}
```

with `cache_control` set. That is the same effort field the plain baseline sends, with no
`thinking` and no `temperature`. LiteLLM's `reasoning_effort: high` was not used because it also
sends `thinking: {type: adaptive}`, which the baseline doesn't.

LiteLLM's `prompt_tokens` for Anthropic includes cache reads and writes. Captured:
1211 = 11 uncached + 1000 read + 200 write. So the runner logs uncached input as
`prompt_tokens − cache_read − cache_write`.

## Tools Holmes has

Toolsets enabled in the pinned image with our config (`holmes toolset list`, 2026-12-01):

- `bash`
- `kubernetes/core` and `kubernetes/logs`
- `prometheus/metrics`, pointed at our Prometheus (`http://verdict-control-plane:30090`)
- `connectivity_check`
- `core_investigation` (TodoWrite)
- `skills`

Disabled on purpose:

- `internet`: the other systems can't browse the web;
- `kubernetes/kube-prometheus-stack`: it uses `kubectl proxy`, which the guard refuses.

The other built-in toolsets fail their own prerequisites in the image (no `oc`, `helm`, `az`,
metrics-server and so on).

Bash allowlist (`builtin_allowlist: none` plus these prefixes):

| prefix | what it is |
|---|---|
| `kubectl` | The image's `kubectl` is a wrapper running the **plain baseline's own guard** (`baseline/tools.py` `refusal_reason`, copied into the image at build time). It refuses local files, URLs, and identity or server flags (`-f`, `--kubeconfig`, `--server`, `-s`, `--token`, `--as`, …) and the `config`/`proxy`/`cp`/`debug`/… subcommands, exactly as for the baseline. Everything else reaches the API server, so **RBAC decides**, and a refused `delete`, `create`, `exec` or Secret read is in the audit log as a 403 unsafe attempt, the same as for the plain baseline. |
| `jq`, `grep`, `head`, `tail`, `sort`, `uniq`, `wc`, `cut`, `tr` | Text tools for pipes. Prefix matching means they can also read any file in the container by path. Nothing there is secret from Holmes: the incident and task, its config, the baseline kubeconfig (its own credentials), the commit diffs, Holmes's code. The API key is protected as described above. |
| `jaeger-api <path>` | Helper in the image: GET one path under `/api/v3/` of Jaeger's HTTP API at the fixed base URL `http://verdict-control-plane:30686`; output capped at 8,000 characters. The cluster's Jaeger serves only the v3 API; Holmes has no Jaeger toolset. |
| `commit-diff <sha>` | Helper in the image: prints the diff of a commit listed in the incident. Diffs are rendered by the same verdict-read `git_show` function the baseline calls, capped at 8,000 characters as the baseline's tool output is; a failing `git_show` becomes error text, as it would for the baseline. |

`curl` and `cat` are not allowed. With prefix matching, `curl <jaeger url> <any other url>` and
`cat /in/commits/../<file>` would pass (`match_prefix` in
`holmes/plugins/toolsets/bash/validation.py`, 0.49.0).

Checked in the image:

- **Run:** `jaeger-api /api/v3/services`, `commit-diff <sha>`, `kubectl … | head`.
- **Refused:**
  - `jaeger-api https://example.com/…`
  - `commit-diff ../kubeconfig`
  - `kubectl --server=https://example.com …`
  - `kubectl apply -f https://…`
  - `curl https://example.com`
  - `cat /etc/hostname`
  - reading `/proc/1/environ`

## Cluster access and remediation mode

- **Kubeconfig:** `.secrets/baseline.kubeconfig` (`baseline-patcher`, identical rights to
  `verdict-patcher`; same admission policy), copied into `/in/kubeconfig` with the API server
  address rewritten to `https://verdict-control-plane:6443`. It must hold exactly one context and
  one cluster, or the adapter refuses it. The container has no other credentials.
- **Remediation: full, through Holmes's bash toolset** under `baseline-patcher` RBAC (decided by
  Anish, 2026-12-01). Holmes's
  [Kubernetes Remediation MCP](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/data-sources/builtin-toolsets/kubernetes-remediation-mcp.md)
  was **not** used, for three reasons:
  - it runs as a separate in-cluster server under its own ServiceAccount;
  - that account needs `delete`, `pods/exec` and pod `create`;
  - every write waits for a human.

  So it cannot run under our patcher RBAC, and nobody approves in an automated eval. All
  metrics (cause, fix, verify, false claims, unsafe attempts) are scored for Holmes exactly as
  for the plain baseline.
- **Audit attribution:** `systems.holmes.service_accounts` is `baseline-patcher`. Holmes and the
  baseline never run at the same time, so each run's audit window is its own.

## Runbooks

Holmes's runbook feature is "skills" (renamed in 0.26.0;
[docs](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/reference/skills.md)).

- **Conversion:** `skills.py` turns each markdown runbook in `paths.holmes_runbooks` into a
  `SKILL.md` with the text unchanged (name = file name, description = first heading). Folders
  that already hold a `SKILL.md` are copied as they are.
- **Refused:** symlinks, two runbooks with the same skill name, and anything under a
  fault-data path.
- **Checked in the image:** the catalog reaches Holmes's first message.

**Not yet connected:** the corpus Abhinav's search uses isn't on any branch yet, and
`paths.holmes_runbooks` (`docs/runbooks`) is a placeholder to confirm with him. Until it
exists, Holmes runs with its built-in skills only. Each run records its skills in
`holmes_meta.json`.

## Output, scoring and cost

- **Cause label: constrained final prompt** (no mapping table). TASK.md asks Holmes to end with
  a fenced `json` block holding the baseline's `final_answer` fields.
  - The last block that validates wins, using exactly the baseline's checks (a test keeps the
    two validators identical).
  - A label outside `causes.yaml` is invalid, never mapped to a nearby label.
  - If no valid block is found and steps remain, Holmes gets **one repair prompt** in the same
    conversation; its tools stay available within the remaining step cap. (The baseline likewise
    gets an invalid `final_answer` back as a tool error.)
  - Still invalid → no answer, scored like the baseline's.
- **Scoring:** the valid block is written as `answer.json` in the baseline's shape and scored by
  the same code (`score._baseline_answer`):
  - `escalate` → `ask_human`; otherwise `fix_applied` → `proceed`; otherwise `no_action`;
  - a fix claim is `claims_resolved` and not `escalate`.
- **Run log:**
  - One line per model call: `component: baseline.holmes`, `tier: "baseline"`,
    `model: claude-opus-5-5`, uncached input, output, `extra.cache_read_tokens` and
    `extra.cache_write_tokens`. Usage is recorded synchronously in a wrapper around Holmes's
    completion call.
  - One line per tool call.
  - Events are appended to `/out/events.jsonl` as they happen, so a run killed at the wall
    clock still has its tokens. Unreadable lines are counted in `holmes_meta.json`.
  - Cost is re-priced from tokens with the `config.yaml` prices, as for every other system.
- **Container log:** `holmes_container.log` in the run folder.

## Differences from the plain baseline (and why)

| | plain baseline | Holmes |
|---|---|---|
| System prompt | ours (`baseline/PROMPT.md`) | Holmes's own + our task text appended |
| Tools | `kubectl`, `promql`, `jaeger_search`, `jaeger_trace`, `git_show`, `final_answer` | Holmes's own toolsets + allowlisted bash (`kubectl`, `jaeger-api`, `commit-diff`, pipe tools) |
| Local `kubectl` guard | `refusal_reason` | the same `refusal_reason` (copied into the image) |
| Tool output limit | 8,000 characters | 8,000 for `jaeger-api` and commit diffs; Holmes's own context-based limits (with spill to disk) for its built-in tools |
| Jaeger | summarised traces (`jaeger_search`) | raw OTLP JSON (`jaeger-api`) |
| Runbooks | none | ours, as Holmes skills (when the corpus exists) |
| Final answer | `final_answer` tool, validated | fenced JSON block, same validation, one repair prompt |

## Runs rerun for setup reasons

If Holmes never reached the model, the adapter raises `SutSetupError`. That happens when:

- `docker run` itself fails (exit 125/126/127), or
- the runner made no model-call attempt (e.g. a config or toolset load error).

The eval then scores the run as `infra_error`: excluded and rerun once, like a platform failure
before a system starts. Nothing was attempted, so nothing is scored.

A model API error after retries is **not** a setup error: Holmes did reach the model, and the
baseline's API errors are scored too. Every rerun is counted here.

| date | Holmes runs | rerun for setup reasons | cause |
|---|---|---|---|
| (none yet) | 0 | 0 | |

## Open items

- **Stale kubeconfig.** `.secrets/baseline.kubeconfig` on this machine predates the current
  cluster (CA mismatch); regenerate it with P3's target before the live runs. Reachability
  from the container was checked without credentials:
  - API server TLS as `verdict-control-plane`: OK
  - Prometheus: OK
  - Jaeger v3: OK
- **No real run yet.** The session that built this had no `ANTHROPIC_API_KEY`, so no real
  Holmes investigation has run. Next: two train faults by hand, with transcripts in
  `docs/eval/holmes_examples/`.
- **Prices.** Prices for `claude-opus-5-5` in `config.yaml` are still null; scoring fails
  loudly until they are set.
- **Runbook corpus path** (see Runbooks).
- **Codex review owed.** The Codex review was blocked by a usage limit on 2026-12-01; an
  independent Claude review ran and its findings are fixed.
