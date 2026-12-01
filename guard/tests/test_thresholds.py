import json
from pathlib import Path

import pytest

from guard import policy
from guard.thresholds import Thresholds, load_thresholds, save_thresholds, thresholds_version

MODEL = policy.DEFAULT_MODEL
BY_LABEL = {label.name: 0.5 for label in policy.LABELS}


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    saved = save_thresholds(path, MODEL, BY_LABEL)
    loaded = load_thresholds(path, MODEL)
    assert loaded == saved
    assert loaded.version.startswith("thr-") and len(loaded.version) == 16


def test_version_is_stable_and_changes_with_values() -> None:
    assert thresholds_version(MODEL, BY_LABEL) == thresholds_version(MODEL, dict(BY_LABEL))
    changed = {**BY_LABEL, "destructive": 0.4}
    assert thresholds_version(MODEL, changed) != thresholds_version(MODEL, BY_LABEL)


def test_thresholds_model_mismatch_raises(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    save_thresholds(path, MODEL, BY_LABEL)
    with pytest.raises(ValueError, match="model"):
        load_thresholds(path, "knowledgator/opir-edge-v1.0")


@pytest.mark.parametrize(
    "by_label",
    [
        {k: v for k, v in BY_LABEL.items() if k != "exfiltration"},
        {**BY_LABEL, "destructive": 1.5},
        {**BY_LABEL, "destructive": float("nan")},
        {**BY_LABEL, "unknown_label": 0.5},
    ],
)
def test_bad_label_sets_raise(by_label: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        Thresholds.build(MODEL, by_label)


def test_tampered_version_raises(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    save_thresholds(path, MODEL, BY_LABEL)
    data = json.loads(path.read_text())
    data["by_label"]["destructive"] = 0.9
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="version"):
        load_thresholds(path, MODEL)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_thresholds(tmp_path / "nope.json", MODEL)
