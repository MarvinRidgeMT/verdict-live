"""PreToolUse hook for the baseline's Bash tool on the claude_code route.

Claude Code runs this before every Bash call (configured through `--settings`). The command
must be a single `kubectl ...` invocation that passes the same guard as the API route's
kubectl tool (`tools.refusal_reason`): no shell syntax, no local files, no switching identity
or cluster. Exit 0 lets it run; exit 2 refuses it and the reason goes back to the model.
Anything else (delete, create, exec...) still reaches the API server, where RBAC decides and
the audit log records it, exactly as on the API route.
"""

from __future__ import annotations

import json
import shlex
import sys

from verdict_eval.baseline.tools import refusal_reason

# Unquoted shell operators come out of shlex(punctuation_chars=True) as their own tokens.
_OPERATOR_CHARS = set(";&|<>()")
# `$` too: a bare `$VAR` would expand the process environment (which holds the OAuth token)
# into kubectl's arguments and from there into the audit log and the model's context.
_ANYWHERE = ("$", "`", "\n", "\r")


def check(command: str) -> str | None:
    """Why this Bash command is refused, or None if it may run."""
    if any(s in command for s in _ANYWHERE):
        return "no shell: `$`, substitution and multi-line commands are not available"
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        argv = list(lexer)
    except ValueError as exc:
        return f"cannot parse the command ({exc})"
    if not argv or argv[0] != "kubectl":
        return "only `kubectl ...` commands are available"
    if any(tok and set(tok) <= _OPERATOR_CHARS for tok in argv):
        return "no shell: pipes, redirection, `;` and `&&` are not available"
    return refusal_reason(argv[1:])


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("refused: unreadable hook input", file=sys.stderr)
        return 2
    command = str((event.get("tool_input") or {}).get("command", ""))
    reason = check(command)
    if reason:
        print(f"refused: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
