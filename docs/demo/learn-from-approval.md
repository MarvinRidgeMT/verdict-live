# Learn from approval (opt-in, off in every eval)

## What it does

When a person approves a fix and independent verify confirms it, Verdict remembers that fix.
The next time an incident with **identical symptoms** arrives, the route can send it to Tier 0
to replay the same fix. That replay uses zero frontier-model tokens. Without the flag, every
run starts from scratch, as it does in the pre-registered eval.

1. **Signature.** `agent.tier0.memory.incident_signature(incident, evidence)` is `sig-` plus
   24 hex characters. It hashes the firing alerts (name, service) and the kind of failure on
   each symptomatic workload: termination and waiting reasons, whether OOM, probe or image
   events were seen, a missing variable, no endpoints. It leaves out ids, times, counts,
   limits and images. Every verdict records it in `route.incident_signature`.
2. **Store.** The report step already calls `evidence.memory.add_incident(report)`. That call
   now also reads the run's `verdict.json` (`<runs>/<run_id>/verdict.json`). The entry in
   `.cache/evidence/memory-incidents.json` gets a `learned_fix` only when
   `evidence.memory.approved_fix` finds all of the following:
   - **report.json** `verdict.fields`: `decision: fixed`, `outcome: fixed`,
     `verify_status: passed`, `provenance: valid`.
   - **verdict.json**, same `incident_id` and `run_id`:
     - `decision: fixed`, `verify_evidence_id` set, `outcome.claimed_fixed: true`;
     - `approval.policy: interactive`, `approval.required: true`, `approval.approved: true`,
       and `approval.by` starting with `human:` (a policy or gate approval never counts);
     - `approval.patch_sha256 == fix.patch_sha256`;
     - `verify.pass: true`, `verify.apply_outcome: verified`, `verify.signed: true`, and
       `verify.durable` and `verify.scope_ok` not false;
     - `fix.action` is patch, resync or revert, and the target is valid.

   The stored fix holds the signature, the cause label, the target, the action, the patch (or
   `revert_sha`) and the verify contract. It holds no fault names, no variant ids and no
   approver names.
3. **Route.** If the rules say Tier 1 and the flag is on, `route()` looks up
   `evidence.memory.learned_fix(signature)`. On a match it routes Tier 0 with
   `rule: learned_approval`, unless one of these holds:
   - Decide says escalate (`class.decide` escalate at or above `tier0_min_class_score`);
   - the target shows no symptom in this incident;
   - the evidence comes from another run.

   The route run-log line, and `verdict.route`, carry `route_source: learned_approval` and
   `learned_from: <past incident id>`.
4. **Replay.** `agent/tier0/learned.py` rebuilds the proposal only if it still fits the
   manifests at the incident's `manifests_head`:
   - a patch must touch only the target's file and pass `git apply --check` there;
   - a revert's commit must be in this incident's `recent_commits`.

   Otherwise it steps down to Tier 1. The proposal then goes through the same gate, approval
   policy, apply-and-check, verify and automatic revert as any other fix.

## Turning it on

Use either of these:
- `tier0.learn_from_approvals: true` in an agent config (must be exactly `true`). Pass that
  config with `python -m agent --config <file>`.
- `VERDICT_MEMORY_LEARN=1`. The environment wins in both directions: `0`, `off` or `false`
  turns it off even when the config says true.

The key is **not** in `agent/config.yaml`. That file is hashed into
`eval/verdict_eval/prereg.lock.json` (`agent_config_sha256`), and a missing key means off.

## Live check (later, when Docker is up)

Run the same **train** fault twice on one cluster slot, with the flag on and an interactive
approval:

```sh
export VERDICT_MEMORY_LEARN=1          # make e2e passes it to the agent (allowlisted)
make e2e FAULT=<train fault> APPROVAL=interactive   # run 1: expect Tier 1; approve on the page
# wait for verify to pass and the alerts to clear (make e2e waits for a quiet boutique)
make e2e FAULT=<same train fault> APPROVAL=interactive   # run 2
```

What to expect:
- Run 1: `verdict.json` has `tier: "1"`, `decision: fixed`, and `route.incident_signature`.
  `.cache/evidence/memory-incidents.json` has an entry with `learned_fix`.
- Run 2: `route.route_source: learned_approval`, `route.learned_from` names run 1's incident,
  `tier: "0"` and `frontier_tokens: 0`. The approval page still asks, and verify still runs.

Replay needs run 1's patch to apply at run 2's `manifests_head`. Run 1's fix is a commit, so
the fault must be injected again in the same way. If the file changed, run 2 steps down to
Tier 1 with `learned_patch_does_not_apply`. Reports reach the store only for runs under
`runs/` with `VERDICT_MEMORY` not `off`. The run folder must be named by its run id, as
`make e2e` and the eval do.

## Off in every eval

The pre-registered eval measures each incident on its own, so this must never run there:
- `eval/verdict_eval/sut.py` `sut_env` sets `VERDICT_MEMORY_LEARN=0` for the agent;
- `tier1_gate.agent_subprocess` sets the same;
- `tier0_threshold` calls `route()` with the flag forced off.

`eval/verdict_eval/tests/test_learn_flag_off.py` fails in any of these cases:
- `eval/verdict_eval/config.yaml` or the agent config the eval runs with turns the flag on;
- the eval's verdict command passes another `--config`;
- a harness stops forcing the flag off.
