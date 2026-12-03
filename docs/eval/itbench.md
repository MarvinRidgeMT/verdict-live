# ITBench-AA external test (ADD-10): dataset, license, metric

Status 2026-12-01: offline groundwork done (download, index, offline verdict-read tools, incident adapter, scorer, CLI). The Verdict and baseline runs wait for the Dec 4 gate and for Sid's agent (see "What is left"). No agent has been run on these tasks, so nothing has been tuned on them.

## Dataset

| | |
|---|---|
| Dataset | [`ArtificialAnalysis/ITBench-AA`](https://huggingface.co/datasets/ArtificialAnalysis/ITBench-AA), config `sre`, split `test` |
| Revision | `76df38a82288f75ba9e41dc8c515033332497473` (pinned in `eval/verdict_eval/itbench/__main__.py`) |
| Tasks | 40 public scenarios (of 59; the 19 private ones are not released) |
| Size | 29 GB of snapshots (13 MB to 1.3 GB per scenario) |
| License | **CC-BY-4.0** (dataset card metadata). Use and publication of results are allowed with attribution. Upstream [`itbench-hub/ITBench`](https://github.com/itbench-hub/ITBench) is Apache-2.0. |
| Citation | The card asks users to cite IBM's ITBench paper alongside the release. Cite both in anything we publish. |

IBM's evaluator ([`itbench-hub/ITBench-Evaluations`](https://github.com/itbench-hub/ITBench-Evaluations)) and agent prompts ([`ITBench-CISO-SRE-FinOps-Agent`](https://github.com/itbench-hub/ITBench-CISO-SRE-FinOps-Agent)) have **no license file**, so we read them for the metric and the answer format but copy no code from them.

### Download

```bash
REV=76df38a82288f75ba9e41dc8c515033332497473
uvx --from huggingface_hub hf download ArtificialAnalysis/ITBench-AA --repo-type dataset --revision $REV \
  --include "sre/*/ground_truth.yaml" --include "sre/data.jsonl" --local-dir data/itbench/$REV/ground_truth
uvx --from huggingface_hub hf download ArtificialAnalysis/ITBench-AA --repo-type dataset --revision $REV \
  --include "sre/*" --exclude "*/ground_truth.yaml" --exclude "sre/data.jsonl" --local-dir data/itbench/$REV/snapshots
uv run python -m verdict_eval.itbench prepare      # index all 40 (about 7 min, 24 GB of SQLite in data/itbench/cache)
```

`data/itbench/` is gitignored. Keep it outside any worktree that may be cleaned up (the first download was deleted with its worktree on 2026-12-02); `prepare`, `serve` and `incident` take `--snapshots` and `--cache`. The index refuses symlinked inputs and anything resolving outside the scenario folder. Its cache key fingerprints every input file (name, size, mtime), so a re-downloaded snapshot is re-indexed, and `prepare` prints how many rows per table were rejected: unparseable, no timestamp, no identity, or unparseable attributes or tags. Re-check those counts after re-downloading; the rules got stricter after the first full index. The answers (`ground_truth.yaml` per scenario and `sre/data.jsonl`, which also embeds them) are downloaded into their own folder. `find data/itbench/$REV/snapshots -name 'ground_truth*'` prints nothing.

### Answer isolation

- Only `gt.py` and `scorer.py` read answers, and only the `score` command imports them.
- The snapshot index reads an allowlist of evidence files and refuses any path with a `ground_truth*` part.
- A test plants a canary in a fixture's `ground_truth.yaml` and calls all 11 tools. It checks that the canary never appears in the index or in any tool output.
- Another test parses the agent-facing modules and fails if they import `gt`/`scorer` or mention `ground_truth/`.
- Incident ids are opaque (`inc-…`). The `Scenario-N` name never reaches the incident or the tools.

## What a snapshot contains

| File | Content |
|---|---|
| `alerts/alerts_at_<time>.json` | firing/pending alerts each minute (Prometheus `/api/v1/alerts` shape; 33 files wrap it as `{"data": {"alerts": [...]}}`). Scenario-11 has a single `alerts_in_alerting_state_<time>Z.json` instead. |
| `k8s_objects_raw.tsv` | every Kubernetes object, pulled in rounds (every 5 minutes in the scenarios checked) |
| `k8s_events_raw.tsv` | Kubernetes events (`events.k8s.io/v1` and core `v1`) |
| `otel_logs_raw.tsv` | application logs (OpenTelemetry) |
| `otel_traces_raw.tsv` | spans |
| `metrics/pod_<pod>_raw.tsv`, `metrics/service_<svc>_raw.tsv` | raw samples: `metric_name, timestamp, value`, then label columns (often a `tags` dict) |

There are two file formats, both handled by `normalize.py` (`prepare` indexed all 40 in about 7 minutes, 24 GB of SQLite):
- **flat** (Scenarios 3, 26, 27, 37, 40): snake_case columns.
- **raw OTel ClickHouse export** (the other 35): the Kubernetes objects and events are log records whose `Body` is the object.

No snapshot has an application topology file or a Git repository.

### Data caveats found while indexing

- **The telemetry stops before the alerts do.** In 39 of 40 scenarios, metrics, logs, traces, events and objects end 5–47 minutes before the last alert file (Scenario-38: 47 minutes). Scenario-11 is the exception: its telemetry runs 8 minutes past its single alert file. The offline clock ("now" for the tools) is therefore the newest telemetry row, not the last alert file; otherwise the tools' default "last 15 minutes" windows come back empty. Alerts that fired after that are still in the incident, because ITBench gives its agent every alert file too. Some scenarios' traces end before the alert window even starts (Scenario-1 traces end 47 minutes before "now").
- **The traces look capped.** Span counts are round numbers (10,000, 20,000, …, 180,000), so the dataset probably sampled the traces.
- **The flat scenarios are thinner.** They have only 2–5 log lines, and their spans carry no pod name.
- **The flat scenarios also lost metric labels.** Their metric files keep only `pod_name`/`namespace` (or `service_name`, …), so several series share one label set: same timestamp, different values. 41–47 of about 98 metric names per flat scenario are affected. The offline Prometheus refuses them with an explanation rather than return made-up numbers; this is a real handicap on those 5 tasks.
- **The events files are watch streams.** One Event appears as ADDED, then MODIFIED (count bumped), then DELETED. The tools show each Event once, as its newest version, never a sum of its records. Deletions come in bursts. Clean-up before the incident window is honored (Scenario-7: 17:27–17:28, window opens 17:30). Teardown at the end of capture is ignored (Scenario-3: every Event deleted 21:38:07–21:38:33, seconds before capture ends at 21:38:47); otherwise the incident's own events would vanish.
- Scenario-12 also contains `assertion.json` and `status.json` (harness status). They are not indexed and not visible through the tools.
- Scenario-11's alert window is 2 minutes, from its single alert file.
- Scenarios 20, 24, 102 and 105 have alert windows of about 2.7 hours.

### How many answers can be reached at all (checked 2026-12-01, before any run)

For each task, does any entity that an agent can see through the tools match the root cause? "Visible" means an object in the object dump, or the subject of an event. This bounds the best possible score; it was computed by `gt.py`/`scorer.py` only, and no agent saw it.

| Reachable as | Tasks | What they are |
|---|---|---|
| a visible object, strict match | 23 | Deployments, Pods, Services, ConfigMaps, NetworkPolicies, … |
| an event subject only, strict match | 2 | found with `get_events` |
| lenient match only | 11 | mostly Chaos Mesh resources (`NetworkChaos`, `StressChaos`, `JVMChaos`, `Schedule`) |
| not matchable from visible evidence | 4 | Scenarios 26, 27 (chaos objects absent from the flat-format files), 29, 37 (a `Namespace` object not in the dump) |

So the strict score is capped at **25/40 = 0.625** and the lenient score at **36/40 = 0.90**, before any agent error.

Why the Chaos Mesh tasks need the lenient rule:
- They live in the `chaos-mesh` namespace. Verdict's tools only show them through `get_events(namespace="chaos-mesh")`, because `get_resource` allows core kinds only and the object dump doesn't include them.
- The names visible there are the children a `Schedule` creates, with generated suffixes, while the answer names the base resource.
- Artificial Analysis' LLM-normalized matching would plausibly accept the child names, so report the lenient score next to the strict one, never strict alone.

Two scorer bugs were found by this check and fixed before any run:
- 11 root causes are given by an exact `name` instead of a `filter` (the loader had ignored `name`).
- One filter, `*.*`, is not a valid regex; it's now read as "any name".

## The offline tools

`python -m verdict_eval.itbench serve --scenario Scenario-N` runs the same verdict-read MCP server the live agent uses (`mcp_read.server.build_server`, unchanged), with the same 11 tool names, signatures, output caps, evidence ids and run-log lines. Only the backends are swapped:

| Tool | Offline behaviour |
|---|---|
| `list_pods`, `get_resource` | objects present in the last pull round before "now"; a deleted object returns "not found (deleted; last seen …)". Secrets are refused. |
| `get_events` | from the events file: each Event once (newest version), in the shape the live tool reads |
| `get_logs` | OpenTelemetry log records for the pod (`<time> <severity> <body>`, all containers mixed); `previous=True` explains that crashed-instance logs aren't captured; for a multi-container pod the output says the lines are from all its containers |
| `prom_query`, `prom_instant` | a stated PromQL subset over the raw samples: selectors (`=`, `!=`, `=~`, `!~`, regexes anchored), `rate`/`increase` (slope over the window, counter resets handled, no edge extrapolation), and `sum/avg/min/max/count` with `by`/`without`. Anything else is refused with that list, never answered approximately. So are metrics whose series got mixed (flat scenarios), selectors over 2,000 series or 500,000 samples ("narrow the query"), and regexes that RE2 would reject or that could backtrack. Allowed are quantifiers on single characters or classes only, at most 2 choice points per pattern (variable quantifiers or alternations), no lookaround or backreferences, and at most 200 characters; `.*ERR.*` and `STATUS_CODE_(ERROR\|UNSET)` work. |
| `jaeger_search`, `jaeger_trace` | traces rebuilt from spans in Jaeger's JSON shape |
| `git_log`, `git_show`, `git_diff_live` | "no GitOps history in this offline snapshot" |

Nothing an agent can see names the benchmark (a recall cue for a public dataset): the context, error messages and incident say "offline snapshot". The readers whose answers depend on "now" (`list_pods`, `get_events`, `jaeger_search`, Jaeger callers) refuse to run outside `frozen_clock(snap.end)`, so a caller that forgets the clock fails loudly instead of getting empty windows.

The incident (`incident --scenario …`) is built by P4's unchanged `incident.builder.build_incident` over the same backends. It never fakes the fields that can't exist offline, so the two schema gaps are always reported: `cluster.context` is `offline-snapshot` (the contract pins `kind-verdict`), and `cluster.manifests_head` is null.

## Metric

Average precision at full recall, as published by Artificial Analysis and IBM:
- Per repeat, if the agent's contributing-factor entities include every ground-truth root cause, the score is their precision, TP / (TP + FP). Otherwise it is 0.
- The headline is the mean over tasks × 3 repeats ([HF blog](https://huggingface.co/blog/ibm-research/itbench-aa), [AA page](https://artificialanalysis.ai/evaluations/itbench-aa)).

Ground truth gives entity `groups` (kind, namespace, name regex `filter`, `root_cause`) and `aliases`. An entity matching any group aliased to a root cause counts, and each alias group counts once for recall (IBM's judge prompt, `entity_correctness.py`). All 40 public tasks have exactly one root-cause group, aliased to 1–4 groups.

Our scorer (`scorer.py`) is deterministic:
- **Strict (headline):** kind (case-insensitive), namespace, and a full regex match of the name.
- **Lenient (sensitivity check only):** Pod, Deployment, ReplicaSet, StatefulSet, DaemonSet and Service are interchangeable, filters match a prefix, and a workload named `N` matches a pod filter `N-.*`.

Intervals are 95% bootstraps over tasks, keeping each task's repeats together.

## Comparability (say this whenever we show a number)

Published ITBench-AA scores come from a different harness, so they are context only, never "we beat model X". The differences:
- **Harness:** the published runs used Artificial Analysis' Stirrup harness: shell access to the raw files, a 100-turn cap, 3 repeats, over all 59 tasks including the 19 private ones.
- **Matching:** they used LLM-normalized entity matching. Ours is deterministic, with a reachable ceiling of 25/40 strict and 36/40 lenient (see above).
- **Tools:** their agent had a shell over every file. Ours has verdict-read, which only reaches core Kubernetes kinds and the event stream.
- **Our runs:** the 40 public tasks only, through our offline tools.

**Contamination:** the public tasks and their answers have been on Hugging Face since May 2026, so models trained after that may have seen them. Opaque incident ids keep the scenario name out of the prompt, but that can't rule out recall.

## What is left (Task 10 of `docs/plans/anish-itbench.md`, after the Dec 4 gate)

1. **Sid:** Verdict has to name entities (`<label>@namespace/Kind/name` or `namespace/Kind/name`) and take an incident plus a verdict-read server address. Requested in `docs/platform/requests.md`.
2. **Baseline (PR #6):** an ITBench mode with the same offline tools (its `kubectl` tool needs an offline emulation over `SnapshotKube`) and the same model and budget.
3. **Run and score:** 3 repeats on all 40 tasks (or a stated seeded subset of 10–20) with `MAX_USD` set, scored with `python -m verdict_eval.itbench score --outputs <dir> [--scenarios …] --repeats 3`. Every expected task × repeat is scored; a missing or unreadable output counts 0 and is listed. Write the `inc-… → Scenario-N` map to the run directory only; `incident` currently just prints it to stderr. Report in `results/itbench.md` with intervals, cost per task, set sizes, coverage, every per-task result, the tier used and the caveats above.
