"""Was the pre-registration in place before the first baseline run? (P9 audit check T2.)

Checks, against the first `tier == "baseline"` line in the run log (runs/*.jsonl):
1. The pre-registration and the held-out hash file were first committed before it
   (the later of author and committer date counts; both can be set by hand).
2. Optional (--github owner/repo): the push that brought each of those commits to GitHub
   happened before it too. Push times come from GitHub's repo activity API and can't be
   backdated like commit dates.
3. Every commit that changed the pre-registration after it also changed its "Deviations"
   section.

Usage:
    uv run python audit/prereg_check.py --prereg eval/PREREGISTRATION.md \\
        --heldout-hash faults/heldout.sha256 --runs runs --github MarvinRidgeMT/verdict-live \\
        [--json ~/verdict-audit-evidence/<date>/prereg.json]

Exit codes: 0 ok, 1 finding, 3 not checkable (no baseline calls yet), 64 usage.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from audit_common import Runner, default_run, write_evidence_json

DEVIATIONS = "Deviations"
NULL_SHA = "0" * 40
EXIT = {"ok": 0, "finding": 1, "not_checkable": 3}


@dataclass
class Report:
    status: str = "ok"
    first_baseline: str | None = None
    first_commits: dict[str, dict[str, str]] = field(default_factory=dict)
    findings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def first_baseline_ts(runs: Path) -> str | None:
    stamps = []
    for f in sorted(Path(runs).glob("**/*.jsonl")) if Path(runs).is_dir() else []:
        for line in f.read_text(errors="ignore").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("tier") == "baseline" and row.get("ts"):
                stamps.append(row["ts"])
    return min(stamps, key=_ts) if stamps else None


def first_commit(repo: Path, path: str) -> dict[str, str] | None:
    out = _git(repo, "log", "--all", "--diff-filter=A", "--format=%H%x09%aI%x09%cI", "--", path)
    if not out:
        return None
    sha, author, committer = out.splitlines()[-1].split("\t")
    return {
        "sha": sha,
        "author_date": author,
        "committer_date": committer,
        "effective": max(author, committer, key=_ts),
    }


_SECTION_NUMBER = re.compile(r"^\d+(?:\.\d+)*[.)]?\s+")


def extract_section(text: str, title: str) -> str:
    """The section whose heading is `title` (case ignored), through the next heading of the same
    or a higher level. A leading section number is ignored: "## 8. Deviations" is "Deviations"."""
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        m = re.match(r"^(#+)\s+(.*?)\s*$", line)
        if m and _SECTION_NUMBER.sub("", m.group(2)).lower() == title.lower():
            level = len(m.group(1))
            end = next(
                (
                    j
                    for j in range(i + 1, len(lines))
                    if (h := re.match(r"^(#+)\s", lines[j])) and len(h.group(1)) <= level
                ),
                len(lines),
            )
            return "".join(lines[i:end])
    return ""


def _show(repo: Path, rev: str, path: str) -> str:
    return _git(repo, "show", f"{rev}:{path}", check=False)


def edits_without_deviation(repo: Path, path: str, since: str) -> list[str]:
    out = _git(repo, "log", "--all", "--format=%H%x09%cI", "--", path)
    bad = []
    for row in out.splitlines():
        sha, committed = row.split("\t")
        if _ts(committed) <= _ts(since):
            continue
        before, after = _show(repo, f"{sha}^", path), _show(repo, sha, path)
        if before and extract_section(before, DEVIATIONS) == extract_section(after, DEVIATIONS):
            bad.append(
                f"{sha[:12]} changed {path} at {committed}, after the first baseline call, "
                f"without changing its {DEVIATIONS} section"
            )
    return bad


def _is_ancestor(repo: Path, a: str, b: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


def push_time(repo: Path, sha: str, events: list[dict]) -> str | None:
    """Earliest push whose range (before, after] contains `sha`."""
    times = []
    for ev in events:
        after, before = ev.get("after"), ev.get("before") or NULL_SHA
        if not after or not _is_ancestor(repo, sha, after):
            continue
        if before != NULL_SHA and _is_ancestor(repo, sha, before):
            continue
        times.append(ev["pushed_at"])
    return min(times, key=_ts) if times else None


def _activity(gh: Runner, github_repo: str) -> list[dict]:
    code, out = gh(
        ["gh", "api", f"repos/{github_repo}/activity?per_page=100", "--paginate", "--slurp"]
    )
    if code != 0:
        raise RuntimeError(f"gh api activity failed: {out.strip()[:200]}")
    data = json.loads(out)
    pages = data if data and isinstance(data[0], list) else [data]
    return [ev for page in pages for ev in page]


def check(
    repo: Path,
    prereg: str,
    heldout_hash: str,
    runs: Path,
    github_repo: str | None = None,
    gh: Runner = default_run,
) -> Report:
    report = Report(first_baseline=first_baseline_ts(runs))
    for path in (prereg, heldout_hash):
        info = first_commit(repo, path)
        if info is None:
            report.findings.append(f"{path} was never committed")
        else:
            report.first_commits[path] = info
    if report.first_baseline is None:
        report.status = "not_checkable" if not report.findings else "finding"
        report.notes.append(f"no tier=baseline run-log lines under {runs}")
        return report
    first = _ts(report.first_baseline)
    for path, info in report.first_commits.items():
        if _ts(info["effective"]) >= first:
            report.findings.append(
                f"{path} first committed {info['effective']} ({info['sha'][:12]}), "
                f"after the first baseline call {report.first_baseline}"
            )
    if github_repo:
        events = _activity(gh, github_repo)
        for path, info in report.first_commits.items():
            pushed = push_time(repo, info["sha"], events)
            info["pushed_at"] = pushed or "unknown"
            if pushed is None:
                report.notes.append(f"no GitHub push found containing {info['sha'][:12]} ({path})")
            elif _ts(pushed) >= first:
                report.findings.append(
                    f"{path} ({info['sha'][:12]}) was pushed {pushed}, after the "
                    f"first baseline call {report.first_baseline}"
                )
    report.findings += edits_without_deviation(repo, prereg, report.first_baseline)
    report.status = "finding" if report.findings else "ok"
    return report


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--repo", type=Path, default=Path("."))
    p.add_argument(
        "--prereg", required=True, help="path of the pre-registration, relative to the repo"
    )
    p.add_argument("--heldout-hash", required=True, help="path of the held-out hash file")
    p.add_argument("--runs", type=Path, default=Path("runs"), help="dir of run-log JSONL files")
    p.add_argument("--github", help="owner/repo, to check push times with `gh api`")
    p.add_argument("--json", help="write a JSON report here (outside the repo)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    report = check(args.repo, args.prereg, args.heldout_hash, args.runs, args.github)
    print(f"status: {report.status}; first baseline call: {report.first_baseline}")
    for path, info in report.first_commits.items():
        print(
            f"  {path}: first commit {info['sha'][:12]} at {info['effective']}"
            + (f", pushed {info['pushed_at']}" if "pushed_at" in info else "")
        )
    for line in report.findings:
        print(f"FINDING {line}")
    for line in report.notes:
        print(f"note    {line}")
    if args.json:
        write_evidence_json(args.json, asdict(report))
    return EXIT[report.status]


if __name__ == "__main__":
    sys.exit(main())
