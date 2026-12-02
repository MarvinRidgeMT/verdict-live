"""Rules-only error-line extraction: one regex family per Online Boutique language.

Used when SIE extraction is off or unavailable (VERDICT_SIE=off is the ablation baseline),
and as a cross-check on SIE output. Returns the same entity shape as SIE `extract`:
[{"label", "text", "score"}]. Online Boutique: Go (frontend, checkout, productcatalog,
shipping), C# (cartservice), Node.js (currency, payment), Python (email, recommendation,
loadgenerator), Java (adservice).
"""

from __future__ import annotations

import re

_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("go", "exception_type", re.compile(r"\bpanic: (?P<v>[^\n]{1,160})")),
    (
        "go",
        "error_message",
        re.compile(
            r"\b(?:level=error|\"severity\":\"error\").*?(?:msg|message)=?\"?:?\"?(?P<v>[^\"\n]{3,200})",
            re.I,
        ),
    ),
    (
        "csharp",
        "exception_type",
        re.compile(r"\b(?P<v>(?:[A-Z][A-Za-z]+\.)*[A-Z][A-Za-z]*Exception)\b"),
    ),
    ("node", "error_message", re.compile(r"\b(?P<v>(?:Error|TypeError|RangeError): [^\n]{1,200})")),
    (
        "node",
        "exception_type",
        re.compile(
            r"\b(?P<v>E(?:CONNREFUSED|CONNRESET|TIMEDOUT|NOTFOUND|ADDRINUSE|HOSTUNREACH))\b"
        ),
    ),
    (
        "python",
        "exception_type",
        re.compile(r"^(?P<v>[A-Z][A-Za-z]*(?:Error|Exception))(?::|$)", re.M),
    ),
    (
        "java",
        "exception_type",
        re.compile(r"\b(?P<v>(?:[a-z]+\.)+[A-Z][A-Za-z]*(?:Exception|Error))\b"),
    ),
    (
        "any",
        "grpc_code",
        re.compile(
            r"\b(?:code\s*=\s*|rpc error: code = )(?P<v>Unavailable|DeadlineExceeded|Internal|"
            r"NotFound|PermissionDenied|Unknown|ResourceExhausted|Unauthenticated|"
            r"FailedPrecondition|Canceled)\b"
        ),
    ),
    (
        "any",
        "http_status",
        re.compile(r"\b(?:status(?:\s*code)?|HTTP/\d\.\d)[=: ]+(?P<v>[45]\d\d)\b", re.I),
    ),
    (
        "any",
        "remote_host",
        re.compile(r"\b(?P<v>[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)*):(?P<port>\d{2,5})\b"),
    ),
    (
        "any",
        "timeout_ms",
        re.compile(r"\b(?:timeout|deadline)[^0-9\n]{0,20}(?P<v>\d+(?:\.\d+)?\s?(?:ms|s))\b", re.I),
    ),
    ("any", "memory_value", re.compile(r"\b(?P<v>\d+(?:\.\d+)?\s?(?:Mi|Gi|MiB|GiB|MB|GB))\b")),
    (
        "any",
        "config_key",
        re.compile(
            r"\b(?:environment variable|env var|missing|required)[^A-Z\n]{0,20}"
            r"(?P<v>[A-Z][A-Z0-9_]{2,})\b",
            re.I,
        ),
    ),
    (
        "any",
        "error_message",
        re.compile(
            r"(?P<v>(?:connection refused|connection reset|no such host|i/o timeout|"
            r"context deadline exceeded|out of memory|permission denied)[^\n\"]{0,80})",
            re.I,
        ),
    ),
)

LABELS = (
    "error_message",
    "exception_type",
    "remote_host",
    "remote_port",
    "config_key",
    "http_status",
    "grpc_code",
    "timeout_ms",
    "memory_value",
)


def extract(line: str) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for _lang, label, pattern in _PATTERNS:
        for m in pattern.finditer(line):
            value = m.group("v").strip()
            if label == "remote_host" and ("." in value and value.replace(".", "").isdigit()):
                continue
            if (label, value) in seen:
                continue
            seen.add((label, value))
            out.append({"label": label, "text": value, "score": 0.9})
            if label == "remote_host" and m.groupdict().get("port"):
                out.append({"label": "remote_port", "text": m.group("port"), "score": 0.9})
    return out
