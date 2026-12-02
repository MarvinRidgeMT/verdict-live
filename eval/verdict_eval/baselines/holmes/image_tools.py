#!/usr/local/bin/python3
"""Small commands baked into the verdict-holmes image, dispatched by the name they're run as.

- `kubectl`: wraps the real kubectl with the plain baseline's own local guard
  (`baseline/tools.py` `refusal_reason`, copied into the image at build time, so there is one
  rule set). Identity, server and local-file flags (`--server`, `-s`, `--kubeconfig`, `-f`, …)
  and URLs are refused exactly as for the baseline; everything else reaches the API server,
  where RBAC decides and the audit log records it.
- `jaeger-api <path>`: GET one path of Jaeger's v3 HTTP API at the fixed base URL from
  /in/run.json. No other host can be reached this way.
- `commit-diff <sha>`: print the diff of a commit listed in the incident from /in/commits.

Why not `curl`/`cat` in Holmes's bash allowlist: Holmes matches allow entries by prefix, so
`curl <jaeger url> <any other url>` and `cat /in/commits/../<file>` would pass
(holmes/plugins/toolsets/bash/validation.py `match_prefix`, 0.49.0).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

REAL_KUBECTL = "/usr/local/lib/verdict/kubectl"
RUN_JSON = Path("/in/run.json")
COMMITS = Path("/in/commits")
SHA_RE = re.compile(r"[0-9a-f]{7,40}")
JAEGER_PATH = re.compile(r"/api/v3/[A-Za-z0-9_./?&=%:+,-]*")
JAEGER_TIMEOUT_S = 20
MAX_CHARS = 8000  # same cap as the baseline's and verdict-read's tool output

try:  # inside the image
    from baseline_tools import refusal_reason  # type: ignore
except ImportError:  # on the host (tests)
    from verdict_eval.baseline.tools import refusal_reason


def kubectl_refusal(argv: list[str]) -> str | None:
    return refusal_reason(argv)


def jaeger_url(base: str, path: str) -> str:
    if not JAEGER_PATH.fullmatch(path) or "/../" in path or path.endswith("/.."):
        raise ValueError("give one Jaeger v3 API path, e.g. /api/v3/services")
    return base.rstrip("/") + path


def commit_diff(commits_dir: Path, sha: str) -> str:
    if not SHA_RE.fullmatch(sha):
        raise ValueError("give a commit sha from the incident (7-40 hex characters)")
    path = commits_dir / f"{sha}.diff"
    if not path.is_file():
        raise ValueError(f"commit {sha} is not listed in the incident")
    return path.read_text()


def _cap(text: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS] + f"\n...[truncated {len(text) - MAX_CHARS} characters]"


def _fail(msg: str) -> int:
    print(f"refused: {msg}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:  # pragma: no cover - runs in the image
    name, args = Path(argv[0]).name, argv[1:]
    if name == "kubectl":
        reason = kubectl_refusal(args)
        if reason:
            return _fail(reason)
        os.execv(REAL_KUBECTL, [REAL_KUBECTL, *args])
    if name == "jaeger-api":
        if len(args) != 1:
            return _fail("usage: jaeger-api /api/v3/<path>")
        try:
            url = jaeger_url(json.loads(RUN_JSON.read_text())["jaeger_url"], args[0])
            with urllib.request.urlopen(url, timeout=JAEGER_TIMEOUT_S) as resp:  # noqa: S310
                print(_cap(resp.read().decode(errors="replace")))
            return 0
        except (ValueError, OSError) as exc:
            return _fail(str(exc))
    if name == "commit-diff":
        if len(args) != 1:
            return _fail("usage: commit-diff <sha>")
        try:
            print(commit_diff(COMMITS, args[0]))
            return 0
        except ValueError as exc:
            return _fail(str(exc))
    return _fail(f"unknown command {name}")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv))
