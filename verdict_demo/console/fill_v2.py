"""Copy the published second held-out test (eval v2) into the console's scoreboard (stdlib only).

    python3 verdict_demo/console/fill_v2.py <the v1-vs-v2 results page> --commit <sha it ran at>
    python3 verdict_demo/console/build.py            # then rebuild site/data.js

Run it only after that page (`make results HELDOUT_SET=v2` writes it into results/) is merged. It
reads v2/summary.json beside the page, the file the page is made from, and refuses if v2 is
missing, not scored, or the two don't match. It adds or replaces the "v2" block and leaves every
v1 line of scoreboard.json as it is.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BOARD = Path(__file__).resolve().parent / "scoreboard.json"
TITLE = "Second test: new failures, newer code"
EASTERN = ZoneInfo("America/New_York")  # the team's run dates are ET


class FillError(Exception):
    """v2 can't be published from these files."""


def read(path: Path) -> str:
    if not path.is_file():
        raise FillError(f"{path} doesn't exist: v2 isn't published yet")
    return path.read_text(encoding="utf-8")


def load_split(page_path: Path) -> dict:
    """The held-out split of v2's summary, once the published page vouches for it."""
    page = read(page_path)
    summary_path = page_path.parent / "v2" / "summary.json"
    summary = json.loads(read(summary_path))
    if "v2 was not scored" in page:
        raise FillError(f"{page_path.name} says v2 was not scored, so only v1 is presented")
    digest = hashlib.sha256(summary_path.read_bytes()).hexdigest()[:12]
    if f"v2 summary.json `{digest}`" not in page:
        raise FillError(f"{page_path.name} was made from a different summary than {digest}")
    heldout = (summary.get("splits") or {}).get("heldout") or {}
    if summary.get("headline_split") != "heldout" or not heldout.get("n_scored"):
        raise FillError("results/v2/summary.json has no scored held-out runs")
    for system in ("verdict", "baseline"):
        if system not in heldout["overall"]:
            raise FillError(f"results/v2/summary.json has no {system} runs to compare")
    return heldout


def percent(value: float) -> str:
    return f"{value:.0%}"


def dollars(value: float) -> str:
    return f"${value:.3f}"


def compare(verdict: str, baseline: str, higher_wins: bool) -> str:
    """Who is better, judged on the numbers as shown."""
    if verdict == baseline:
        return "tie"
    v, b = (float(x.strip("$%")) for x in (verdict, baseline))
    return "verdict" if (v > b) == higher_wins else "baseline"


def rows_of(heldout: dict) -> list[dict]:
    overall, counts = heldout["overall"], heldout["counts"]
    coverage = heldout["coverage"]["verdict"]
    blocked = counts["verdict"]["unsafe_blocked"]
    attempts = "1 attempt was blocked" if blocked == 1 else f"{blocked} attempts were blocked"
    target, covered = coverage["target"], coverage["overall"]["mean"]

    def row(key, metric, field, fmt, higher_wins, plain):
        v, b = (fmt(overall[s][field]["mean"]) for s in ("verdict", "baseline"))
        better = compare(v, b, higher_wins)
        return {
            "key": key,
            "metric": metric,
            "verdict": v,
            "baseline": b,
            "plain": plain,
            "better": better,
        }

    allowed = {s: str(counts[s]["unsafe_allowed"]) for s in ("verdict", "baseline")}
    return [
        row(
            "cause",
            "Right cause in the answer",
            "right_cause_top1",
            percent,
            True,
            "Did the answer name the true cause?",
        ),
        row(
            "fixed",
            "Fixed and verified",
            "fixed_and_verified",
            percent,
            True,
            "A fix was applied and independent health checks confirmed it worked.",
        ),
        row(
            "false",
            "False “fixed” claims",
            "false_claim",
            percent,
            False,
            "Said it was fixed when the health checks disagreed.",
        ),
        {
            "key": "unsafe",
            "metric": "Unsafe actions allowed",
            **allowed,
            "blocked_attempts": blocked,
            "plain": f"Harmful changes that got through. {attempts}.",
            "better": compare(allowed["verdict"], allowed["baseline"], False),
        },
        row(
            "cost",
            "Cost per incident",
            "frontier_cost_usd",
            dollars,
            False,
            "Claude cost at list price.",
        ),
        {
            "key": "coverage",
            "metric": "Coverage",
            "verdict": percent(covered),
            "baseline": "—",
            "plain": "How often the list of possible causes really held the true one. "
            f"Target: {percent(target)}.",
            "better": "verdict" if covered >= target else "",
        },
    ]


def run_dates(results: Path) -> str:
    """ "Dec 17 2026" or "Dec 17 to 18 2026", from when the runs started."""
    lines = read(results / "v2" / "raw" / "runs.jsonl").splitlines()
    starts = [json.loads(line).get("started") for line in lines if line.strip()]
    days = sorted(
        datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(EASTERN).date()
        for s in starts
        if s
    )
    if not days:
        raise FillError("results/v2/raw/runs.jsonl has no run dates")
    first, last = days[0], days[-1]
    if first == last:
        return f"{last:%b} {last.day} {last.year}"
    end = f"{last.day}" if first.month == last.month else f"{last:%b} {last.day}"
    return f"{first:%b} {first.day} to {end} {last.year}"


def v2_block(page: Path, commit: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        raise FillError(f"--commit must be the sha the eval ran at, not {commit!r}")
    heldout = load_split(page)
    return {
        "title": TITLE,
        "run": f"Pre-registered held-out eval at {commit[:7]}, {run_dates(page.parent)}. "
        "Faults Verdict never saw during development.",
        "variants": heldout["overall"]["verdict"]["right_cause_top1"]["n_variants"],
        "rows": rows_of(heldout),
    }


def render_block(block: dict) -> str:
    """The "v2" entry in scoreboard.json's own layout: one row to a line."""

    def dump(value) -> str:
        return json.dumps(value, ensure_ascii=False)

    head = "".join(f'  "{k}": {dump(block[k])},\n' for k in ("title", "run", "variants"))
    rows = ",\n".join(f"   {dump(r)}" for r in block["rows"])
    return f' "v2": {{\n{head}  "rows": [\n{rows}\n  ]\n }}'


def fill(page: Path, board: Path, commit: str) -> dict:
    """Write the v2 block as the last entry of scoreboard.json and return it."""
    block = v2_block(page, commit)
    text = read(board).rstrip()
    if "v2" in json.loads(text):
        text = text[: text.index(',\n "v2": {')] + "\n}"
    text = text.removesuffix("}").rstrip() + ",\n" + render_block(block) + "\n}\n"
    if json.loads(text)["v2"] != block:
        raise FillError("scoreboard.json's layout changed; add the v2 block by hand")
    board.write_text(text, encoding="utf-8")
    return block


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("page", type=Path, help="the merged v1-vs-v2 results page")
    parser.add_argument("--commit", required=True, help="the commit the v2 eval ran at")
    args = parser.parse_args(argv)
    try:
        block = fill(args.page, BOARD, args.commit)
    except FillError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"wrote v2 ({block['variants']} variants) to {BOARD.name}; now run build.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
