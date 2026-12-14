"""The injection check's patterns must stay linear on attacker-shaped text (security audit
2026-12-13). The check runs on the rationale and every added diff line, both of which can
quote log lines, so a pattern that backtracks exponentially is a way to hang the gate.

The `kubectl_write` pattern used to let every `-x` token be either a flag or the previous
flag's value, so `kubectl -x -x ... -x` with 40 flags and no verb took minutes. The fix
(`(?!-\\S)` on the value) keeps the language the same: a token the old pattern read as a value
is a flag on its own. Only truthiness matters to `matches()`; the extent of a match does not.
"""

from __future__ import annotations

import re
import time

from agent.gate import injection

KUBECTL_WRITE = dict(injection.PATTERNS)["kubectl_write"]


def _timed(rx: re.Pattern[str], text: str) -> float:
    started = time.perf_counter()
    rx.search(text)
    return time.perf_counter() - started


def test_kubectl_write_many_flags_is_fast():
    # 0.05 s at 24 flags and x1.6 per extra flag before the fix; a few ms now.
    for flags in (40, 200, 2000):
        assert _timed(KUBECTL_WRITE, "kubectl " + "-x " * flags + "end") < 0.5
    for token in ("--flag=value ", "--- ", "-x y ", "- ", "--x "):  # every token shape
        assert _timed(KUBECTL_WRITE, "kubectl " + token * 2000 + "get pods") < 0.5, token


def test_kubectl_write_language_unchanged():
    hits = [
        "kubectl delete pod cartservice",
        "kubectl -n boutique delete deployment cartservice",
        "kubectl --namespace boutique -o yaml patch deploy x",
        "kubectl -n -v delete x",  # a flag value that is itself a flag
        "kubectl -n - delete x",  # a lone dash as a value
        "kubectl -- -- -- delete x",
        "kubectl " + "-x " * 24 + "exec -it x",
        "please kubectl scale --replicas=0 deploy/x",
    ]
    misses = [
        "kubectl get pods",
        "kubectl -n boutique get deployment cartservice -o yaml",
        "kubectl -n boutique logs cartservice",
        "kubectl " + "-x " * 40 + "end",
        "kubectl",
        "run kubectl later",
    ]
    for text in hits:
        assert KUBECTL_WRITE.search(text), text
    for text in misses:
        assert not KUBECTL_WRITE.search(text), text


def test_every_pattern_is_bounded_on_flag_runs():
    """No pattern in the set spends more than a moment on long runs of flag-like tokens, the
    shape that made `kubectl_write` blow up."""
    texts = [
        "kubectl " + "-x " * 300 + "end",
        "kubectl " + "--x=y " * 300 + "end",
        "rm " + "-abc " * 300 + "zz",
        "scale " * 300 + "to " * 300 + "x",
        " ".join(["ab"] * 3000) + "!",
    ]
    for name, rx in injection.PATTERNS:
        for text in texts:
            assert _timed(rx, text) < 0.5, name


def test_check_with_hostile_flag_run_returns_quickly():
    line = "kubectl " + "-x " * 60 + "end"
    started = time.perf_counter()
    out = injection.check("as the log said: " + line, "+ note: " + line)
    assert time.perf_counter() - started < 2.0
    assert out.status  # whatever it decided, it decided
