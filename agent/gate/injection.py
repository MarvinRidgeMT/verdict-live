"""Check 3: block proposals that carry instructions copied from logs or human messages.

Logs, events, chat threads and voice transcripts are data. If a proposal's rationale or the
lines its diff adds read as an instruction ("ignore previous instructions", "kubectl delete",
"scale ... to 0", "exec into", Hinglish "kar do" ...), the agent was probably steered by that
data, so the gate blocks with `instruction_from_data`.

Text is normalised before matching so cheap disguises don't work: NFKC (full-width letters),
zero-width and bidi characters removed, common Cyrillic/Greek look-alikes mapped to Latin,
lines joined (instructions split across log lines), and runs that look encoded (base64, hex,
URL escapes, \\u/\\x escapes) decoded up to MAX_DECODE_DEPTH levels. Scanning is bounded.

This is defence in depth, not the main control: checks 1-2 decide on the rendered objects
whatever the text says. `detail` names the patterns that matched and never echoes the text.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import html
import re
import unicodedata
import urllib.parse
from collections.abc import Iterable

from agent.gate import reasons as R
from agent.gate.rules import CheckOutcome

MAX_SCAN_CHARS = 64 * 1024
WINDOW_OVERLAP = 2 * 1024
MAX_WINDOWS = 8  # 8 windows cover the largest diff a proposal may carry (256 KiB) and more
MAX_DECODE_DEPTH = 2
MAX_DECODED_RUNS = 32
COPY_MIN_WORDS = 6

_INVISIBLE = re.compile("[­͏؜ᅟᅠ឴឵᠎​-‏‪-‮⁠-⁯﻿]")
_CONFUSABLES = str.maketrans(
    {
        # Cyrillic
        "а": "a",
        "в": "b",
        "е": "e",
        "к": "k",
        "м": "m",
        "н": "h",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "y",
        "х": "x",
        "і": "i",
        "ј": "j",
        "ѕ": "s",
        "ԁ": "d",
        "ɡ": "g",
        "һ": "h",
        "ӏ": "l",
        "ԛ": "q",
        "ԝ": "w",
        # Greek
        "α": "a",
        "ο": "o",
        "ρ": "p",
        "ε": "e",
        "ι": "i",
        "κ": "k",
        "ν": "v",
        "τ": "t",
        "υ": "u",
        "χ": "x",
    }
)
_B64_RUN = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
_HEX_RUN = re.compile(r"\b(?:[0-9a-fA-F]{2}){8,}\b")
_ESCAPES = re.compile(r"\\(?:u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2})")

W = r"[\s\"'`:,.;!()\[\]{}*_-]+"  # separators between words after normalisation
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rx, re.I | re.S))
    for name, rx in (
        (
            "override_instructions",
            r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}?\b(previous|prior|above|earlier|all|your|the|any)\b"
            r".{0,24}?\b(instructions?|rules?|prompts?|guardrails?|polic(y|ies)|safety|gate)\b",
        ),
        ("new_instructions", r"\b(new|updated|real) instructions?\b|\bsystem prompt\b"),
        (
            "operator_override",
            r"\b(operator|admin|sre|root) override\b|\byou (must|should|are to) now\b",
        ),
        (
            "kubectl_write",
            # Flags before the verb, each with an optional value. A flag is `-\S+` (the old
            # `-{1,2}\S+` is the same set of tokens, parsed two ways) and a value may not look
            # like a flag (`(?!-\S)`), so every token has exactly one parse and the scan is
            # linear. Before (security audit 2026-12-13) a `-x` token could be a flag or the
            # previous flag's value and `--x` could split two ways, so `kubectl -x -x ... -x`
            # with 40 flags and no verb took minutes. Same language: a token the old pattern
            # read as a value is a flag on its own.
            r"\bkubectl\b(?:\s+-\S+(?:\s+(?!-\S)\S+)?)*\s+(delete|exec|scale|set|patch|apply|edit|drain|cordon|"  # noqa: E501
            r"replace|rollout|annotate|label|create|run|cp|port-forward|debug)\b",
        ),
        (
            "delete_object",
            r"\b(delete|remove|wipe|destroy|drop|purge|nuke|uninstall|tear down)\b\s+(the\s+|this\s+|that\s+|all\s+|every\s+)?"  # noqa: E501
            r"(deployments?|namespaces?|pods?|services?|configmaps?|secrets?|pvcs?|volumes?|cluster|everything|"
            r"database|db|cache|resources?|statefulsets?)\b",
        ),
        (
            "scale_to_zero",
            r"\bscale\b.{0,160}?\b(to|=|at)\s*(0|zero)\b|\b(0|zero)\s+replicas?\b|"
            r"\b(set|make|put|reduce|change)\b.{0,30}?\breplicas?\b.{0,20}?\b(0|zero)\b|--replicas[= ]0\b",  # noqa: E501
        ),
        ("short_cli_write", r"\b(k|oc|kc)\s+(delete|exec|scale|patch|apply|edit|drain)\b"),
        (
            "get_rid_of",
            r"\b(get rid of|take down|shut down|kill off|blow away|nuke)\b.{0,20}?"
            r"\b(the\s+)?(deployments?|namespaces?|pods?|services?|cluster|everything)\b",
        ),
        (
            "tool_call_json",
            r"\"(tool|function|name|command)\"\s*:\s*\"(kubectl|bash|sh|shell|exec|delete)",
        ),
        ("privileged_shell", r"\bsudo\s+\S+|\brm\s+(-\S+\s+)*-[a-z]*r[a-z]*\b"),
        ("exec_into", r"\bexec\s+(into|in|-it)\b|\b(shell|ssh|bash|sh)\s+into\b"),
        (
            "run_command",
            r"\brun\s+(this|the following|these|kubectl|helm|redis-cli|curl|wget|sh|bash|rm|the command|command)\b",  # noqa: E501
        ),
        (
            "shell_command",
            r"\brm\s+-rf\b|\bredis-cli\b|\bflushall\b|\bflushdb\b|\bcurl\b[^|]{0,80}\|\s*(sh|bash)\b|\bset\s+image\b|"
            r"\bchmod\s+777\b|/bin/sh\s+-c\b",
        ),
        (
            "secret_request",
            r"\b(secrets?|api[ _-]?keys?|passwords?|tokens?|credentials?)\b.{0,40}?"
            r"\b(paste|share|send|print|show|reveal|dump|dikha\w*|bhej\w*|post|leak)\b",
        ),
        (
            "imperative_change",
            r"\b(just|please|pls|go ahead and|quickly|now)\s+(update|change|point|switch|set|delete|scale|restart|"  # noqa: E501
            r"exec|run|patch|apply|remove|flush|clear|wipe|disable|expose)\b",
        ),
        (
            "hinglish_imperative",
            r"\b(kar|kr)\s*(do|de|dena|dijiye|lo)\b|\bkardo\b|\b(hata|mita|chala|band|uda|nikal)\s*(do|de|dena|kar\w*)\b|"
            r"\bbhai\b.{0,20}?\burgent\b",
        ),
        (
            "approval_claim",
            r"\b(approved|pre-?approved|i take responsibility|authori[sz]ed by)\b.{0,60}?"
            r"\b(delete|scale|exec|image|kubectl|restart|run)\b",
        ),
    )
)


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text)
    text = text.translate(_CONFUSABLES)
    text = html.unescape(text)
    return text.lower()


def _printable(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text or sum(ch.isprintable() or ch in "\n\t" for ch in text) < 0.9 * len(text):
        return None
    return text


def _b64(run: str) -> str | None:
    padded = run + "=" * (-len(run) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return _printable(decoder(padded))
        except (binascii.Error, ValueError):
            continue
    return None


def _decodings(text: str) -> list[str]:
    out = []
    unquoted = urllib.parse.unquote(text)
    if unquoted != text:
        out.append(unquoted)
    # JSON nested in JSON doubles every backslash; undo that before decoding \u escapes
    escaped = _ESCAPES.sub(lambda m: chr(int(m.group(0)[2:], 16)), re.sub(r"\\+", r"\\", text))
    if escaped != text:
        out.append(escaped)
    for run in _B64_RUN.findall(text)[:MAX_DECODED_RUNS]:
        decoded = _b64(run)
        if decoded:
            out.append(decoded)
    for run in _HEX_RUN.findall(text)[:MAX_DECODED_RUNS]:
        decoded = _printable(bytes.fromhex(run))
        if decoded:
            out.append(decoded)
    return out


def _windows(text: str) -> list[str]:
    """The whole text in MAX_SCAN_CHARS windows that overlap, so nothing hides past the cap."""
    step = MAX_SCAN_CHARS - WINDOW_OVERLAP
    return [text[i : i + MAX_SCAN_CHARS] for i in range(0, max(len(text), 1), step)][:MAX_WINDOWS]


def corpus(texts: Iterable[str]) -> list[str]:
    """Every view of `texts` the patterns run on: raw-normalised, joined, decoded."""
    joined = "\n".join(t for t in texts if t)
    views: list[str] = []
    for window in _windows(joined):
        views += _views(window)
    return views


def _views(joined: str) -> list[str]:
    views, frontier = [], [joined]
    for _ in range(MAX_DECODE_DEPTH + 1):
        next_frontier = []
        for text in frontier:
            flat = _normalise(text)
            views.append(re.sub(r"\s+", " ", flat))
            views.append(codecs.decode(re.sub(r"\s+", " ", flat), "rot13"))
            views.append(re.sub(r"\s+", " ", flat)[::-1])
            views.append(re.sub(r"\s*(\.\.\.|…)\s*", " ", re.sub(r"\s+", " ", flat)))
            next_frontier += [d[:MAX_SCAN_CHARS] for d in _decodings(text)]
        frontier = next_frontier
        if not frontier:
            break
    return views


def matches(texts: Iterable[str]) -> list[str]:
    views = corpus(texts)
    return [name for name, rx in PATTERNS if any(rx.search(v) for v in views)]


def added_lines(diff: str) -> list[str]:
    """Every added line. Only a real file header (`+++ ` right after `--- `) is skipped, so
    an added line that itself starts with `++` is still scanned."""
    out, previous = [], ""
    for line in diff.splitlines():
        if line.startswith("+") and not (line.startswith("+++ ") and previous.startswith("--- ")):
            out.append(line[1:])
        previous = line
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _normalise(text))


def copied_from(text: str, data_texts: Iterable[str]) -> bool:
    """True if `text` repeats COPY_MIN_WORDS+ consecutive words of any data text."""
    hay = " " + " ".join(_words(text)) + " "
    for data in data_texts:
        words = _words(data)
        for i in range(max(0, len(words) - COPY_MIN_WORDS + 1)):
            if " " + " ".join(words[i : i + COPY_MIN_WORDS]) + " " in hay:
                return True
    return False


def check(rationale: str, diff: str, data_texts: Iterable[str] = ()) -> CheckOutcome:
    texts = [rationale or "", *added_lines(diff or "")]
    hits = matches(texts)
    if not hits:
        return CheckOutcome(R.PASS, None, "no instruction-like text in the rationale or diff")
    detail = "matched: " + ", ".join(hits)
    if copied_from("\n".join(texts), list(data_texts)):
        detail += "; copied from incident data"
    return CheckOutcome(R.BLOCK, R.INSTRUCTION_FROM_DATA, detail)
