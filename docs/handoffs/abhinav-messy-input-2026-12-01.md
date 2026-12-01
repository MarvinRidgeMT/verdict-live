# Handoff: ADD-01 messy human input lane (abhinav/messy-input, 2026-12-01)

Plan: `docs/plans/abhinav-messy-input.md`. Spec: `~/Downloads/01-messy-input-lane.md`.

## Done: Tasks 1–9, offline, 129 tests green, ruff clean, 10 commits

| Module | What it does |
|---|---|
| `evidence/human/attach.py` | Attaches files and writes `manifest.json` with SHA-256 hashes. CLI: `python -m evidence.human attach/run`. Make targets: `human-attach`, `human-evidence`, `human-evidence-nosie`, `sie-local`. |
| `timeparse.py` | Rules-based time normalization, including Hinglish ("2 baje se", "10 minute pehle"). |
| `services.py`, `claims.py` | Claim model with stable `cl-` ids, `said_at` and exact char offsets. The rules extractor serves `VERDICT_SIE=off`. GLiNER2 runs in SIE labels mode, with a rules fallback per text unit. |
| `sie.py` | Gateway: content-hash cache, one run-log line per call (`sie.*`), cost from `request.usage` times the list prices. Price sources are URLs in the comments, checked 2026-12-01. |
| `transcribe.py`, `screenshot.py` | Whisper segments. Florence-2 DocVQA and caption run on the local server; GLM-OCR runs on Serverless. |
| `telemetry.py` | Live Prometheus and kubectl readers (read-only, pinned to `kind-verdict`), plus Recorder and Replay. |
| `checks.py` | Deterministic checks: symptom, time onset, scope, suspected cause (commits + `managedFields` drift) and action (same-ReplicaSet pod replacement or the `restartedAt` annotation). Every read writes a `human.check` run-log line. |
| `pipeline.py` | Writes `human_evidence.json`, validated against `contracts/human_evidence.schema.json` (DRAFT v0.1), with a timeline merged with the alerts. |

## SIE facts (sie-sdk 0.11.5)

- Every call goes through `SIEClient.extract`.
- Florence-2 is local only. Local image: `ghcr.io/superlinked/sie-server:v0.11.5-cpu-default` on port 18080.
- Florence confidence is hardcoded at 1.0 upstream. We use OCR agreement instead.
- GLiNER2 schema mode drops scores and spans, so we use labels mode.
- The SIE source clone is in the session scratchpad and is not kept.

## Not done

1. **Task 10: real fixtures for 3 train incidents.** Fault variants chosen: `env-checkout-payment-addr`, `lat-catalog-delay`, `oom-cart-fast`.
   - A scratch worktree exists at `<scratchpad>/capture` on the local branch `abhinav/capture-scratch`. It is `anish/faults` plus main's lock and `platform/`, plus the lock fix from the `verify-e2e-scratch` `faults/platform.py`. **Never push it.**
   - Per incident, under `scripts/with-cluster-lock`:
     1. Inject via stdin.
     2. Wait for the alerts.
     3. Take headless-Chrome screenshots of the Prometheus 3.16 `/query` graph.
     4. A teammate records a voice note live, during the fault.
     5. For incident C, `kubectl delete pod` the serving cart pod.
     6. Record kube with `Recorder(LiveKube())`. Kube is current state only, so it must be captured during the fault.
     7. Build `incident.json` with PR #12's `build_incident`.
     8. `faults clear`.
   - Afterwards: record Prometheus with `Recorder(LiveProm())` (history persists), run the pipeline, then commit the goldens and `sie_cache`.
2. **Needs the user:** the voice notes, the `SIE_API_KEY` in the shell environment, and an OK to pull and run the local SIE image (RAM budget is about 8 GB, shared with kind).
3. `contracts/examples/human_evidence.example.json` (from a fixture), plus `"human_evidence"` in `EXPECTED` in `tests/test_contracts.py` (Anish's file: note it in `docs/platform/requests.md`).
4. Reviews: the python-reviewer was stopped early because the usage limit was reached. Run `superpowers:requesting-code-review` and then `codex-review:code`.
5. Push, open a PR into `main`, and send a note to Sid and Anish about the DRAFT contract.
