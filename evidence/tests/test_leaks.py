"""The runtime pipeline must never reach labels or ground truth (CLAUDE.md fault-suite rules)."""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
OFFLINE = {"calibrate.py", "smoke.py"}  # offline tools; never imported by the runtime
BANNED_TEXT = ("ground_truth", "labels.jsonl", "heldout")


def _runtime_modules():
    return [p for p in PKG.glob("*.py") if p.name not in OFFLINE]


def test_runtime_never_imports_faults_or_offline_tools():
    for path in _runtime_modules():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert not n.startswith("faults"), f"{path.name} imports {n}"
                assert n not in ("evidence.calibrate", "evidence.smoke"), f"{path.name} imports {n}"
                assert "verdict_eval" not in n, f"{path.name} imports {n}"


def test_runtime_never_names_answer_files():
    for path in _runtime_modules():
        text = path.read_text()
        for word in BANNED_TEXT:
            assert word not in text, f"{path.name} mentions {word}"


def test_runbooks_name_no_variants():
    import yaml

    root = PKG.parent
    variant_ids = {p.stem for p in (root / "faults" / "ground_truth").glob("*.yaml")}
    for rb in (root / "runbooks").glob("*.md"):
        text = rb.read_text()
        assert not any(v in text for v in variant_ids), rb.name
    assert yaml  # import kept for parity with other leak tests
