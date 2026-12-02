#!/usr/bin/env python3
"""Stand-in for `claude -p --output-format stream-json` in agent tests (never in eval).

Selected only through `model_route.claude_bin` in a test config passed with
`python -m agent --config`. Reads the Tier 1 prompt on stdin and answers from its FACTS:
an OOMKilled fact -> a memory-limit cause and a fix; no container fact and only
info-severity alerts -> no_action; anything else -> a cause set without a fix.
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


TARGET = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}


def answer(prompt: str) -> dict:
    facts = json.loads(prompt.split("FACTS\n", 1)[1]) if "FACTS\n" in prompt else []
    ids = {f["kind"]: f["evidence_id"] for f in facts}
    incident = json.loads(prompt.split("INCIDENT\n", 1)[1].split("\n\nFACTS", 1)[0])
    severities = {a["severity"] for a in incident.get("alerts", [])}
    if "container.oom_killed" in ids:
        cited = [ids["container.oom_killed"]]
        patch, change = memory_patch()
        return {
            "cause_set": [
                {
                    "cause_label": "memory_limit_too_low",
                    "target": TARGET,
                    "score": 0.86,
                    "evidence_ids": cited,
                },
                {
                    "cause_label": "cpu_limit_too_low",
                    "target": TARGET,
                    "score": 0.09,
                    "evidence_ids": cited + ["ev-ffffffffffff"],
                },  # unknown id: code must drop it
            ],
            "proposal": {
                "diff": patch,
                "rationale": f"Raise the memory limit {change}.",
                "cause_label": "memory_limit_too_low",
                "target": TARGET,
                "verify_contract": "oom",
            },
            "no_action": False,
        }
    if severities <= {"info", "none"}:
        return {"cause_set": [], "proposal": None, "no_action": True}
    return {
        "cause_set": [
            {
                "cause_label": "missing_env_var",
                "target": TARGET,
                "score": 0.55,
                "evidence_ids": list(ids.values())[:1],
            }
        ],
        "proposal": None,
        "no_action": False,
    }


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
