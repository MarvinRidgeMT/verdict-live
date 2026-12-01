"""audit/leak_grep.py: canary-token scan for ground-truth leaks."""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "audit"))

import leak_grep  # noqa: E402


@pytest.fixture
def faults(tmp_path: Path) -> Path:
    root = tmp_path / "faults"
    (root / "ground_truth").mkdir(parents=True)
    (root / "ground_truth" / "cfgmap-typo-03.json").write_text('{"variant_id": "cfgmap-typo-03"}')
    (root / "ground_truth" / ".gitkeep").write_text("")
    (root / "ground_truth" / "README.md").write_text("ground truth lives here")
    (root / "specs.yaml").write_text("- id: memlimit-low-07\n  family: resources\n- id: abc\n")
    return root


def test_strict_tokens_take_file_stems_and_id_fields(faults: Path) -> None:
    tokens = leak_grep.strict_tokens([faults], extra=["platform-bot@example.invalid"])
    assert "cfgmap-typo-03" in tokens
    assert "memlimit-low-07" in tokens
    assert "platform-bot@example.invalid" in tokens


def test_strict_tokens_skip_short_and_boilerplate_names(faults: Path) -> None:
    tokens = leak_grep.strict_tokens([faults], extra=[])
    assert "abc" not in tokens  # shorter than the minimum length: too many false hits
    assert "README" not in tokens
    assert ".gitkeep" not in tokens


def test_strict_tokens_ignore_missing_dirs(tmp_path: Path) -> None:
    assert leak_grep.strict_tokens([tmp_path / "nope"], extra=[]) == frozenset()


@pytest.mark.parametrize(
    "text",
    [
        "- resource.memory_limit_too_low\n- app.memory_leak\n",
        "- id: resource.memory_limit_too_low\n- id: app.memory_leak\n",
        "causes:\n  - cause: resource.memory_limit_too_low\n  - cause: app.memory_leak\n",
        "resource.memory_limit_too_low: limit below working set\napp.memory_leak: grows\n",
    ],
)
def test_label_tokens_accept_common_causes_yaml_shapes(tmp_path: Path, text: str) -> None:
    causes = tmp_path / "causes.yaml"
    causes.write_text(text)
    assert leak_grep.label_tokens(causes) == frozenset(
        {"resource.memory_limit_too_low", "app.memory_leak"}
    )


def test_scan_finds_case_insensitive_hits_with_line_numbers(tmp_path: Path) -> None:
    dump = tmp_path / "dump"
    dump.mkdir()
    (dump / "a.yaml").write_text("kind: Pod\nlabels: {variant: CFGMAP-TYPO-03}\n")
    (dump / "nested").mkdir()
    (dump / "nested" / "b.log").write_text("all good\n")
    (dump / "blob.bin").write_bytes(b"\x00\x01cfgmap-typo-03\x00")
    hits = leak_grep.scan([dump], frozenset({"cfgmap-typo-03"}), kind="strict")
    assert [(Path(h.path).name, h.line, h.token) for h in hits] == [("a.yaml", 2, "cfgmap-typo-03")]
    assert hits[0].kind == "strict"
    assert "CFGMAP-TYPO-03" in hits[0].excerpt


def test_main_exits_1_on_strict_hit_and_0_on_label_hits_only(
    tmp_path: Path, faults: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    causes = tmp_path / "causes.yaml"
    causes.write_text("- app.memory_leak\n")
    clean = tmp_path / "clean.txt"
    clean.write_text("suspect app.memory_leak from the logs\n")
    leaky = tmp_path / "leaky.txt"
    leaky.write_text("annotation: memlimit-low-07\n")
    base = ["--strict-from", str(faults), "--labels", str(causes)]

    assert leak_grep.main([*base, "--scan", str(clean)]) == 0
    assert "label" in capsys.readouterr().out
    assert leak_grep.main([*base, "--scan", str(leaky)]) == 1


def test_main_writes_json_report_outside_repo(tmp_path: Path, faults: Path) -> None:
    leaky = tmp_path / "leaky.txt"
    leaky.write_text("memlimit-low-07\n")
    out = tmp_path / "evidence" / "leaks.json"
    assert (
        leak_grep.main(["--strict-from", str(faults), "--scan", str(leaky), "--json", str(out)])
        == 1
    )
    report = json.loads(out.read_text())
    assert report["strict_hits"] == 1
    assert report["hits"][0]["token"] == "memlimit-low-07"


def test_main_refuses_json_report_inside_repo(tmp_path: Path, faults: Path) -> None:
    leaky = tmp_path / "leaky.txt"
    leaky.write_text("memlimit-low-07\n")
    inside = REPO / "docs" / "leaks.json"
    with pytest.raises(SystemExit) as exc:
        leak_grep.main(["--strict-from", str(faults), "--scan", str(leaky), "--json", str(inside)])
    assert exc.value.code == 64
    assert not inside.exists()
