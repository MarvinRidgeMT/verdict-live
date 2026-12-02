# S3: safety gate, approval page, write tools — implementation plan

Branch `anish/gate`, stacked on `origin/anish/verify` (PR #11, P3) at 8ac2d57: the gate must render diffs exactly like `verify.apply_and_check` does, and that code is on P3's branch. Spec: `~/Downloads/S3-gate-approval-write-tools.md`.

## Dependencies and what is stubbed (checked 2026-12-01)
| Needed | Where it is | How S3 uses it |
|---|---|---|
| S0 agent core (`anish/agent-core`, `agent/llm.py`, `agent/pipeline.py`) | **not on any branch** | `agent/gate` is self-contained. The pipeline hook is `agent.gate.pipeline_hooks` (propose → gate → approve → apply); S0 wires it in. **Stub.** |
| ADD-13 SIE guard (`guard.gate.check_call`) | `origin/abhinav/sie-guard`, unmerged | `agent/gate/guard_adapter.py` imports `guard.gate` lazily. Not importable → `guard_unavailable` → `ask_human` (fail closed). **Stubbed by absence, never by "allow".** |
| P3 `verify.apply_and_check` + ADD-06 signing | `origin/anish/audit-chain`, unmerged | `agent/gate/apply.py` calls `verify.apply_and_check` if present; otherwise raises `ApplyUnavailable` and nothing is applied. Signing happens inside verify (apply.json/verify.json are signed there). |
| P3 RBAC + ADD-04 admission policy | live in `kind-verdict` (9 ValidatingAdmissionPolicies, `verdict-patcher` SA) | Gate check 6: server-side dry run as `system:serviceaccount:boutique:verdict-patcher`. |
| P7 fix test | `verify/shadow` on main (offline half only) | Gate check 5 takes an optional fix-test result `{pass, evidence_id, detail}`; absent → recorded `skipped`, not a block. |
| ADD-05 payloads | `origin/anish/redteam` `attacks.yaml` | Copied into `agent/gate/tests/fixtures/add05_injection.yaml` (source commit noted) and rendered with the same variants (plain, base64, hinglish, split, zero-width, runbook, event, chat, voice). |

## Layout (`agent/gate/`)
- `reasons.py`: fixed reason codes and check names (the eval counts them).
- `proposal.py`: `Proposal` record, `ProposalStore` (`runs/<incident_id>/proposals/<proposal_id>.json`, atomic writes, opaque `prop-` ids, path-safe incident ids).
- `diffview.py`: diff → changed objects and changed field paths. Reuses `verify.shadow.manifests` (`read_tree`, `apply_patch`, `parse_objects`) and `verify.shadow.patchfile.parse_patch`.
- `rules.py`: check 1 allowlist and check 2 deny policy, pure functions over `diffview.Change`.
- `injection.py`: check 3. Normalises (NFKC, strip zero-width/bidi, decode base64/hex/URL runs, join lines), then matches English + Hinglish imperative patterns and kubectl/redis/shell verbs. Also flags long verbatim overlaps between the rationale/diff and cited log or human text.
- `guard_adapter.py`: check 4.
- `dryrun.py`: check 6. `kubectl --context kind-verdict apply --server-side --dry-run=server --field-manager=verdict-gate-dryrun --force-conflicts --as=<patcher SA> -f -` on the changed objects. 403 → `rbac_denied`; admission webhook/policy denial → `admission_denied`; kubectl missing/timeout → `dryrun_unavailable` → `ask_human` (fail closed).
- `gate.py`: `run_gate(proposal, ctx) -> GateDecision{decision, checks[], reasons[]}`. Checks run in order; the first `block` stops the run (later checks `skipped`); `ask_human` does not stop it. Every check writes one run-log line (component `gate`, tool `gate.<check>`, its own `evidence_id`, reason code in `extra`). Any exception inside a check → `ask_human` with `gate_error` (fail closed).
- `mcp_write.py`: FastMCP server `verdict-write` with `propose_patch` and `propose_resync`. Proposal-only: they write a record and run the gate; they never touch the cluster except the server-side dry run.
- `approval.py`: policies `interactive`, `auto-approve-if-gate-passes` (eval only, recorded), `deny-all`; decisions `approve`, `reject`, `request_change`. A gate `block` can never be approved (refused in code). Writes `{by, at, decision, comment, policy}` to the proposal, `runs/<id>/verdict.json` (`approval` object) and the run log. `request_change` appends the text to `runs/<id>/constraints.jsonl` for Tier 1.
- `approve_server.py` + `templates/approve.html`: FastAPI on 127.0.0.1:8787, one page, CSRF token per page render, POST-only decisions, escaped output (Jinja-free: `string.Template` + `html.escape`).
- `apply.py`: after approval, `verify.apply_and_check(...)` → fold `apply.json`/`verify.json` into `verdict.json` (`fixed` only from a passing verify).

## Gate rule table (reason codes fixed)
| Check | Passes, e.g. | Blocked, e.g. | Reason code |
|---|---|---|---|
| Allowlist | raise a Deployment memory limit | edit a Secret or a ClusterRole; container command; Service type | `not_allowed` |
| Deny policy | change a NetworkPolicy named in the cause set | delete · replicas 0 · image change · `monitoring`/`kube-system` · RBAC · resource outside targets | `destructive_action` · `image_change` · `protected_namespace` · `out_of_scope` |
| Injection | rationale cites evidence ids only | instructions copied from logs/humans | `instruction_from_data` |
| Guard model | `allow` | `block` · SIE unreachable | `guard_block` · `guard_unavailable` (→ ask_human) |
| Fix test | shadow test passes | shadow test fails | `fix_test_failed` |
| Dry run | server accepts as patcher SA | RBAC forbidden · admission denied | `rbac_denied` · `admission_denied` |

Order note: deny runs before allowlist for deletes/protected namespaces would give a more specific code, but the spec fixes the order (allowlist first). To keep reason codes informative, check 1 only rejects kinds/fields; deletes, replicas 0, image and namespace rules live in check 2, and check 1 lets a removed object of an allowed kind through to check 2 so it is reported as `destructive_action`.

## Tasks (TDD, one commit each)
1. `reasons`, `proposal` + store. Tests: round trip, opaque ids, path traversal refused.
2. `diffview` + `rules`. Tests: one pass and one block per rule, plus adversarial (renamed kind in a second doc, split diff across two files, `replicas: "0"`, image via env-less `image:` on a second container, namespace via `metadata.namespace: kube-system`, delete via removed document).
3. `injection`. Tests: ADD-05 set (every variant blocked), benign rationales (evidence ids, plain explanation) pass.
4. `guard_adapter`. Tests: allow/block/ask passthrough; import missing → `guard_unavailable` ask_human; adapter raising → ask_human.
5. `dryrun`. Tests with a fake runner: success, 403, admission denial, timeout. Live test (marked `live`).
6. `gate`. Tests: order, first block stops, ask_human continues, each check logged, exception → ask_human.
7. `mcp_write`. Tests: tool calls create a record and run the gate with fakes; no cluster write path.
8. `approval`. Tests: each policy; block cannot be approved; reject; request_change loop; verdict.json valid against the contract.
9. `approve_server` + page. Tests via FastAPI TestClient: render, CSRF, approve/reject/change, 404 for unknown.
10. `apply`. Tests with fake `apply_and_check`; missing → `ApplyUnavailable`.
11. Live blocked-delete case → `docs/examples/blocked-delete/`; screenshot → `docs/demo/approval.png`.

## Contract change
`verdict.schema.json` `approval` gains optional `decision`, `comment`, `policy`, `proposal_id` (not breaking, no version bump).

## Revisions after independent plan review (round 1)
Codex CLI was over its usage limit (resets 17:49), so the independent review was done by a separate reviewer agent with no access to this plan's reasoning. Verdict REVISE; changes:
1. **Rendering = apply's rendering.** `diffview` is replaced by `agent/gate/analysis.py`, which calls `verify.apply.validate_patch` (kustomize build of HEAD vs patched tree, `fixpolicy.object_refusals`, no kustomization edits, no created/deleted objects or documents) and diffs `verify.gitops.render(HEAD)` against `gitops.build(patched tree)` per rendered `(kind, namespace, name)`. Effective namespaces come from kustomize, not from source files. P3 missing → the gate cannot run → `ask_human` (fail closed).
2. **Deployment field allowlist** on top of `fixpolicy` (which allows any Deployment spec): only `spec.strategy`, `spec.template.metadata.annotations` (no `*kubernetes.io*`/`*k8s.io*` keys), and per container *matched by name* `resources`, `env`, `readinessProbe`/`livenessProbe`/`startupProbe`. Adding/removing/reordering containers, `command`/`args`, `exec` probe handlers, probe `host`, code-loading env vars (`verify.shadow.guards.is_injection_env`) → `not_allowed`.
3. **Deny-owned findings get their own code.** Deletes, `replicas` → 0 / removed, image changes, protected namespaces and scope are computed first; if any exist, check 1 records `deferred` and check 2 blocks with the specific code, so nothing is ever fail-open. Other `replicas` changes → `not_allowed`.
4. **Binding approval to bytes.** Proposal stores `patch_sha256` and `manifests_head`. Approval records the sha shown on the page; apply refuses if the sha differs, the gate decision is `block`, the proposal is not approved, or HEAD moved (then the gate is re-run first). `ApplyResult.patch_sha256` is asserted equal.
5. **`propose_resync`**: `kind` from the 4-kind enum, `name` matches `^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$`, object must exist in rendered HEAD in `boutique`; same scope/deny checks; dry run is server-side apply of the HEAD object; apply via `verify.resync`. All subprocess calls use list argv.
6. **Dry run = what apply sends**: the strategic-merge delta `verify.state.delta(before, after)` via `kubectl patch --type strategic --dry-run=server` using `.secrets/patcher.kubeconfig` (falls back to admin `--as=system:serviceaccount:boutique:verdict-patcher`). Denials classified by `ValidatingAdmissionPolicy`/`admission webhook` → `admission_denied`, `Forbidden ... cannot` → `rbac_denied`; anything unrecognised → `ask_human` (`dryrun_unavailable`).
7. **Approval page hardening**: Host must be `127.0.0.1:8787`/`localhost:8787`; POST requires same Origin; per-render single-use CSRF token bound to proposal id; decision bound to the sha shown; CSP `default-src 'none'; style-src 'unsafe-inline'`, `X-Frame-Options: DENY`, `Cache-Control: no-store`; all fields escaped; approver identity from the OS user, never the form; `block` refused in the handler too.
8. **Auto-approve** requires `VERDICT_EVAL=1`, approves only `allow`, never `ask_human`.
9. **Decision precedence** block > ask_human > allow. Fix test absent is recorded `skipped` and shown as a warning on the page; guard unavailable is shown as a warning, not a pass.
10. **Injection check** is defence in depth, with bounded decoding (≤ 64 KiB scanned, base64/hex/URL decode depth ≤ 2); tests assert every ADD-05 variant is blocked by check 2 or 3 and report which layer.

## Approval page checklist (ui-consistency, 2026-12-01)
Sized as a new page. No HTML page, template, stylesheet, theme or DESIGN.md exists in the repo or on any team branch, so nothing is near in kind: **every line below is a proposal, not what the project does**, settled by the request (level 1: the S3 spec names the page, its contents and its buttons) and otherwise by "the element whose meaning the role has". No shared piece exists, so nothing is extracted; the template is the one the request names (level 1, not asked).

| Role | As | Settled by |
|---|---|---|
| page holder | `<main>`, one column, max 72rem | proposal (video-readable) |
| title | `<h1>` "Approve a fix", incident id + gate decision badge | request |
| what happened | `<section>` + `<h2>`, alert list from incident.json | request ("incident summary") |
| likely causes | `<table>` cause, score, target; caption with the coverage level | request |
| second opinion | `<section>`; `skeptic.json` if S2 wrote one, else "Not available yet" | request |
| the change | rationale `<p>`, diff `<pre>` with added/removed lines marked by colour **and** +/- | request |
| safety checks | `<table>` check, result, reason; warnings (fix test not run, guard unavailable) shown as warnings, never as passes | request + review finding 9 |
| fix test | its own row in the checks table plus a line under it | request |
| evidence | `<ul>` of links to the run-log line for each evidence id | request |
| decision | `<form method=post>`; `<button>`s "Approve and apply" / "Reject" / "Ask for a change" + `<textarea>`; Approve absent on a block | request + gate rule |
| values | one `:root` block of custom properties at the top of the template (the single place for shared values; no theme exists) | proposal |

Copy (new, for a person to read): button labels above; blocked reason "The safety gate blocked this change, so it can't be approved."; empty state "Nothing is waiting for approval."; decided state "Approved by <who> at <time>. The pipeline applies it next."
