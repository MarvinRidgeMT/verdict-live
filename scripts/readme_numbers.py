#!/usr/bin/env python3
"""Fill and check the README's measured numbers from results/.

Every number the README quotes sits in a marker:

    <!--n:SOURCE FORMAT-->VALUE<!--/n-->

The separator is a space, not `|`, so markers are safe inside Markdown table cells.

SOURCE is a dotted path into results/summary.json (for example
`splits.heldout.overall.verdict.right_cause_top1`) or `FILE#PATH` for another JSON file
under results/ (`redteam.json#...`). FORMAT is one of FORMATS below; the rate formats match
eval/verdict_eval/report.py so the README reads like results/summary.md.

The published failures list is a block, regenerated from summary.json's held-out
`failures` (Verdict runs only):

    <!--block:failures-->
    TBD
    <!--/block-->

    python scripts/readme_numbers.py fill   [--readme README.md] [--results results]
    python scripts/readme_numbers.py check  [--readme README.md] [--results results] [--strict]

`check` exits 1 if any marked value differs from what its source gives. `--strict` (for the
final README) also fails on any `TBD`, on any summary.json source outside `splits.heldout.`,
when there are no markers or no failures block, and unless summary.json's headline split is
held-out.
Exit 2 is a usage error. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

MARKER_RE = re.compile(r"<!--n:([^\s>]+) ([a-z_]+)-->([^\n]*?)<!--/n-->")
FAILURES_RE = re.compile(r"<!--block:failures-->\n(.*?)\n<!--/block-->", re.DOTALL)
OPEN_TAGS = ("<!--n:", "<!--block:")
PLACEHOLDER = "TBD"
DEFAULT_FILE = "summary.json"
HEADLINE_SPLIT = "heldout"
HEADLINE_PREFIX = f"splits.{HEADLINE_SPLIT}."
FAILURES_SOURCE = f"{HEADLINE_PREFIX}failures"
FAILURE_SYSTEM = "verdict"
NO_FAILURES = "None: Verdict had no held-out miss."


class NumberError(ValueError):
    """A marker's source is missing, null or cannot be shown in the requested format."""


def _field(value: Any, name: str) -> float:
    """`name` of an estimate dict ({mean, lo, hi, ...}), or the plain number for `mean`."""
    if isinstance(value, dict):
        value = value.get(name)
    elif name != "mean":
        raise NumberError(f"needs an estimate with {name!r}, got a plain value")
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NumberError(f"{name} is {value!r}, not a number")
    return float(value)


def _pct(v: Any) -> str:
    return f"{_field(v, 'mean'):.0%}"


def _pct_ci(v: Any) -> str:
    return f"{_field(v, 'mean'):.0%} [{_field(v, 'lo'):.0%}, {_field(v, 'hi'):.0%}]"


def _diff_ci(v: Any) -> str:
    return f"{_field(v, 'mean'):+.0%} [{_field(v, 'lo'):+.0%}, {_field(v, 'hi'):+.0%}]"


def _num(v: Any) -> str:
    return f"{_field(v, 'mean'):.3g}"


def _num_ci(v: Any) -> str:
    return f"{_field(v, 'mean'):.3g} [{_field(v, 'lo'):.3g}, {_field(v, 'hi'):.3g}]"


def _usd(v: Any) -> str:
    return f"${_field(v, 'mean'):.3g}"


def _signed_usd(x: float) -> str:
    sign = "-" if x < 0 else "+"
    return f"{sign}${abs(x):.3g}"


def _diff_usd(v: Any) -> str:
    lo, hi = _signed_usd(_field(v, "lo")), _signed_usd(_field(v, "hi"))
    return f"{_signed_usd(_field(v, 'mean'))} [{lo}, {hi}]"


def _diff_num(v: Any) -> str:
    return f"{_field(v, 'mean'):+.3g} [{_field(v, 'lo'):+.3g}, {_field(v, 'hi'):+.3g}]"


def _thousands(v: Any) -> str:
    return f"{round(_field(v, 'mean')):,}"


def _int(v: Any) -> str:
    x = _field(v, "mean")
    if not x.is_integer():
        raise NumberError(f"{x!r} is not a whole number")
    return str(int(x))


def _str(v: Any) -> str:
    if v is None:
        raise NumberError("value is null")
    return str(v)


FORMATS = {
    "pct": _pct,
    "pct_ci": _pct_ci,
    "diff_ci": _diff_ci,
    "diff_num": _diff_num,
    "diff_usd": _diff_usd,
    "num": _num,
    "num_ci": _num_ci,
    "thousands": _thousands,
    "usd": _usd,
    "int": _int,
    "str": _str,
}


def render(value: Any, fmt: str) -> str:
    """Show `value` in format `fmt`; raises NumberError rather than inventing a number."""
    if fmt not in FORMATS:
        raise NumberError(f"unknown format {fmt!r} (known: {', '.join(FORMATS)})")
    return FORMATS[fmt](value)


def _load_json(path: Path, cache: dict[Path, Any]) -> Any:
    if path not in cache:
        try:
            cache[path] = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise NumberError(f"cannot read {path}: {exc}") from exc
    return cache[path]


def resolve(source: str, results_dir: Path, cache: dict[Path, Any] | None = None) -> Any:
    """The value at `source` (PATH in summary.json, or FILE#PATH) under `results_dir`."""
    cache = {} if cache is None else cache
    file_part, _, path = source.rpartition("#")
    root = Path(results_dir).resolve()
    file = (root / (file_part or DEFAULT_FILE)).resolve()
    if not file.is_relative_to(root):
        raise NumberError(f"{source}: file is outside {results_dir}")
    node = _load_json(file, cache)
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            raise NumberError(f"{source}: no key {key!r} in {file.name}")
        node = node[key]
    return node


def render_failures(failures: Any) -> str:
    """The published list of Verdict's held-out misses, one linked line per run."""
    if not isinstance(failures, list):
        raise NumberError(f"{FAILURES_SOURCE} is {type(failures).__name__}, not a list")
    try:
        lines = [
            f"- [{f['run_id']}](results/{f['link']}) on `{f['variant_id']}` "
            f"({f['family']}): {', '.join(f['why'])}"
            for f in failures
            if f.get("system") == FAILURE_SYSTEM
        ]
    except (KeyError, TypeError, AttributeError) as exc:
        raise NumberError(f"{FAILURES_SOURCE}: malformed row ({exc!r})") from exc
    return "\n".join(lines) if lines else NO_FAILURES


def _block(body: str) -> str:
    return f"<!--block:failures-->\n{body}\n<!--/block-->"


def fill(text: str, results_dir: Path) -> str:
    """Return `text` with every marker's value rendered from its source (pure)."""
    cache: dict[Path, Any] = {}

    def repl(m: re.Match[str]) -> str:
        source, fmt, _ = m.groups()
        try:
            value = render(resolve(source, results_dir, cache), fmt)
        except NumberError as exc:
            raise NumberError(f"{source}|{fmt}: {exc}") from exc
        return f"<!--n:{source} {fmt}-->{value}<!--/n-->"

    text = MARKER_RE.sub(repl, text)
    if FAILURES_RE.search(text):
        body = render_failures(resolve(FAILURES_SOURCE, results_dir, cache))
        text = FAILURES_RE.sub(lambda _: _block(body), text)
    return text


def _summary_path(source: str) -> str | None:
    """The path inside summary.json if `source` points there, else None."""
    file_part, _, path = source.rpartition("#")
    return path if file_part in ("", DEFAULT_FILE) else None


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _headline_problem(results_dir: Path) -> str | None:
    try:
        split = resolve("headline_split", results_dir)
    except NumberError as exc:
        return f"summary.json: {exc}"
    if split != HEADLINE_SPLIT:
        return (
            f"summary.json headline split is {split!r}, not {HEADLINE_SPLIT!r}: "
            "these are development results, not the pre-registered held-out evaluation"
        )
    return None


def _check_failures(
    text: str, results_dir: Path, cache: dict[Path, Any], strict: bool, covered: set[int]
) -> list[str]:
    problems: list[str] = []
    for m in FAILURES_RE.finditer(text):
        covered.add(m.start())
        where = f"line {_line_of(text, m.start())}: failures block"
        if m.group(1).strip() == PLACEHOLDER:
            if strict:
                problems.append(f"{where}: still {PLACEHOLDER}")
            continue
        try:
            expected = render_failures(resolve(FAILURES_SOURCE, results_dir, cache))
        except NumberError as exc:
            problems.append(f"{where}: {exc}")
            continue
        if m.group(1).strip() != expected.strip():
            problems.append(f"{where} differs from {FAILURES_SOURCE}; run fill")
    return problems


def check(text: str, results_dir: Path, strict: bool) -> list[str]:
    """Problems with the README's numbers; an empty list means every marker matches."""
    problems: list[str] = []
    cache: dict[Path, Any] = {}
    covered: set[int] = set()
    for m in MARKER_RE.finditer(text):
        covered.add(m.start())
        source, fmt, value = m.groups()
        where = f"line {_line_of(text, m.start())}: {source}|{fmt}"
        if value == PLACEHOLDER:
            if fmt not in FORMATS:
                problems.append(f"{where}: unknown format")
            elif strict:
                problems.append(f"{where}: still {PLACEHOLDER}")
            continue
        try:
            expected = render(resolve(source, results_dir, cache), fmt)
        except NumberError as exc:
            problems.append(f"{where}: {exc}")
            continue
        if value != expected:
            problems.append(f"{where}: README says {value!r}, results give {expected!r}")
        if (
            strict
            and _summary_path(source) is not None
            and not _summary_path(source).startswith(HEADLINE_PREFIX)
        ):
            problems.append(f"{where}: headline numbers must come from {HEADLINE_PREFIX}*")
    problems += _check_failures(text, results_dir, cache, strict, covered)
    for tag in OPEN_TAGS:
        for m in re.finditer(re.escape(tag), text):
            if m.start() not in covered:
                line = _line_of(text, m.start())
                problems.append(f"line {line}: malformed or unclosed marker")
    if strict:
        if not covered - {m.start() for m in FAILURES_RE.finditer(text)}:
            problems.append("no number markers: every measured number must be marked")
        if not FAILURES_RE.search(text):
            problems.append("no failures block: the published failures list is required")
        outside = FAILURES_RE.sub("", MARKER_RE.sub("", text))
        if PLACEHOLDER in outside:
            problems.append(f"{PLACEHOLDER} left outside markers")
        headline = _headline_problem(results_dir)
        if headline:
            problems.append(headline)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["fill", "check"])
    parser.add_argument("--readme", type=Path, default=Path("README.md"))
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--strict", action="store_true", help="final README: no TBD, held-out")
    args = parser.parse_args(argv)
    text = args.readme.read_text()
    if args.command == "fill":
        try:
            new = fill(text, args.results)
        except NumberError as exc:
            print(f"readme_numbers: {exc}", file=sys.stderr)
            return 1
        if new != text:
            args.readme.write_text(new)
        return 0
    problems = check(text, args.results, strict=args.strict)
    for p in problems:
        print(f"readme_numbers: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
