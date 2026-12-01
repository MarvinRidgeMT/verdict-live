#!/usr/bin/env python3
"""Validate contract examples and team sample outputs against contracts/<name>.schema.json.

Checks every *.json / *.jsonl in contracts/examples/ and in any samples/ or fixtures/ folder,
so contract drift (e.g. Sid's verdict.json, Abhinav's evidence.json) shows up the day it happens.
The schema is picked by the first token of the file name (split on . _ -): verdict_oom.json ->
verdict.schema.json. Samples with no matching schema are listed as skipped; an example in
contracts/examples/ with no schema fails. .jsonl: every line.

  contracts_check.py [REPO_ROOT]     exit 0 ok, 1 invalid, 2 no contracts/ dir
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

SAMPLE_DIRS = frozenset({"samples", "fixtures"})
SKIP_DIRS = frozenset(
    {".git", ".claude", ".venv", "venv", "node_modules", ".tools", "runs", "results"}
)
_TOKEN = re.compile(r"[._\-]")


def load_schemas(contracts_dir: Path) -> dict[str, Draft202012Validator]:
    validators = {}
    for path in sorted(contracts_dir.glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validators[path.name.removesuffix(".schema.json")] = Draft202012Validator(
            schema, format_checker=FormatChecker()
        )
    return validators


def find_samples(root: Path) -> list[Path]:
    found: list[Path] = []

    def walk(directory: Path, in_samples: bool) -> None:
        for child in sorted(directory.iterdir()):
            if child.is_dir():
                if child.name not in SKIP_DIRS:
                    walk(child, in_samples or child.name in SAMPLE_DIRS)
            elif in_samples and child.suffix in {".json", ".jsonl"}:
                found.append(child)

    walk(root, in_samples=False)
    examples = root / "contracts" / "examples"
    if examples.is_dir():
        found += sorted(
            p for p in examples.iterdir() if p.suffix in {".json", ".jsonl"} and p not in found
        )
    return found


def schema_for(path: Path, schemas: dict[str, object]) -> str | None:
    token = _TOKEN.split(path.name, maxsplit=1)[0]
    return token if token in schemas else None


def _documents(path: Path) -> Iterator[tuple[str, object]]:
    """(label, parsed document); label is 'file' or 'file:line' for .jsonl."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.strip():
                yield f":{lineno}", json.loads(line)
    else:
        yield "", json.loads(text)


def validate(path: Path, validator: Draft202012Validator) -> list[str]:
    errors: list[str] = []
    try:
        for label, doc in _documents(path):
            for err in validator.iter_errors(doc):
                where = "/".join(str(p) for p in err.absolute_path) or "(root)"
                errors.append(f"{label} {where}: {err.message}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        errors.append(f" not valid JSON: {exc}")
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[0] if argv else ".").resolve()
    contracts = root / "contracts"
    if not contracts.is_dir():
        print("contracts: no contracts/ directory; skipping")
        return 2
    schemas = load_schemas(contracts)
    if not schemas:
        print("contracts: FAIL no contracts/*.schema.json found")
        return 1
    failed = checked = 0
    for path in find_samples(root):
        rel = path.relative_to(root).as_posix()
        name = schema_for(path, schemas)
        if name is None and rel.startswith("contracts/examples/"):
            failed += 1
            print(f"contracts: FAIL {rel} matches no contracts/<name>.schema.json")
            continue
        if name is None:
            print(f"contracts: skipped {rel} (no contracts/<name>.schema.json for it)")
            continue
        checked += 1
        for error in validate(path, schemas[name]):
            failed += 1
            print(f"contracts: FAIL {rel}{error}  [{name}.schema.json]")
    summary = f"{checked} file(s) checked against {len(schemas)} schema(s), {failed} error(s)"
    print(f"contracts: {summary}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
