"""Log template mining (rules, always on): a small Drain-style miner.

Lines are prefix-stripped and masked (evidence.text.mask), then grouped by token count and
first token; inside a group a line joins the most similar template if at least `sim` of its
tokens match, and differing tokens become `<*>`. This is the core of Drain (He et al., ICWS
2017) without the tree depth tuning; at our volume (a few thousand lines per incident) it is
fast and deterministic, and it avoids a dependency.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from evidence.text import looks_like_error, mask, strip_log_prefix


@dataclass
class Template:
    tokens: list[str]
    count: int = 0
    first_line_no: int = 0
    last_line_no: int = 0
    example: str = ""
    error: bool = False
    line_nos: list[int] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(self.tokens)

    @property
    def template_id(self) -> str:
        return "tpl-" + hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:12]


class TemplateMiner:
    def __init__(self, sim: float = 0.5, max_examples: int = 3) -> None:
        self.sim = sim
        self.groups: dict[tuple[int, str], list[Template]] = {}
        self.max_examples = max_examples

    def add(self, line: str, line_no: int) -> Template | None:
        body = strip_log_prefix(line)
        if not body:
            return None
        toks = mask(body).split()
        if not toks:
            return None
        key = (len(toks), toks[0] if not toks[0].startswith("<") else "<*>")
        bucket = self.groups.setdefault(key, [])
        best, best_sim = None, 0.0
        for tpl in bucket:
            same = sum(a == b or a == "<*>" for a, b in zip(tpl.tokens, toks, strict=True))
            s = same / len(toks)
            if s > best_sim:
                best, best_sim = tpl, s
        if best is None or best_sim < self.sim:
            best = Template(tokens=list(toks), first_line_no=line_no, example=body[:300])
            bucket.append(best)
        else:
            best.tokens = [a if a == b else "<*>" for a, b in zip(best.tokens, toks, strict=True)]
        best.count += 1
        best.last_line_no = line_no
        best.error = best.error or looks_like_error(body)
        if len(best.line_nos) < self.max_examples:
            best.line_nos.append(line_no)
        return best

    def templates(self) -> list[Template]:
        out = [t for bucket in self.groups.values() for t in bucket]
        return sorted(out, key=lambda t: (-int(t.error), -t.count, t.first_line_no))


def mine(lines: list[str], sim: float = 0.5) -> list[Template]:
    miner = TemplateMiner(sim=sim)
    for i, line in enumerate(lines, 1):
        miner.add(line, i)
    return miner.templates()


def novelty(tpl: Template, total_lines: int, baseline_ids: set[str] | None) -> float:
    """1.0 for a template absent from the healthy baseline; otherwise how late it first
    appears in the window (a crude 'new in window' signal when no baseline exists)."""
    if baseline_ids is not None:
        return 0.0 if tpl.template_id in baseline_ids else 1.0
    if total_lines <= 1:
        return 1.0
    return round(min(1.0, tpl.first_line_no / total_lines + (0.5 if tpl.error else 0.0)), 3)
