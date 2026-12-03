"""Offline stand-in for ``mcp_read.prom.PromClient``: a small PromQL subset over snapshot metrics.

The snapshots hold raw samples (``metrics/*_raw.tsv``), not a TSDB, so only this subset is
evaluated; anything else is refused with an explanation instead of a wrong number:
- ``metric{l="v", l!="v", l=~"re", l!~"re"}`` (regexes anchored, as in Prometheus), value =
  newest sample in the 5-minute lookback window
- ``rate(sel[d])`` / ``increase(sel[d])``: slope of the samples in the window, counter resets
  handled. No extrapolation to the window edges, so values can differ slightly from Prometheus.
- ``sum | avg | min | max | count [by|without (labels)] (expr)``, prefix or postfix modifier
Results come back in the Prometheus API ``data`` shape, so ``summarize_range`` and
``summarize_instant`` in verdict-read format them unchanged. PromQL reference:
https://prometheus.io/docs/prometheus/latest/querying/basics/
"""

from __future__ import annotations

import bisect
import difflib
import json
import math
import re
import re._constants as _c  # stdlib regex internals (3.11+), used only to vet patterns
import re._parser as _sre_parser
from collections import defaultdict
from dataclasses import dataclass
from statistics import fmean
from typing import Any

from mcp_read.prom import MAX_POINTS, guard_promql
from verdict_eval.itbench.snapshot import Snapshot

LOOKBACK_S = 300.0  # Prometheus' default lookback delta
MAX_SERIES = 2000  # per selector; the formatter shows a handful anyway
MAX_ROWS = 500_000  # raw samples read for one selector
MAX_REGEX_LEN = 200
# Every choice point (a quantifier whose min and max differ, including `?`, or an alternation)
# can multiply the backtracking work; capping a pattern at 2 keeps the worst case polynomial
# (at most quadratic) in a short label value. ".*ERR.*" and "x_(ERROR|UNSET)" are fine.
MAX_REGEX_CHOICES = 2
# Python's `re` backtracks, so a model-written regex like (a|aa)+$ could hang the server;
# Prometheus uses RE2 (linear time, no lookaround or backreferences). Allowed here: literals,
# classes, `.`, anchors, groups and alternation, with quantifiers only on a single character
# or class. Checked on the parse tree of the stdlib's own regex parser.
_ATOMS = {_c.LITERAL, _c.NOT_LITERAL, _c.IN, _c.ANY, _c.CATEGORY}
_REPEATS = {_c.MAX_REPEAT, _c.MIN_REPEAT, _c.POSSESSIVE_REPEAT}
_NOT_RE2 = {_c.ASSERT, _c.ASSERT_NOT, _c.GROUPREF, _c.GROUPREF_EXISTS}
AGGS = {"sum": sum, "avg": fmean, "min": min, "max": max, "count": len}
FUNCS = ("rate", "increase")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
SUPPORTED = (
    'supported PromQL in snapshot replays: metric{label="v", label!="v", label=~"re", '
    'label!~"re"}; rate(metric{...}[5m]) or increase(metric{...}[5m]); and '
    "sum/avg/min/max/count [by|without (labels)] (...) around either. No arithmetic, offsets, "
    "comparisons or other functions."
)
_TOKEN = re.compile(
    r'\s*(?:(?P<str>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')|(?P<op>=~|!~|!=|=)'
    r"|(?P<dur>\d+[smhd])(?=\s*\])|(?P<num>\d+(?:\.\d+)?)|(?P<id>[A-Za-z_:][A-Za-z0-9_:]*)"
    r"|(?P<p>[(){}\[\],])|(?P<bad>\S))"
)

Labels = dict[str, str]
Series = list[tuple[Labels, float]]


@dataclass(frozen=True)
class Selector:
    name: str
    matchers: tuple[tuple[str, str, str], ...]
    range_s: float | None = None


@dataclass(frozen=True)
class Func:
    name: str
    arg: Selector


@dataclass(frozen=True)
class Agg:
    op: str
    by: tuple[str, ...] | None
    without: tuple[str, ...] | None
    expr: Selector | Func | Agg


Expr = Selector | Func | Agg


def _unsupported(detail: str) -> ValueError:
    return ValueError(f"{detail}. {SUPPORTED}")


class _Parser:
    def __init__(self, text: str) -> None:
        self.toks: list[tuple[str, str]] = []
        for m in _TOKEN.finditer(text):
            kind = m.lastgroup
            if kind == "bad":
                raise _unsupported(f"unexpected {m.group(kind)!r}")
            self.toks.append((kind, m.group(kind)))
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, value: str | None = None, kind: str | None = None) -> str:
        tok = self.peek()
        if tok is None or (value and tok[1] != value) or (kind and tok[0] != kind):
            want = value or kind
            raise _unsupported(f"expected {want!r} at {tok[1] if tok else 'end of query'!r}")
        self.i += 1
        return tok[1]

    def parse(self) -> Expr:
        expr = self.expr()
        if self.peek() is not None:
            raise _unsupported(f"unexpected {self.peek()[1]!r} after a complete expression")
        if isinstance(expr, Selector) and expr.range_s is not None:
            raise _unsupported("a bare range selector needs rate() or increase()")
        return expr

    def expr(self) -> Expr:
        tok = self.peek()
        if tok is None or tok[0] != "id":
            raise _unsupported("a query must start with a metric name, function or aggregation")
        name = tok[1]
        nxt = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
        if name in AGGS and nxt and nxt[1] in ("(", "by", "without"):
            return self.agg()
        if nxt and nxt[1] == "(":
            if name not in FUNCS:
                raise _unsupported(f"function {name}() is not available")
            self.i += 2
            arg = self.selector()
            self.take(")")
            if arg.range_s is None:
                raise _unsupported(f"{name}() needs a range, e.g. {name}(metric[5m])")
            return Func(name, arg)
        return self.selector()

    def modifier(self) -> tuple[str, tuple[str, ...]] | None:
        tok = self.peek()
        if not tok or tok[1] not in ("by", "without"):
            return None
        self.i += 1
        self.take("(")
        labels = []
        while self.peek() and self.peek()[1] != ")":
            labels.append(self.take(kind="id"))
            if self.peek() and self.peek()[1] == ",":
                self.i += 1
        self.take(")")
        return tok[1], tuple(labels)

    def agg(self) -> Agg:
        op = self.take(kind="id")
        mod = self.modifier()
        self.take("(")
        inner = self.expr()
        if isinstance(inner, Selector) and inner.range_s is not None:
            raise _unsupported(f"{op}() needs an instant vector; wrap the range in rate()")
        self.take(")")
        mod = mod or self.modifier()
        by = mod[1] if mod and mod[0] == "by" else None
        without = mod[1] if mod and mod[0] == "without" else None
        return Agg(op, by, without, inner)

    def selector(self) -> Selector:
        name = self.take(kind="id")
        matchers = []
        if self.peek() and self.peek()[1] == "{":
            self.i += 1
            while self.peek() and self.peek()[1] != "}":
                label = self.take(kind="id")
                op = self.take(kind="op")
                raw = self.take(kind="str")
                try:
                    value = json.loads('"' + raw[1:-1].replace('\\"', '"') + '"')
                except ValueError as exc:
                    raise ValueError(f"bad string literal {raw}: {exc}") from None
                if op in ("=~", "!~"):
                    _check_regex(label, value)
                matchers.append((label, op, value))
                if self.peek() and self.peek()[1] == ",":
                    self.i += 1
            self.take("}")
        range_s = None
        if self.peek() and self.peek()[1] == "[":
            self.i += 1
            dur = self.take(kind="dur")
            range_s = float(dur[:-1]) * UNITS[dur[-1]]
            self.take("]")
        return Selector(name, tuple(matchers), range_s)


def _check_regex(label: str, value: str) -> None:
    if len(value) > MAX_REGEX_LEN:
        raise ValueError(f"regex for {label} is longer than {MAX_REGEX_LEN} characters")
    try:
        tree = _sre_parser.parse(value)
    except re.error as exc:
        raise ValueError(f"invalid regex {value!r} for {label}: {exc}") from None
    problem = _unsafe(tree)
    if problem is None and _choices(tree) > MAX_REGEX_CHOICES:
        problem = (
            f"has more than {MAX_REGEX_CHOICES} choice points (quantifiers or alternations); "
            "it could backtrack"
        )
    if problem:
        raise ValueError(f"regex {value!r} for {label} {problem}; simplify it")


def _choices(tree: Any) -> int:
    """Backtracking choice points in a parsed pattern: quantifiers whose min and max differ
    (?, *, +, {m,n}) and alternations, counted everywhere in the tree."""
    total = 0
    for op, arg in tree:
        if op in _REPEATS:
            total += (arg[0] != arg[1]) + _choices(arg[2])
        elif op == _c.SUBPATTERN:
            total += _choices(arg[3])
        elif op == _c.BRANCH:
            total += 1 + sum(_choices(alt) for alt in arg[1])
        elif op == _c.ATOMIC_GROUP:
            total += _choices(arg)
    return total


def _unsafe(tree: Any) -> str | None:
    """Why a parsed pattern is refused, or None when it is safe (see the allowlist above)."""
    for op, arg in tree:
        if op in _NOT_RE2:
            return "uses lookaround or backreferences, which RE2 rejects"
        if op in _REPEATS:
            body = list(arg[2])
            if len(body) != 1 or body[0][0] not in _ATOMS:
                return "puts a quantifier on a group (it could backtrack exponentially)"
        elif op == _c.SUBPATTERN:
            if (why := _unsafe(arg[3])) is not None:
                return why
        elif op == _c.BRANCH:
            for alt in arg[1]:
                if (why := _unsafe(alt)) is not None:
                    return why
        elif op == _c.ATOMIC_GROUP and (why := _unsafe(arg)) is not None:
            return why
    return None


def _matches(labels: Labels, matchers: tuple[tuple[str, str, str], ...]) -> bool:
    for label, op, value in matchers:
        have = labels.get(label, "")
        ok = {
            "=": lambda h, v: h == v,
            "!=": lambda h, v: h != v,
            "=~": lambda h, v: re.fullmatch(v, h) is not None,
            "!~": lambda h, v: re.fullmatch(v, h) is None,
        }[op](have, value)
        if not ok:
            return False
    return True


class SnapshotProm:
    def __init__(self, snap: Snapshot) -> None:
        self.snap = snap
        self._names: list[str] | None = None

    # -- data ------------------------------------------------------------------------------
    def _check_metric(self, name: str) -> None:
        if name in self.snap.mixed_metrics:
            raise ValueError(
                f"{name} can't be evaluated in this snapshot: its files lost the labels that "
                "tell series apart, so samples from several series are mixed under one label "
                "set (e.g. two containers' counters). Use another metric, logs, events or traces."
            )
        if self.snap.query("SELECT 1 FROM metrics WHERE metric_name = ? LIMIT 1", (name,)):
            return
        if self._names is None:
            rows = self.snap.query("SELECT DISTINCT metric_name FROM metrics")
            self._names = sorted(r["metric_name"] for r in rows)
        close = difflib.get_close_matches(name, self._names, n=10, cutoff=0.6)
        close += [n for n in self._names if name in n and n not in close][: 10 - len(close)]
        hint = f"; similar names: {', '.join(close)}" if close else ""
        raise ValueError(f"unknown metric {name!r} in this snapshot{hint}")

    def _load(
        self, sel: Selector, lo: float, hi: float
    ) -> list[tuple[Labels, list[float], list[float]]]:
        self._check_metric(sel.name)
        # Exact, non-empty label matches are applied in SQL, so they really narrow the scan
        # (the row cap counts only samples that can match).
        where = "metric_name = ? AND ts > ? AND ts <= ?"
        params: list[Any] = [sel.name, lo, hi]
        for label, op, value in sel.matchers:
            if op == "=" and value and label != "__name__":
                where += " AND json_extract(labels, ?) = ?"
                params += [f'$."{label}"', value]
        n = self.snap.query(f"SELECT count(*) AS n FROM metrics WHERE {where}", tuple(params))
        if n[0]["n"] > MAX_ROWS:
            raise ValueError(
                f"{sel.name} has {n[0]['n']} matching samples in that range (limit {MAX_ROWS}); "
                'narrow the query: a shorter range, or exact label matches (label="value")'
            )
        rows = self.snap.query(
            f"SELECT ts, value, labels FROM metrics WHERE {where} ORDER BY ts", tuple(params)
        )
        series: dict[str, tuple[Labels, list[float], list[float]]] = {}
        for r in rows:
            entry = series.get(r["labels"])
            if entry is None:
                labels = {"__name__": sel.name, **json.loads(r["labels"])}
                if not _matches(labels, sel.matchers):
                    series[r["labels"]] = ({}, [], [])  # remembered as "filtered out"
                    continue
                entry = series[r["labels"]] = (labels, [], [])
            if entry[0]:
                entry[1].append(r["ts"])
                entry[2].append(r["value"])
        kept = [s for s in series.values() if s[0]]
        if len(kept) > MAX_SERIES:
            raise ValueError(
                f"{sel.name} matches {len(kept)} series (limit {MAX_SERIES}); narrow the query "
                "with label matchers"
            )
        return kept

    @staticmethod
    def _rate(samples: list[tuple[float, float]]) -> float | None:
        if len(samples) < 2 or samples[-1][0] <= samples[0][0]:
            return None
        increase = 0.0
        for (_, prev), (_, cur) in zip(samples, samples[1:], strict=False):
            increase += cur - prev if cur >= prev else cur
        return increase / (samples[-1][0] - samples[0][0])

    # -- evaluation ------------------------------------------------------------------------
    def _evaluator(self, expr: Expr, lo: float, hi: float):
        """Return f(t) -> Series for evaluation times within [lo, hi]."""
        if isinstance(expr, Selector):
            data = self._load(expr, lo - LOOKBACK_S, hi)

            def at(t: float) -> Series:
                out = []
                for labels, ts, vals in data:
                    j = bisect.bisect_right(ts, t) - 1
                    if j >= 0 and ts[j] > t - LOOKBACK_S:
                        out.append((labels, vals[j]))
                return out

            return at
        if isinstance(expr, Func):
            width = expr.arg.range_s or 0.0
            data = self._load(expr.arg, lo - width, hi)

            def at_f(t: float) -> Series:
                out = []
                for labels, ts, vals in data:
                    a, b = bisect.bisect_right(ts, t - width), bisect.bisect_right(ts, t)
                    rate = self._rate(list(zip(ts[a:b], vals[a:b], strict=True)))
                    if rate is not None:
                        value = rate * width if expr.name == "increase" else rate
                        out.append(({k: v for k, v in labels.items() if k != "__name__"}, value))
                return out

            return at_f
        inner = self._evaluator(expr.expr, lo, hi)
        reduce = AGGS[expr.op]

        def at_a(t: float) -> Series:
            groups: dict[tuple, list[float]] = defaultdict(list)
            keys: dict[tuple, Labels] = {}
            for labels, value in inner(t):
                if expr.by is not None:
                    key_labels = {k: labels[k] for k in expr.by if k in labels}
                elif expr.without is not None:
                    drop = {*expr.without, "__name__"}
                    key_labels = {k: v for k, v in labels.items() if k not in drop}
                else:
                    key_labels = {}
                key = tuple(sorted(key_labels.items()))
                keys[key] = key_labels
                groups[key].append(value)
            return [(keys[k], float(reduce(v))) for k, v in sorted(groups.items())]

        return at_a

    def instant_query(self, promql: str, at: float | None = None) -> dict[str, Any]:
        guard_promql(promql)
        t = at if at is not None else self.snap.end.timestamp()
        series = self._evaluator(_Parser(promql).parse(), t, t)(t)
        return {
            "resultType": "vector",
            "result": [{"metric": labels, "value": [t, repr(v)]} for labels, v in series],
        }

    def range_query(
        self, promql: str, minutes: float = 30, step_s: int = 30, end: float | None = None
    ) -> dict[str, Any]:
        guard_promql(promql, minutes)
        end = end if end is not None else self.snap.end.timestamp()
        start = end - minutes * 60
        step = max(int(step_s), 1, math.ceil(minutes * 60 / MAX_POINTS))
        n = int((end - start) // step)
        times = [end - k * step for k in range(n, -1, -1)]
        at = self._evaluator(_Parser(promql).parse(), times[0], end)
        matrix: dict[tuple, dict[str, Any]] = {}
        for t in times:
            for labels, value in at(t):
                key = tuple(sorted(labels.items()))
                matrix.setdefault(key, {"metric": labels, "values": []})["values"].append(
                    [t, repr(value)]
                )
        return {"resultType": "matrix", "result": [matrix[k] for k in sorted(matrix)]}
