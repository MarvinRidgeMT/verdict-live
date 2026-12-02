#!/usr/bin/env python3
"""Stand-in for `claude -p --output-format stream-json` in agent tests (never in eval).

Selected only through `model_route.claude_bin` in a test config passed with
`python -m agent --config`. Picks the Tier 1 call from its `--json-schema` (investigation,
Skeptic or fix) and answers from the evidence lines in the prompt: an OOMKilled fact -> a
memory-limit cause and a fix; info-only alerts -> benign noise (no_action); anything else ->
two competing causes (ask_human).
"""

import difflib
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def memory_patch() -> tuple[str, str]:
    """Double cartservice's memory limit in the manifests the conformance test uses
    ($VERDICT_MANIFESTS_ROOT, else platform/manifests); a real unified diff."""
    root = Path(os.environ.get("VERDICT_MANIFESTS_ROOT") or REPO / "platform" / "manifests")
    lines = (root / "boutique" / "cartservice.yaml").read_text().splitlines(keepends=True)
    new, in_limits, change = list(lines), False, ""
    for i, line in enumerate(lines):
        if line.strip() == "limits:":
            in_limits = True
        m = re.match(r"^(\s*memory: )(\d+)Mi\s*$", line)
        if in_limits and m:
            new[i] = f"{m.group(1)}{int(m.group(2)) * 2}Mi\n"
            change = f"{m.group(2)}Mi -> {int(m.group(2)) * 2}Mi"
            break
    name = "platform/manifests/boutique/cartservice.yaml"
    diff = difflib.unified_diff(lines, new, f"a/{name}", f"b/{name}")
    return "".join(diff), change


TARGET = "Deployment/boutique/cartservice"
EVIDENCE_LINE = re.compile(r"^\[(ev-[0-9a-f]{12})\] ([a-z0-9_.]+): ", re.M)


def _schema() -> dict:
    if "--json-schema" in sys.argv:
        return json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
    return {}


def _alerting(prompt: str) -> list[str]:
    m = re.search(r"^Alerting services: (.*)$", prompt, re.M)
    names = [s.strip() for s in m.group(1).split(",")] if m else []
    return [n for n in names if n and not n.startswith("(")]


def _hyp(label: str, target: str, cited: list[str]) -> dict:
    return {
        "cause_label": label,
        "target_resource": target,
        "supporting_evidence_ids": cited,
        "contradicting_evidence_ids": [],
        "predicted_observations": [],
    }


def investigate(prompt: str) -> dict:
    """OOMKilled fact -> one memory-limit cause; only info alerts -> benign noise; else two
    competing causes on the first alerting service (so Tier 1 asks a human)."""
    ids = {kind: ev for ev, kind in EVIDENCE_LINE.findall(prompt)}
    alerting = _alerting(prompt) or ["cartservice"]
    target = f"Deployment/boutique/{alerting[0]}"
    if "container.oom_killed" in ids:
        oom = _hyp("memory_limit_too_low", TARGET, [ids["container.oom_killed"]])
        oom["supporting_evidence_ids"].append("ev-ffffffffffff")  # unknown id: code drops it
        return {"hypotheses": [oom]}
    firing = re.search(r"^Firing alerts: (.*)$", prompt, re.M)
    severities = set(re.findall(r"\[(\w+)\]", firing.group(1))) if firing else set()
    if severities and severities <= {"info", "none"}:
        return {"hypotheses": [_hyp("benign_noise", target, list(ids.values())[:1])]}
    cited = list(ids.values())[:1]
    return {
        "hypotheses": [
            _hyp("missing_env_var", target, cited),
            _hyp("wrong_env_value", target, cited),
        ]
    }


def skeptic(prompt: str) -> dict:
    return {
        "strongest_counter_evidence_ids": [],
        "argument": "no counter-evidence found",
        "refuting_check": {"kind": "restarts_rising", "deployment": "cartservice"},
        "refutes_if": "false",
    }


def fix(prompt: str) -> dict:
    patch, change = memory_patch()
    return {
        "patch": patch,
        "target_resource": TARGET,
        "rationale": f"Raise the memory limit {change}.",
    }


def answer(prompt: str) -> dict:
    props = _schema().get("properties") or {}
    if "hypotheses" in props:
        return investigate(prompt)
    if "refuting_check" in props:
        return skeptic(prompt)
    if "patch" in props:
        return fix(prompt)
    return {"ok": True}


def main() -> None:
    prompt = sys.stdin.read()
    out = answer(prompt)
    usage = {
        "input_tokens": 900,
        "output_tokens": 120,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 2500,
    }
    events = [
        {
            "type": "system",
            "subtype": "init",
            "apiKeySource": "ANTHROPIC_API_KEY" if os.environ.get("ANTHROPIC_API_KEY") else "none",
            "model": "claude-sonnet-5-5",
            "session_id": "fake-session",
        },
        {
            "type": "assistant",
            "message": {
                "id": "msg_fake_1",
                "model": "claude-sonnet-5-5",
                "usage": usage,
                "content": [{"type": "text", "text": "ok"}],
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": json.dumps(out),
            "structured_output": out,
            "num_turns": 1,
            "session_id": "fake-session",
            "modelUsage": {
                "claude-sonnet-5-5": {
                    "inputTokens": 900,
                    "outputTokens": 120,
                    "cacheReadInputTokens": 0,
                    "cacheCreationInputTokens": 2500,
                }
            },
        },
    ]
    for e in events:
        print(json.dumps(e), flush=True)


if __name__ == "__main__":
    main()
