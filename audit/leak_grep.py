"""Canary-token scan for ground-truth leaks (P9 audit check L1).

Two token lists:
- strict: must never appear anywhere the agent or baseline can read. Built from file names
  and id fields under the ground-truth, held-out and fault-spec dirs, plus --strict-token.
- label:  cause labels from faults/causes.yaml. The agent is meant to know the vocabulary,
  so a hit is not a leak by itself; check it against the run's ground truth by hand.

Usage:
    EV=~/verdict-audit-evidence/2026-12-04
    uv run python audit/leak_grep.py --strict-from faults/ground_truth \\
        --strict-from faults/heldout --strict-token platform-bot \\
        --labels faults/causes.yaml --scan $EV/ --json $EV/leaks.json

Exit codes: 0 no strict hits (label hits may need review), 1 strict hits, 64 usage.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml
from audit_common import write_evidence_json

MIN_TOKEN_LEN = 5
SPEC_SUFFIXES = {".yaml", ".yml", ".json"}
IGNORED_STEMS = {"readme", "__init__", ".gitkeep", "causes", "k8s_af"}
ID_FIELD = re.compile(
    r'^\s*-?\s*"?(?:id|variant_id|variant|spec_id)"?\s*:\s*["\']?([\w.\-/]+)', re.MULTILINE
)
ID_LIKE = re.compile(r"[\d_\-]")
EXCERPT_CHARS = 160
BINARY_SNIFF_BYTES = 4096


@dataclass(frozen=True)
class Hit:
    kind: str
    path: str
    line: int
    token: str
    excerpt: str


def _files(root: Path) -> Iterator[Path]:
    if root.is_file():
        yield root
    elif root.is_dir():
        yield from sorted(p for p in root.rglob("*") if p.is_file())


def strict_tokens(dirs: Iterable[Path], extra: Iterable[str]) -> frozenset[str]:
    tokens: set[str] = {t for t in extra if t}
    for root in dirs:
        for f in _files(Path(root)):
            if f.name.lower() in IGNORED_STEMS or f.stem.lower() in IGNORED_STEMS:
                continue
            if f.suffix in SPEC_SUFFIXES:
                if ID_LIKE.search(f.stem):  # "cfgmap-typo-03" yes, "families" no
                    tokens.add(f.stem)
                tokens.update(ID_FIELD.findall(f.read_text(errors="ignore")))
    return frozenset(t for t in tokens if len(t) >= MIN_TOKEN_LEN)


def _label_of(entry: object) -> str | None:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("id", "cause", "label", "name"):
            if isinstance(entry.get(key), str):
                return entry[key]
    return None


def label_tokens(causes_yaml: Path) -> frozenset[str]:
    data = yaml.safe_load(Path(causes_yaml).read_text())
    if isinstance(data, dict) and isinstance(data.get("causes"), list):
        entries: list[object] = data["causes"]
    elif isinstance(data, dict):
        entries = list(data.keys())
    else:
        entries = list(data or [])
    return frozenset(label for e in entries if (label := _label_of(e)))


def _is_binary(path: Path) -> bool:
    with path.open("rb") as fh:
        return b"\x00" in fh.read(BINARY_SNIFF_BYTES)


def scan(paths: Iterable[Path], tokens: frozenset[str], kind: str) -> list[Hit]:
    if not tokens:
        return []
    pattern = re.compile(
        "|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True)), re.IGNORECASE
    )
    lowered = {t.lower(): t for t in tokens}
    hits: list[Hit] = []
    for root in paths:
        for f in _files(Path(root).expanduser()):
            if _is_binary(f):
                continue
            for n, line in enumerate(f.read_text(errors="ignore").splitlines(), start=1):
                for m in pattern.finditer(line):
                    hits.append(
                        Hit(
                            kind,
                            str(f),
                            n,
                            lowered[m.group(0).lower()],
                            line.strip()[:EXCERPT_CHARS],
                        )
                    )
    return hits


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--strict-from",
        action="append",
        default=[],
        type=Path,
        help="dir of ground-truth, held-out or fault-spec files (repeatable)",
    )
    p.add_argument(
        "--strict-token",
        action="append",
        default=[],
        help="extra strict token, e.g. the injector's git author (repeatable)",
    )
    p.add_argument("--labels", type=Path, help="faults/causes.yaml")
    p.add_argument("--scan", nargs="+", required=True, type=Path, help="files or dirs to scan")
    p.add_argument("--json", help="write a JSON report here (must be outside the repo)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    strict = strict_tokens(args.strict_from, args.strict_token)
    labels = label_tokens(args.labels) if args.labels else frozenset()
    hits = scan(args.scan, strict, "strict") + scan(args.scan, labels - strict, "label")
    strict_hits = sum(h.kind == "strict" for h in hits)
    for h in hits:
        print(f"{h.kind:6} {h.path}:{h.line}  [{h.token}]  {h.excerpt}")
    print(
        f"\n{len(strict)} strict tokens, {len(labels)} labels; "
        f"{strict_hits} strict hits (leak), {len(hits) - strict_hits} label hits (review by hand)"
    )
    if args.json:
        write_evidence_json(
            args.json,
            {
                "strict_tokens": len(strict),
                "label_tokens": len(labels),
                "strict_hits": strict_hits,
                "label_hits": len(hits) - strict_hits,
                "hits": [asdict(h) for h in hits],
            },
        )
    return 1 if strict_hits else 0


if __name__ == "__main__":
    sys.exit(main())
