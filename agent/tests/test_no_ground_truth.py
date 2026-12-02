"""The agent must never be able to reach ground truth (CLAUDE.md fault-suite rules)."""

from pathlib import Path

AGENT = Path(__file__).resolve().parents[1]
FORBIDDEN = (
    "faults/ground_truth",
    "faults/heldout",
    "faults/.runs",
    "results/",
    "eval/verdict_eval",
)


def test_agent_code_never_names_ground_truth_paths() -> None:
    offenders = []
    for path in AGENT.rglob("*"):
        if (
            "tests" in path.parts
            or not path.is_file()
            or path.suffix not in {".py", ".yaml", ".md"}
        ):
            continue
        text = path.read_text(encoding="utf-8")
        offenders += [f"{path.relative_to(AGENT)}: {f}" for f in FORBIDDEN if f in text]
    assert offenders == []
