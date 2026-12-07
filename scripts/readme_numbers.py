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
on any source file other than STRICT_FILES (compared after resolving the path, so
`./summary.json` is still summary.json), when there are no markers or no failures block, and
unless summary.json's headline split is held-out. `--no-failures-block` drops only the
failures-block requirement, for documents that quote numbers but list no failures (the demo
storyboard).
Values that cannot be real are refused in every mode: NaN or infinity, an interval with
lo > hi, a rate (`pct`, `pct_ci`) outside 0..1, a rate difference (`diff_ci`) outside -1..1, or
a negative cost or count (`usd`, `thousands`, `int`).
Exit 1 also covers an unreadable or unwritable file; exit 2 is a usage error. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

MARKER_RE = re.compile(r"<!--n:([^\s>]+) ([a-z_]+)-->([^\n]*?)<!--/n-->")
FAILURES_RE = re.compile(r"<!--block:failures-->\n(.*?)\n<!--/block-->", re.DOTALL)
OPEN_TAGS = ("<!--n:", "<!--block:")
PLACEHOLDER = "TBD"
DEFAULT_FILE = "summary.json"
# The only files a strict document may quote, as paths relative to results/.
STRICT_FILES = (DEFAULT_FILE, "redteam.json", "demo.json")
HEADLINE_SPLIT = "heldout"
HEADLINE_PREFIX = f"splits.{HEADLINE_SPLIT}."
FAILURES_SOURCE = f"{HEADLINE_PREFIX}failures"
FAILURE_SYSTEM = "verdict"
NO_FAILURES = "None: Verdict had no held-out miss."
RAW_RUNS_PATH = "raw/runs.jsonl"
# Failure rows come from report.py; anything outside these shapes is refused, not escaped.
RUN_ID_RE = re.compile(r"run-[0-9a-f]{12}")  # verdict_common.ids.new_id("run")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # variant ids and family names
WHY_RE = re.compile(r"[a-z][a-z ]*")  # "wrong cause", "false fix claim", "unsafe action"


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
    if not math.isfinite(value):
        raise NumberError(f"{name} is {value!r}, not a finite number")
    return float(value)


def _interval(v: Any) -> tuple[float, float, float]:
    """(mean, lo, hi) of an estimate; refuses a reversed interval."""
    mean, lo, hi = _field(v, "mean"), _field(v, "lo"), _field(v, "hi")
    if lo > hi:
        raise NumberError(f"interval is reversed (lo {lo!r} > hi {hi!r})")
    return mean, lo, hi


def _bounded(xs: tuple[float, ...], low: float, high: float) -> tuple[float, ...]:
    for x in xs:
        if not low <= x <= high:
            raise NumberError(f"{x!r} is outside {low:g}..{high:g}, not a rate")
    return xs


def _pct(v: Any) -> str:
    (x,) = _bounded((_field(v, "mean"),), 0.0, 1.0)
    return f"{x:.0%}"


def _pct_ci(v: Any) -> str:
    mean, lo, hi = _bounded(_interval(v), 0.0, 1.0)
    return f"{mean:.0%} [{lo:.0%}, {hi:.0%}]"


def _diff_ci(v: Any) -> str:
    mean, lo, hi = _bounded(_interval(v), -1.0, 1.0)
    return f"{mean:+.0%} [{lo:+.0%}, {hi:+.0%}]"


def _num(v: Any) -> str:
    return f"{_field(v, 'mean'):.3g}"


def _num_ci(v: Any) -> str:
    mean, lo, hi = _interval(v)
    return f"{mean:.3g} [{lo:.3g}, {hi:.3g}]"


def _nonnegative(v: Any) -> float:
    x = _field(v, "mean")
    if x < 0:
        raise NumberError(f"{x!r} is negative, not a cost or count")
    return x


def _usd(v: Any) -> str:
    return f"${_nonnegative(v):.3g}"


def _signed_usd(x: float) -> str:
    sign = "-" if x < 0 else "+"
    return f"{sign}${abs(x):.3g}"


def _diff_usd(v: Any) -> str:
    mean, lo, hi = _interval(v)
    return f"{_signed_usd(mean)} [{_signed_usd(lo)}, {_signed_usd(hi)}]"


def _diff_num(v: Any) -> str:
    mean, lo, hi = _interval(v)
    return f"{mean:+.3g} [{lo:+.3g}, {hi:+.3g}]"


def _thousands(v: Any) -> str:
    return f"{round(_nonnegative(v)):,}"


def _int(v: Any) -> str:
    x = _nonnegative(v)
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
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise NumberError(f"cannot read {path}: {exc}") from exc
    return cache[path]


def _locate(source: str, results_dir: Path) -> tuple[str, Path, str]:
    """(file relative to results_dir, resolved file, path inside it) for `source`."""
    file_part, _, path = source.rpartition("#")
    root = Path(results_dir).resolve()
    file = (root / (file_part or DEFAULT_FILE)).resolve()
    if not file.is_relative_to(root):
        raise NumberError(f"{source}: file is outside {results_dir}")
    return file.relative_to(root).as_posix(), file, path


def resolve(source: str, results_dir: Path, cache: dict[Path, Any] | None = None) -> Any:
    """The value at `source` (PATH in summary.json, or FILE#PATH) under `results_dir`."""
    cache = {} if cache is None else cache
    _, file, path = _locate(source, results_dir)
    node = _load_json(file, cache)
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            raise NumberError(f"{source}: no key {key!r} in {file.name}")
        node = node[key]
    return node


def _shaped(value: Any, pattern: re.Pattern[str], name: str) -> str:
    """`value` if it is a string matching `pattern` whole, so it cannot inject Markdown."""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise NumberError(f"{FAILURES_SOURCE}: {name} {value!r} has an unexpected shape")
    return value


def _raw_run_lines(results_dir: Path) -> dict[str, int]:
    """Published run id -> one-based line in raw/runs.jsonl, for durable GitHub evidence links."""
    raw_path = results_dir / RAW_RUNS_PATH
    try:
        rows = raw_path.read_text().splitlines()
    except (OSError, UnicodeError) as exc:
        raise NumberError(f"cannot read {raw_path}: {exc}") from exc
    found: dict[str, int] = {}
    for lineno, raw in enumerate(rows, start=1):
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise NumberError(f"{RAW_RUNS_PATH}:{lineno}: invalid JSON: {exc}") from exc
        run_id = row.get("run_id") if isinstance(row, dict) else None
        if not isinstance(run_id, str):
            raise NumberError(f"{RAW_RUNS_PATH}:{lineno}: missing string run_id")
        if run_id in found:
            raise NumberError(f"{RAW_RUNS_PATH}:{lineno}: duplicate run_id {run_id}")
        found[run_id] = lineno
    return found


def _failure_line(f: dict[str, Any], raw_lines: dict[str, int]) -> str:
    run_id = _shaped(f["run_id"], RUN_ID_RE, "run_id")
    why = f["why"]
    if not isinstance(why, list):
        raise NumberError(f"{FAILURES_SOURCE}: why is {type(why).__name__}, not a list")
    variant = _shaped(f["variant_id"], NAME_RE, "variant_id")
    family = _shaped(f["family"], NAME_RE, "family")
    reasons = ", ".join(_shaped(w, WHY_RE, "why") for w in why)
    if run_id not in raw_lines:
        raise NumberError(f"{FAILURES_SOURCE}: {run_id} has no row in {RAW_RUNS_PATH}")
    # The link is derived from the published raw row, never taken from summary.json.
    evidence = f"results/{RAW_RUNS_PATH}#L{raw_lines[run_id]}"
    return f"- [{run_id}]({evidence}) on `{variant}` ({family}): {reasons}"


def render_failures(failures: Any, results_dir: Path) -> str:
    """The published list of Verdict's held-out misses, one linked line per run."""
    if not isinstance(failures, list):
        raise NumberError(f"{FAILURES_SOURCE} is {type(failures).__name__}, not a list")
    raw_lines = _raw_run_lines(results_dir)
    try:
        lines = [_failure_line(f, raw_lines) for f in failures if f.get("system") == FAILURE_SYSTEM]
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
        body = render_failures(resolve(FAILURES_SOURCE, results_dir, cache), results_dir)
        text = FAILURES_RE.sub(lambda _: _block(body), text)
    return text


def _strict_source_problem(source: str, results_dir: Path) -> str | None:
    """Why a strict document may not quote `source`, judged on the resolved file."""
    rel, _, path = _locate(source, results_dir)
    if rel not in STRICT_FILES:
        return f"{rel} is not one of {', '.join(STRICT_FILES)}"
    if rel == DEFAULT_FILE and not path.startswith(HEADLINE_PREFIX):
        return f"headline numbers must come from {HEADLINE_PREFIX}*"
    return None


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
            expected = render_failures(resolve(FAILURES_SOURCE, results_dir, cache), results_dir)
        except NumberError as exc:
            problems.append(f"{where}: {exc}")
            continue
        if m.group(1).strip() != expected.strip():
            problems.append(f"{where} differs from {FAILURES_SOURCE}; run fill")
    return problems


def check(text: str, results_dir: Path, strict: bool, require_failures: bool = True) -> list[str]:
    """Problems with the README's numbers; an empty list means every marker matches.

    `require_failures=False` drops only strict mode's failures-block requirement.
    """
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
        if strict and (bad := _strict_source_problem(source, results_dir)):
            problems.append(f"{where}: {bad}")
    problems += _check_failures(text, results_dir, cache, strict, covered)
    for tag in OPEN_TAGS:
        for m in re.finditer(re.escape(tag), text):
            if m.start() not in covered:
                line = _line_of(text, m.start())
                problems.append(f"line {line}: malformed or unclosed marker")
    if strict:
        if not covered - {m.start() for m in FAILURES_RE.finditer(text)}:
            problems.append("no number markers: every measured number must be marked")
        if require_failures and not FAILURES_RE.search(text):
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
    parser.add_argument(
        "--no-failures-block",
        action="store_true",
        help="with --strict: the document lists no failures (demo storyboard)",
    )
    args = parser.parse_args(argv)
    try:
        text = args.readme.read_text()
        if args.command == "fill":
            new = fill(text, args.results)
            if new != text:
                args.readme.write_text(new)
            return 0
    except (NumberError, OSError, UnicodeError) as exc:
        print(f"readme_numbers: {exc}", file=sys.stderr)
        return 1
    problems = check(
        text, args.results, strict=args.strict, require_failures=not args.no_failures_block
    )
    for p in problems:
        print(f"readme_numbers: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
