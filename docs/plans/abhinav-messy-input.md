# ADD-01 Messy Human Input Lane: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a human report (chat thread, dashboard screenshots, voice notes) into typed, sourced claims, check each claim against telemetry with deterministic rules, and write `runs/<incident_id>/human_evidence.json` with a merged timeline that Sid's postmortem (ADD-08) consumes.

**Architecture:** New package `evidence` (Abhinav's), subpackage `evidence/human/`. Each step is a small module with injectable backends:
- SIE client: wrapped with a content-hash cache and run-log lines.
- Telemetry readers (Prometheus, kube, incident.json): live implementations plus record and replay, so checks are unit-testable on recorded responses.
- The pipeline wires the modules together. `VERDICT_SIE=off` switches to a rules-only, text-only path.

**Tech Stack:** Python 3.12 via uv, `sie-sdk` 0.11.5, jsonschema, requests, pytest.

**Spec:** `~/Downloads/01-messy-input-lane.md` (ADD-01).

**SIE facts:** Checked 2026-12-01 against superlinked.com/docs, superlinked.com/models and github.com/superlinked/sie@b1e6238.
- Everything goes through `SIEClient.extract(model, item, *, labels=, instruction=, options=)`.
- Serverless needs `SIE_API_KEY`.
- The local server is `ghcr.io/superlinked/sie-server:*-cpu-default` on port 8080. We map it to host port 18080, because 8080 is the boutique frontend port-forward.

## Global Constraints
- Cluster-changing commands go only through `scripts/with-cluster-lock`. Context is `kind-verdict` only. Opaque ids (`new_id`).
- Never read `faults/ground_truth/`, `faults/heldout/` or `faults/.runs/` from code in `evidence/`.
- Fixture dirs are named by incident id, never by fault variant.
- Models (SIE ids):

| Step | Model | Where |
|---|---|---|
| Transcription | `openai/whisper-large-v3-turbo` | Serverless |
| VQA (`<DocVQA>` + `instruction`) | `mynkchaudhry/Florence-2-FT-DocVQA` | local only |
| Caption (`<CAPTION>`) | `microsoft/Florence-2-base` | local only |
| OCR | `zai-org/GLM-OCR` | Serverless; locally it needs the transformers5 GPU image |
| Extraction (labels mode, which returns score + start/end) | `fastino/gliner2-base-v1` | Serverless |

- Prices: Whisper $0.00276/audio-min, GLM-OCR $0.25/1k images, gliner2-base $0.0929/1M tokens, local Florence $0.
  - Price constants carry their source URL in a comment.
  - When a response carries `request.credits_debited_decimal`, record it in run-log `extra`.
- Run-log components: `sie.transcribe`, `sie.image`, `sie.ocr`, `sie.extract`, and `human.check` for each telemetry check.
  - Tier `"0"`. Path: `runs/<incident_id>/runlog.jsonl`, the same as `mcp_read/calllog.py` on PR #12.
- A cache hit makes no SIE call. It still writes a run-log line: `cost_usd` 0, `extra.cache="hit"`, and the original request id.
- Thresholds come from `docs/platform/metrics.md`: error ratio > 0.05, p95 > 100 ms. Healthy limits for "contradicted": error ratio < 0.01 with traffic present, p95 < 50 ms.
- `VERDICT_SIE=off`: skip audio and images, use rules-only extraction on `thread.jsonl`, and make zero SIE calls.
- `human_evidence.json` validates against `contracts/human_evidence.schema.json` (DRAFT v0.1).

## Review Focus
1. **Spoken clock time with no am/pm or date** ("since about 2", said at 14:20 local). It resolves to the latest 02:00 or 14:00 that is at or before the reference time, in the speaker's tz. Test `test_bare_hour_picks_latest_past_occurrence`.
2. **A human "restart" that the fault's own rollout imitates** (new pod from a new ReplicaSet). It must not confirm the action. Only a replacement pod in the same ReplicaSet, or a `restartedAt` annotation in the window, counts. Test `test_rollout_pod_does_not_confirm_restart`.
3. **A service the telemetry doesn't cover** ("the CDN"), or an untraced service (cart, shipping, ads). The first gives `unverifiable`, never `contradicted`. The second uses client spans of callers. Tests `test_unknown_service_unverifiable`, `test_untraced_service_uses_client_spans`.
4. **A Prometheus or kube read error mid-run.** That one check becomes `unverifiable` with the error in `reason`. The run still writes the file. Test `test_reader_error_marks_unverifiable`.
5. **Re-attaching the same file, or a filename collision.** Same sha gives a no-op. A different sha with the same name gets a suffix, and the manifest stays consistent. Tests `test_attach_same_file_twice_is_noop`, `test_attach_name_collision_gets_suffix`.

---

### Task 1: Package skeleton, attach + manifest, CLI, make targets

**Files:**
- Create: `evidence/__init__.py`, `evidence/human/__init__.py`, `evidence/human/attach.py`, `evidence/human/__main__.py`, `evidence/evidence.mk`.
- Modify: `pyproject.toml` (packages, testpaths, the dependency `sie-sdk>=0.11.5; python_version >= '3.12'`) and `Makefile` (`include evidence/evidence.mk`).
- Test: `evidence/human/tests/test_attach.py`.

**Interfaces (produces):**
- `KINDS = {"thread": (".jsonl",), "image": (".png", ".jpg", ".jpeg"), "audio": (".m4a", ".wav", ".mp3")}`
- `attach(incident_id: str, path: Path, *, runs_dir: Path | None = None, recorded_at: str | None = None, author: str | None = None, tz: str | None = None) -> dict`
  - Copies the file into `runs/<id>/human/` and returns the manifest entry.
  - Entry fields: `{name, kind, sha256, bytes, added_at, recorded_at, author, tz}`.
- `load_manifest(human_dir: Path) -> dict`, giving `{schema_version: "0.1", incident_id, files: [...]}`.
- `runs_root() -> Path`: `VERDICT_RUNS_DIR` or `<repo>/runs`.
- CLI: `python -m evidence.human attach <incident_id> <path>... [--recorded-at ISO] [--author] [--tz IANA]` and `python -m evidence.human run <incident_id>`.
- Make targets: `make human-attach INCIDENT=.. FILE=..` and `make human-evidence INCIDENT=..`.

Steps:
- [ ] Write tests:
  - `test_attach_records_sha256_and_kind`
  - `test_attach_same_file_twice_is_noop`
  - `test_attach_name_collision_gets_suffix`
  - `test_attach_rejects_unknown_extension`
  - `test_attach_rejects_bad_incident_id`, which requires `^inc-[0-9a-f]{12}$`
  - `test_recorded_at_defaults_to_file_mtime_utc`
- [ ] Run them: they fail.
- [ ] Implement. Write `manifest.json` atomically.
- [ ] Run them: they pass.
- [ ] Commit.

### Task 2: Time normalization (rules, shared by both paths)

**Files:** Create `evidence/human/timeparse.py`. Test `evidence/human/tests/test_timeparse.py`.

**Interfaces:**
- `@dataclass(frozen=True) TimeRef(start: datetime | None, end: datetime | None, text: str, precision_s: int)`
- `find_time_expressions(text: str) -> list[tuple[int, int]]`: char spans.
- `normalize(text: str, ref: datetime, tz: ZoneInfo) -> TimeRef | None`. `ref` is tz-aware.

Cases and tests:

| Input | Result | Test |
|---|---|---|
| "since about 2" at 14:20 local | 14:00 local → UTC, precision 600 | `test_bare_hour_picks_latest_past_occurrence` |
| "since 2:10pm" | `start` 14:10, `end` None, precision 120 | |
| "10 minutes ago" | `ref` minus 10 min, precision 120 | |
| "an hour ago" | | |
| "half an hour ago" | | |
| "a few minutes ago" | precision 300 | |
| "for the last 20 minutes" | `start` = `ref` − 20 min, `end` = `ref` | |
| "just now" | | |
| "14:05" | | |
| Hinglish "2 baje se" | | |
| Hinglish "10 minute pehle" | | |
| "since 2:30" said at 2:25 | allows up to 10 min ahead, so same day | `test_small_future_tolerance` |
| text with no time | None | |

Steps: tests → fail → implement with regexes → pass → commit.

### Task 3: Services, claim model, rules extractor

**Files:**
- Create: `evidence/human/services.py`, `evidence/human/claims.py`.
- Test: `evidence/human/tests/test_claims.py`.

**Interfaces:**
- `SERVICES`: alias map onto canonical names. The canonical set is frontend, cartservice, checkoutservice, paymentservice, productcatalogservice, currencyservice, shippingservice, emailservice, recommendationservice, adservice, redis-cart.
  - Example aliases: "site/website/storefront" → frontend; "cart/basket" → cartservice; "payment(s)" → paymentservice; "catalog/products" → productcatalogservice; "recs/recommendations" → recommendationservice; "ads" → adservice; "redis" → redis-cart.
- `TRACED = {frontend, checkoutservice, productcatalogservice, currencyservice, paymentservice, emailservice, recommendationservice}`.
- `match_service(text: str) -> tuple[str | None, str | None]`, returning `(canonical, surface)`. It also detects unknown infra nouns (cdn, database, dns, load balancer) and returns `(None, surface)`.
- `TextUnit(text: str, file: str, ts: datetime, tz: ZoneInfo, locator: dict)`. `locator` is one of:
  - `{"line": n}`
  - `{"segment": n, "start_s": f, "end_s": f}`
  - `{"field": name}`
- `Claim` is a frozen dataclass, serialized with `to_dict()`. Fields:
  - `claim_id`
  - `kind` (symptom | time | scope | suspected_cause | action_taken)
  - `service`, `service_text`
  - `time_start`, `time_end`, `time_text`, `time_precision_s`
  - `metric`: error_rate | latency_p95 | restarts | availability | None
  - `value`
  - `quote`
  - `confidence`
  - `extractor`: gliner2 | rules
  - `source`: `{file, offset_or_segment: {**locator, "char_start", "char_end"}}`
  - `evidence_ids`
- `metric_for(text: str) -> str | None`: keyword map.
- `rules_extract(units: list[TextUnit]) -> list[Claim]`:
  - Splits units into clauses.
  - Classifies each clause in priority order: action_taken (first-person action verbs, plus Hinglish "kiya"), then suspected_cause, then symptom, then scope, then time (a time expression only).
  - Confidence is 0.5.

Tests:
- `test_rules_symptom_payment_down`
- `test_rules_action_restart`
- `test_rules_suspected_cause_config`
- `test_rules_time_only_claim`
- `test_unknown_service_kept_as_text`
- `test_quote_offsets_point_into_source`, which asserts `unit.text[cs:ce] == quote`
- `test_claim_schema_roundtrip`, which validates against the Task 9 claim `$def` once that exists (keep it xfail until then, or order Task 9 first in execution)

### Task 4: SIE wrapper (cache, run log, cost) and the fake client

**Files:**
- Create: `evidence/human/sie.py`.
- Test: `evidence/human/tests/test_sie.py`, `evidence/human/tests/fakes.py` (`FakeSIE`).

**Interfaces:**
- `class SieBackend(Protocol): def extract(self, model, item, *, labels=None, instruction=None, options=None) -> dict`
- `PRICES: dict[str, tuple[str, float]]`: model → (unit, usd per unit). Units are `audio_ms`, `images`, `input_tokens`, or `local`.
- `class SieGateway`:
  - Constructor: `__init__(self, *, serverless: SieBackend | None, local: SieBackend | None, cache_dir: Path, runlog: Path, run_id: str, incident_id: str)`.
  - `call(component: str, model: str, payload_bytes: bytes, item: dict, **kw) -> tuple[dict, str]` returns `(result, evidence_id)`.
  - The cache key is `sha256(payload_bytes) + args_digest({model, kw})`.
  - It routes to local when the model is local-only (`LOCAL_ONLY = {Florence models}`).
  - It times the call, computes cost from `request.usage`, appends a run-log line, and stores the JSON in the cache.
- `default_gateway(incident_id, run_id) -> SieGateway`:
  - Builds `sie_sdk.SIEClient()` for serverless when `SIE_API_KEY` is set.
  - Builds `SIEClient(os.environ.get("SIE_LOCAL_URL", "http://localhost:18080"))` for local.
  - Imports lazily.
- `sie_enabled() -> bool`: false when `VERDICT_SIE` is `off`, `0` or `false`.

Tests:
- `test_second_call_hits_cache_zero_backend_calls`
- `test_runlog_line_has_component_cost_latency`, which validates with `validate_runlog_line`
- `test_cost_from_audio_ms`
- `test_cost_from_input_tokens`
- `test_local_only_model_routes_local`
- `test_backend_error_logs_ok_false_and_raises`
- `test_missing_backend_raises_clear_error`

### Task 5: Transcription and screenshot reading

**Files:**
- Create: `evidence/human/transcribe.py`, `evidence/human/screenshot.py`.
- Test: `evidence/human/tests/test_media.py`.

**Interfaces:**
- `transcribe(gw: SieGateway, audio_path: Path, entry: dict, out_dir: Path) -> dict`:
  - Calls `extract(WHISPER, {"audio": {"data": bytes, "format": suffix}}, options={"timestamp_granularities": ["segment"]})`.
  - Writes `transcript_<stem>.json` with `{file, sha256, model, language, duration_s, text, segments: [{start_s, end_s, text}], evidence_id}`.
- `QUESTIONS = {"panel": "What service or panel is shown?", "spike_time": "When does the line spike or drop?", "value_or_error": "What value or error is shown?"}`
- `read_screenshot(gw, image_path, entry, n: int, out_dir) -> dict`:
  - Runs a DocVQA call per question (`instruction=question`, `options={"task": "<DocVQA>"}`), one `<CAPTION>` call, and one GLM-OCR call.
  - Writes `screenshot_<n>.json` with `{file, sha256, caption, ocr_text, fields: {name: {answer, confidence, confidence_method, evidence_id}}, evidence_ids}`.
- Confidence: Florence's score is hardcoded at 1.0 upstream, so it is not used.
  - `confidence_method = "ocr_agreement"`.
  - 0.9 when every answer token of 3+ characters, or every digit group, appears in the OCR text. 0.6 when some do. 0.3 when none do.
  - Empty answer gives 0.0.

Tests (with `FakeSIE` canned responses):
- `test_transcript_segments_mapped`
- `test_screenshot_fields_and_ocr_agreement`
- `test_empty_answer_zero_confidence`
- `test_ocr_failure_still_writes_fields_with_low_confidence`

### Task 6: GLiNER2 extraction path

**Files:** Modify `evidence/human/claims.py`. Test `evidence/human/tests/test_claims_gliner.py`.

**Interfaces:**
- `GLINER = "fastino/gliner2-base-v1"`
- `LABELS = ["symptom", "time reference", "scope", "suspected cause", "action taken", "service name", "metric", "value"]`
- `gliner_extract(gw: SieGateway, units: list[TextUnit]) -> list[Claim]`. Each unit is one extract call, cached.
- Mapping:
  - Each kind span (symptom, scope, suspected cause, action taken) becomes one claim, with `confidence` = span score.
  - A service comes from service-name spans in the same unit, normalized by `match_service`. Otherwise it comes from `match_service` over the unit.
  - Time comes from time-reference spans in the unit, through `timeparse.normalize`.
  - A unit with time spans and no kind spans gives one `time` claim.
  - Metric comes from the metric span, then `metric_for`. Value comes from the value span.
- Quote and offsets come from the span: the source is the unit plus the span char offsets.
- Dedupe identical `(kind, service, quote)`.

Tests:
- `test_gliner_spans_become_claims_with_offsets`
- `test_time_span_attached_to_symptom`
- `test_time_only_unit_gives_time_claim`
- `test_low_score_spans_dropped`, below 0.5

### Task 7: Telemetry readers (live, record, replay)

**Files:**
- Create: `evidence/human/telemetry.py`.
- Test: `evidence/human/tests/test_telemetry.py`.

**Interfaces:**
- `class Prom(Protocol): def range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[dict]`
  - Returns Prometheus `result` series: `[{metric, values: [[ts, "v"]...]}]`.
- `class Kube(Protocol): def get(self, kind: str, namespace: str) -> list[dict]`
  - `kind` is one of pods, replicasets, deployments, events, configmaps.
- `LiveProm(base_url=os.environ.get("VERDICT_PROM_URL", "http://127.0.0.1:9090"))` uses requests on `/api/v1/query_range`.
  - It mirrors `mcp_read.prom.PromClient.range_query` (PR #12). Swap to it once that merges.
- `LiveKube(context="kind-verdict", kubeconfig=os.environ.get("VERDICT_READER_KUBECONFIG"))`:
  - Runs `kubectl get <kind> -n <ns> -o json --show-managed-fields`. Read-only.
  - It calls `assert_kind_context`, or passes `--context kind-verdict` explicitly.
- `Recorder(inner, path)` and `Replay(path)`:
  - Stored as JSON keyed by `args_digest` of the call args.
  - `Replay` raises `KeyError` on a miss, with the args in the message.
- `load_incident(path: Path) -> dict | None`.

Tests:
- `test_record_then_replay_roundtrip`
- `test_replay_miss_names_query`
- `test_live_prom_builds_query_range_params`, with a monkeypatched `requests.get`

### Task 8: Deterministic claim checks

**Files:**
- Create: `evidence/human/checks.py`.
- Test: `evidence/human/tests/test_checks.py`, with recorded response JSON in `evidence/human/tests/data/`.

**Interfaces:**
- `CheckResult(claim_id, result: "confirmed"|"contradicted"|"unverifiable", method: str, observed: dict, reason: str, evidence_ids: list[str])`
- `check_claim(claim: Claim, ctx: CheckContext) -> CheckResult`.
- `CheckContext(prom: Prom, kube: Kube, incident: dict | None, window: tuple[datetime, datetime], ref_time: datetime, log: Callable[[str, dict, bool, str], str])`. `log(tool, args, ok, summary)` returns an evidence_id.

PromQL (verbatim from `docs/platform/metrics.md`, filtered by `service_name`):
- **Error ratio:** server spans for traced services. For untraced services, use client spans with `span_name=~"hipstershop[.]<Cart|Shipping|Ad>Service/.*"`.
- **p95:** `histogram_quantile(0.95, ...)`.
- **Restarts:** `increase(kube_pod_container_status_restarts_total{namespace="boutique",pod=~"<svc>-.*"}[2m])`.
- **Crashloop:** `kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff",pod=~"<svc>-.*"}`.

Rules, by claim kind:

| Kind | Confirmed | Contradicted | Unverifiable |
|---|---|---|---|
| symptom, by `metric`: error_rate | max ratio > 0.05 | max < 0.01 with calls > 0 | otherwise |
| symptom: latency_p95 | > 100 ms | < 50 ms | otherwise |
| symptom: restarts | restarts > 0 or crashloop | zero, with series present | otherwise |
| symptom: availability or None | any of error > 0.05, crashloop, or (svc == frontend and p95 > 100) | error < 0.01 and no crashloop, with traffic | otherwise |
| time | onset within max(precision, 600 s) of `time_start` | onset exists but differs | no onset found |
| scope | ("only X" and affected ⊆ {X}) or ("everyone/whole site/all" and frontend affected) | contradicts the above | |
| suspected_cause | a commit in `incident.recent_commits` touches `platform/manifests/boutique/<svc>.yaml` in [`window.start` − 1 h, `ref`], or a drift entry exists | neither, with both reads OK | |
| action_taken, verb restart/bounce/kill/delete | a pod of the service created in window whose `pod-template-hash` equals an RS that already had a pod before the window, or a `restartedAt` annotation in window | neither, with reads OK | other verbs |

Further rules:
- Every claim kind: no service, an unknown service, or a reader error gives `unverifiable` with the reason.
- The symptom window is the claim's [`time_start` − 5 min, `time_end` or `ref`]. When there is no time, it is the incident window.
- **time onset:** first sample above a symptom threshold for the service (or any service), and the earliest matching alert `starts_at`. Take whichever comes first.
- **scope:** "affected" means the services whose error or p95 cross a threshold in the window.
- **suspected_cause drift:** a deployment or configmap `managedFields` entry whose manager is not in `{"verdict-sync", "kube-controller-manager", "kubelet", "kube-scheduler"}` and whose `time` is in the window.
- Every query or read writes one `human.check` run-log line. Its evidence_id goes into `evidence_ids`.

Tests:
- `test_payment_down_contradicted`
- `test_checkout_crashloop_confirmed`
- `test_latency_confirmed`
- `test_unknown_service_unverifiable`
- `test_untraced_service_uses_client_spans`
- `test_time_onset_confirmed_within_tolerance`
- `test_time_onset_contradicted`
- `test_commit_confirms_suspected_cause`
- `test_drift_confirms_suspected_cause`
- `test_no_commit_no_drift_contradicts`
- `test_same_rs_replacement_confirms_restart`
- `test_rollout_pod_does_not_confirm_restart`
- `test_reader_error_marks_unverifiable`

### Task 9: Contract, pipeline, timeline, output

**Files:**
- Create: `contracts/human_evidence.schema.json`, `contracts/examples/human_evidence.example.json`, `evidence/human/pipeline.py`.
- Modify: `tests/test_contracts.py`. Add `"human_evidence"` to `EXPECTED`, a one-line addition. Anish owns that file, so log it in `docs/platform/requests.md`.
- Test: `evidence/human/tests/test_pipeline.py`.

**Interfaces:**
- `run(incident_id: str, *, runs_dir: Path | None = None, gateway: SieGateway | None = None, prom: Prom | None = None, kube: Kube | None = None, now: datetime | None = None) -> dict`
- It writes `runs/<id>/human_evidence.json` and returns the dict.
- Order of work:
  1. Load the manifest.
  2. Thread units.
  3. If SIE is on: transcripts, then segment units, then screenshot units.
  4. Extract (gliner, or rules when off).
  5. Check.
  6. Timeline.
  7. Validate.
  8. Write atomically.
- Output fields:

| Field | Value |
|---|---|
| `schema_version` | "0.1" |
| `incident_id`, `run_id`, `generated_at` | |
| `sie` | "on" \| "off" |
| `inputs` | from the manifest |
| `artifacts` | `[{file, artifact, evidence_ids}]` |
| `claims` | |
| `checks` | |
| `timeline` | `[{ts, source: human\|alert\|agent, text, evidence_id\|null, claim_id\|null}]`, sorted by ts. Alerts come from `incident.json` `starts_at`. |
| `costs` | `{component: {calls, cache_hits, cost_usd, latency_ms}}` |

- Unit timestamps:
  - Thread: the message `ts`.
  - Transcript segment: `recorded_at` + `start_s`. `recorded_at` is the end of recording when known from the manifest; otherwise the start.
  - Screenshot: `recorded_at`.

Tests:
- `test_sie_off_text_only_zero_sie_calls`
- `test_output_validates_against_schema`
- `test_timeline_merges_alerts_in_time_order`
- `test_every_claim_cites_source_file_and_position`
- `test_missing_human_dir_raises_clear_error`

### Task 10: Real fixtures for 3 train incidents plus end-to-end goldens

**Fixture capture (cluster, serial, under `scripts/with-cluster-lock`):**
- Use a local scratch worktree of `anish/faults` with main's lock code, and inject via stdin.
- Incident A (checkout config drift): the misleading "payment is down" claim. Inject with `PodCrashLooping`.
- Incident B (catalog latency): a Prometheus p95 screenshot, plus "someone changed productcatalog".
- Incident C (cart memory): "I killed the cart pod" (a real `kubectl delete pod` during the fault), plus an unverifiable "the CDN".
- For each:
  - Build a real `incident.json` with PR #12's `build_incident`.
  - Take real headless-Chrome screenshots of our Prometheus graph and the frontend.
  - Record the Prometheus and kube responses with `Recorder`.
  - Write a realistic thread with real timestamps.
  - Get a real voice note recorded by a teammate.

**Files:**
- `tests/fixtures/human/<inc-id>/{incident.json, human/{thread.jsonl, *.png, *.m4a, manifest.json}, recorded/{prom.json, kube.json}, sie_cache/, expected.human_evidence.json}`
- `tests/test_human_fixtures.py`

Tests:
- `test_fixture_matches_golden`, for each of the 3. It runs on replay readers plus the cache, with zero SIE backend calls. Confidences are compared with tolerance 0.05.
- `test_fixtures_cover_all_three_results`
- `test_fixture_second_run_zero_sie_calls`
