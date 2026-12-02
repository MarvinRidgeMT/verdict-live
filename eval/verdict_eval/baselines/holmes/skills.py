"""Give Holmes our runbooks through its own runbook feature ("skills" since Holmes 0.26.0).

A skill is a directory holding a SKILL.md with YAML frontmatter `name` and `description` and a
markdown body (https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/docs/reference/skills.md,
"Writing Skills"). Holmes lists name + description in its catalog and fetches the body with
`fetch_skill` when it matches. Each markdown runbook becomes one skill with its text unchanged;
a source directory that already holds skill directories is copied as is.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import yaml

FAULT_DATA = ("ground_truth", "heldout", ".runs")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)


def _slug(stem: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "runbook"


def _description(text: str, fallback: str) -> str:
    m = HEADING.search(text)
    return m.group(1) if m else fallback


def runbooks_to_skills(src: Path, out: Path) -> list[str]:
    """Write one `<out>/<slug>/SKILL.md` per runbook; return the skill names, sorted."""
    if any(part in FAULT_DATA for part in src.resolve().parts):
        raise ValueError(f"refusing {src}: it looks like fault data, not runbooks")
    if not src.is_dir():
        return []
    links = [p for p in src.rglob("*") if p.is_symlink()]
    if links:
        raise ValueError(f"refusing {src}: it contains symlinks ({links[0].name})")
    dirs = sorted(p for p in src.iterdir() if p.is_dir() and (p / "SKILL.md").is_file())
    files = sorted(src.glob("*.md"))
    names = [d.name for d in dirs] + [_slug(f.stem) for f in files]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"two runbooks would get the same skill name: {', '.join(dupes)}")
    for d in dirs:
        shutil.copytree(d, out / d.name)
    for f in files:
        name = _slug(f.stem)
        text = f.read_text()
        front = yaml.safe_dump(
            {"name": name, "description": _description(text, f.stem)},
            sort_keys=False,
            allow_unicode=True,
            width=1000,
        )
        target = out / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"---\n{front}---\n{text}")
    return sorted(names)
