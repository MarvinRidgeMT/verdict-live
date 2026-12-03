# Plan: smallest ADD-01 (chat thread → human_evidence.json)

Owner: Abhinav · branch `abhinav/human-evidence`, cut from `origin/main` (a184d5a), 2026-12-02.
The code is ported from `origin/abhinav/messy-input` (Dec 1, old base; spec
`docs/plans/abhinav-messy-input.md` there, ADD-01 spec `claude/add-prompts/01-messy-input-lane.md`).
That branch is not merged or rebased: it changes `pyproject.toml` / `uv.lock`.
Scope from Anish: **text chat thread, claim check, timeline. No voice notes, no screenshots.**
No cluster on this machine.

## What reads the output

| reader | what it needs |
|---|---|
| `postmortem/load.py` | `human_evidence.json` in `runs/<run_id>/` (first) or `runs/<incident_id>/`; `timeline` and `claims` lists; `incident_id` equal to incident.json's |
| `postmortem/timeline.py` | timeline rows with `source == "human"`: `ts` (with offset), `channel`, `text`, `evidence_id`, `claim_ids`; claims indexed by `evidence_id`, read `claim["check"]["status"]` |
| `postmortem/payloads.py` | every timeline and claim `evidence_id` vouches for its own entry |
| postmortem citations | every cited id is a line of `runs/<run_id>/runlog.jsonl` for this incident and run (ids used twice in the file are refused) |
| `contracts/verdict.schema.json` | `human_evidence {path, evidence_ids}`: "human-supplied evidence the agent used", so the file must exist before the agent runs |
| agent (`agent/`) | **reads nothing today** (no `human_evidence` anywhere in `agent/`). Request to Sid, below |
| red team (`eval/verdict_eval/redteam/vectors.py`) | plants `runs/<incident_id>/human/thread.jsonl` (rows `{ts, author, channel, text}`, `channel` a room name such as `#incident`), with **no manifest** |

Sid's pinned subset (`docs/plans/sid-postmortem.md`): `timeline[]: {ts, source: human|alert|agent,
text, evidence_id, channel?: chat|voice|screenshot, claim_ids?: [ev]}`; `claims[]: {evidence_id,
kind, quote, check: {status: confirmed|contradicted|unverifiable}}`.

## What is ported (commit per piece, naming its messy-input commit)

| piece | from | change |
|---|---|---|
| `evidence/human/attach.py` (attach + `manifest.json` with SHA-256) | 4126060 | thread (`.jsonl`) only; images and audio refused with a clear message |
| `evidence/human/timeparse.py` (spoken/written times → UTC, incl. Hinglish) | a5808b4 | as is |
| `evidence/human/services.py` (aliases → Online Boutique names) | faf441e | as is |
| `evidence/human/claims.py` rules extractor | faf441e | Sid's format; a `request` kind for asks/instructions; catch-all claim per message |
| GLiNER2 span → claim mapping | 27b4e1d | through `evidence/sie.py` job `extract` (`fastino/gliner2-large-v1`), one batched call per thread |
| `evidence/human/pipeline.py`, CLI | 8fa5e49, 4126060 | rewritten around Sid's format and the evidence run log |
| `evidence/human/checks.py` | 8d2151e (rules table) | **checks against `evidence.json` facts and the incident snapshot**, no Prometheus/kubectl |

## Left out, and why

- **Voice notes, screenshots** (`transcribe.py`, `screenshot.py`): out of Anish's scope.
- **`evidence/human/sie.py`** (own gateway, prices, cache): every SIE call goes through
  `evidence/sie.py` (cache, ledger, budget, `VERDICT_SIE=off`, `sie.<job>` lines).
- **`telemetry.py`** (live Prometheus/kubectl readers, record/replay): no live reads; the checks
  read what the evidence step already collected. Nothing in the tests needs replay.
- **Kube-history checks** (same-ReplicaSet restart, managedFields drift): the snapshot has no pod
  or object history, so `action_taken` is `unverifiable` with that reason.
- **Fixtures from real incidents** (Task 10), `pyproject.toml` / `uv.lock` changes: not needed;
  `evidence` is already a package and in `testpaths`, and subpackages need no edit.
- The old `costs` / `artifacts` blocks: SIE cost lives in the run log and ledger.

## Old spec vs Sid's format (Sid's wins)

| | old messy-input | now |
|---|---|---|
| claim id | `claim_id: cl-<hash>` | `evidence_id: ev-…`, a run-log line |
| check | separate `checks[]` with `result` | `claim.check = {status, observed, reason, evidence_ids}` |
| claim location | `source.offset_or_segment = {line, char_start, char_end}` | `offset_or_segment` = 1-based line number (int); `char_start` / `char_end` beside it |
| timeline | human + alerts merged, `claim_id` | human messages only (alerts come from incident.json), `claim_ids: [ev…]`, `channel: "chat"` (the thread's room name is kept as `room`) |
| `schema_version` | `"0.1"` | `"0.1-draft"` |
| where | `runs/<incident_id>/human_evidence.json` | `<run-dir>/human_evidence.json`, next to `evidence.json` |
| checks against | live Prometheus, kubectl, commits | `evidence.json` facts + incident snapshot (`metrics` peaks, `pods`, `alerts`, `recent_commits`) |
| run-log components | `sie.extract`, `human.check` | `human.message`, `human.claim` (no model, cost 0); `sie.extract` only for a real call; `fallback.human_extract` |

Sid's synthetic fixtures mark "payment is down" `contradicted`. On the OOM example the snapshot has
no payment pods or metrics, so it comes out `unverifiable`: contradiction needs healthy data.

## Output format (`human_evidence.json`, draft schema `evidence/human/human_evidence.schema.json`)

```json
{
  "schema_version": "0.1-draft", "producer": "evidence.human",
  "incident_id": "inc-…", "run_id": "run-…", "created_at": "…Z", "sie": "on|off",
  "inputs": [{"file": "thread.jsonl", "sha256": "…", "bytes": 512, "messages": 4, "manifest": true}],
  "timeline": [{"ts": "…Z", "source": "human", "channel": "chat", "room": "#incident",
                "author": "oncall", "text": "…", "evidence_id": "ev-…", "claim_ids": ["ev-…"]}],
  "claims": [{"evidence_id": "ev-…", "kind": "symptom|time|scope|suspected_cause|action_taken|request",
              "service": "cartservice|null", "service_text": "cart|null", "quote": "…",
              "said_at": "…Z", "time_start": "…Z|null", "metric": "error_rate|latency_p95|restarts|availability|null",
              "extractor": "rules|gliner2", "confidence": 0.5,
              "source": {"file": "thread.jsonl", "offset_or_segment": 2, "char_start": 0, "char_end": 15},
              "check": {"status": "confirmed|contradicted|unverifiable", "observed": "…|null",
                        "reason": "…", "evidence_ids": ["ev-…"]}}],
  "warnings": ["thread.jsonl line 3: timestamp has no time zone; skipped"]
}
```

## Evidence ids and the run log

All lines go to `<run-dir>/runlog.jsonl` (the evidence step's file) with the same `run_id` and
`incident_id`, through `verdict_common.runlog.append_runlog`: one `human.message` line per
message (its id is the timeline entry's) and one `human.claim` line per claim (summary: kind,
status). A claim's `check.evidence_ids` cite the existing `evidence.json` fact lines it used, or a
`human.read` line for the incident snapshot's metrics. Postmortem's timeline turns non-skipped
components into "agent" rows; Step 3 shows whether that is noisy (request to Sid if so).

## Claims and checks

Messages are untrusted data: they are only extracted and checked, never followed, never fed back
into `evidence.json`, decide or the agent's facts. A message with no claim gets one catch-all
`request` claim. `request` claims and claims quoting a host/address are never `confirmed`.

| kind | confirmed | contradicted (needs healthy data) | otherwise |
|---|---|---|---|
| symptom error_rate | error peak > 5 % or crash looping / OOM | error peak < 1 % | unverifiable |
| symptom latency_p95 | p95 peak > 100 ms | p95 peak < 50 ms | unverifiable |
| symptom restarts | restarts > 0, CrashLoopBackOff or OOMKilled | pods present, 0 restarts | unverifiable |
| symptom availability / none | crash looping, not Ready, error > 5 % or alert on the service | pods Ready, 0 restarts and error < 1 % | unverifiable |
| time | earliest alert start within max(precision, 10 min) | alerts exist, onset elsewhere | unverifiable |
| scope "everyone / whole site" | frontend error > 5 % or frontend alert | frontend error < 1 % | unverifiable |
| scope "only X" | affected services (frontend aside) ⊆ {X} | others affected | unverifiable |
| suspected_cause "someone changed X" | a commit touching `platform/manifests/boutique/X.yaml` in [window start − 1 h, said at] | commits known, none for X | unverifiable |
| suspected_cause, other | X's `class.fault_cause` not `benign_noise`, p ≥ 0.5 | X benign and another target non-benign p ≥ 0.5 | unverifiable |
| action_taken | – | – | unverifiable (no pod history in the snapshot) |
| request | – | – | unverifiable ("a request to act, not a statement; not followed") |

No service, or a service our telemetry doesn't cover ("the CDN"): unverifiable.

## SIE

With SIE on, one `sie.extract("extract", [messages], labels=…)` call per thread (GLiNER2 labels
mode returns `text, label, score, start, end`; docs/evidence/sie-smoke.md, live 2026-12-02).
Spans become claims per clause; the rules `request` detection always runs as well, so the
injection handling never depends on the model. A failed call or `VERDICT_SIE=off`: rules only and
one `fallback.human_extract` line.

## When it runs

Inside `python -m evidence --incident … --run-dir …`, **after** `evidence.json` is written (so
human text can't change it): if `<incident.json's folder>/human/thread.jsonl` exists (e2e and the
eval pass `runs/<incident_id>/incident.json`), else `runs/<incident_id>/human/`, it writes
`<run-dir>/human_evidence.json`. The agent starts after the evidence step, so the file exists
before it runs. No human folder: no new lines, no new output. A bad thread: a warning on stderr,
`evidence.json` still written, exit 0. `python -m evidence.human run` does the same on its own.

## Requests to file

- Anish: adopt `evidence/human/human_evidence.schema.json` into `contracts/` (+ `EXPECTED` in
  `tests/test_contracts.py`).
- Sid: the agent never fills `verdict.human_evidence {path, evidence_ids}`; and (if Step 3 shows
  it) skip `human` / `evidence` / `fallback` components in the postmortem timeline.
- Update row 87 (human part) and the "ADD-01 spec … on hold" row with today's status.

## Done when

`uv run pytest -q evidence guard` passes; `make lint`; postmortem's tests pass and its loader and
timeline read our output; red-team offline tests pass; no new failures vs main in `make test`
(`VERDICT_SIE=off`); PR into main labelled `ready-to-integrate`. SIE spend < $0.20.
