"""HELDOUT_SET: v2 gets its own private dir, hash file and checks; v1 is untouched."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from faults import heldout, heldout_sets, paths, validate
from faults.model import parse_variant

REPO = Path(__file__).resolve().parents[2]


def _py(code: str, **env: str) -> str:
    base = {k: v for k, v in os.environ.items() if k not in ("HELDOUT_SET", "VERDICT_HELDOUT_DIR")}
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env={**base, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_default_set_is_v1_with_the_original_paths() -> None:
    hs = heldout_sets.get(env={})
    assert hs.name == "v1"
    assert (hs.dir, hs.hash_file) == ("faults/heldout", "faults/heldout.sha256")
    assert heldout_sets.get(env={"HELDOUT_SET": ""}).name == "v1"


def test_unknown_set_is_an_error() -> None:
    with pytest.raises(heldout_sets.UnknownSetError):
        heldout_sets.get(env={"HELDOUT_SET": "v3"})


def test_paths_follow_heldout_set_in_a_fresh_process() -> None:
    code = (
        "from faults import paths; "
        "print(paths.HELDOUT_SET.name, paths.HELDOUT_DIR.relative_to(paths.FAULTS_DIR.parent), "
        "paths.HELDOUT_HASH_FILE.name, paths.HELDOUT_GT_DIR.name)"
    )
    assert _py(code) == "v1 faults/heldout heldout.sha256 ground_truth"
    assert _py(code, HELDOUT_SET="v2") == "v2 faults/heldout-v2 heldout-v2.sha256 ground_truth"


def test_private_dir_override(tmp_path: Path) -> None:
    code = "from faults import paths; print(paths.HELDOUT_DIR)"
    assert _py(code, HELDOUT_SET="v2", VERDICT_HELDOUT_DIR=str(tmp_path)) == str(tmp_path)


def test_v1_paths_unchanged_in_this_process() -> None:
    if os.environ.get("HELDOUT_SET", "v1") != "v1":
        pytest.skip("test process runs with another HELDOUT_SET")
    assert paths.HELDOUT_DIR == paths.FAULTS_DIR / "heldout"
    assert paths.HELDOUT_HASH_FILE == paths.FAULTS_DIR / "heldout.sha256"


def test_code_hash_ignores_every_sets_private_dir(tmp_path: Path) -> None:
    base = tmp_path / "faults"
    (base / "families").mkdir(parents=True)
    (base / "families" / "x.py").write_text("X = 1\n")
    before = heldout.code_hash(base)
    for name in heldout_sets.dir_names():
        (base / name).mkdir()
        (base / name / "hx-aaaaaa.yaml").write_text("id: hx-aaaaaa\n")
    assert heldout.code_hash(base) == before


def test_hash_and_verify_a_second_set_without_touching_v1(tmp_path: Path) -> None:
    root = tmp_path / "heldout-v2"
    (root / "ground_truth").mkdir(parents=True)
    (root / "hx-abcdef.yaml").write_text("id: hx-abcdef\n")
    (root / "ground_truth" / "hx-abcdef.yaml").write_text("id: hx-abcdef\n")
    out = tmp_path / "heldout-v2.sha256"
    v1_before = paths.HELDOUT_HASH_FILE.read_bytes() if paths.HELDOUT_HASH_FILE.exists() else b""
    all_hash = heldout.write_hash_file(root, out)
    assert f"# ALL {all_hash}" in out.read_text()
    heldout.verify(root, out)
    (root / "hx-abcdef.yaml").write_text("id: hx-abcdef\nchanged: 1\n")
    with pytest.raises(heldout.HeldoutError):
        heldout.verify(root, out)
    after = paths.HELDOUT_HASH_FILE.read_bytes() if paths.HELDOUT_HASH_FILE.exists() else b""
    assert after == v1_before


def _variant(vid: str, name: str, limit: str, split: str = "heldout"):
    return parse_variant(
        {
            "id": vid,
            "family": "oom",
            "split": split,
            "method": "commit",
            "targets": [
                {"kind": "Deployment", "namespace": "boutique", "name": name, "container": "s"}
            ],
            "params": {"memory_limit": limit},
            "onset_delay_s": [0, 30],
            "expected_alerts": ["ContainerOOMKilled"],
            "timeout_s": 600,
        },
        vid,
    )


class _Cat:
    def __init__(self, variants):
        self.variants = {v.id: v for v in variants}
        self.heldout_present = True


def test_new_set_check_flags_repeats_of_train_and_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "HELDOUT_SET", heldout_sets.SETS["v2"])
    train = _variant("oom-cart-x", "cartservice", "24Mi", split="train")
    v1 = _variant("hx-111111", "frontend", "20Mi")
    cat = _Cat(
        [
            train,
            _variant("hx-aaaaaa", "cartservice", "24Mi"),  # same as train
            _variant("hx-bbbbbb", "frontend", "20Mi"),  # same as v1
            _variant("hx-111111", "shippingservice", "30Mi"),  # reuses a v1 id
            _variant("hx-cccccc", "currencyservice", "30Mi"),  # new
            _variant("hx-dddddd", "currencyservice", "30Mi"),  # repeats hx-cccccc
        ]
    )
    problems = validate.check_new_set(cat, earlier=[v1])
    assert any(p.startswith("hx-aaaaaa: same mechanism as train oom-cart-x") for p in problems)
    assert any(p.startswith("hx-bbbbbb: same mechanism as v1 held-out hx-111111") for p in problems)
    assert any(p.startswith("hx-111111: id already used") for p in problems)
    assert any(p.startswith("hx-dddddd: same mechanism as held-out hx-cccccc") for p in problems)
    assert not any(p.startswith("hx-cccccc") for p in problems)


def test_new_set_check_is_off_for_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "HELDOUT_SET", heldout_sets.SETS["v1"])
    v = _variant("hx-aaaaaa", "cartservice", "24Mi")
    assert validate.check_new_set(_Cat([v]), earlier=[v]) == []


def test_mechanism_ignores_timing_and_decoys() -> None:
    a = _variant("hx-aaaaaa", "cartservice", "24Mi")
    raw = dict(a.raw, id="hx-bbbbbb", onset_delay_s=[5, 50], decoy_commit=True)
    b = parse_variant(raw, "b")
    assert validate.mechanism(a) == validate.mechanism(b)


def test_backup_writes_outside_the_repo(tmp_path: Path) -> None:
    src = tmp_path / "priv"
    (src / "ground_truth").mkdir(parents=True)
    (src / "hx-abcdef.yaml").write_text("id: hx-abcdef\n")
    out_dir = tmp_path / "bk"
    code = (
        "from faults.__main__ import main; "
        "raise SystemExit(main(['heldout-backup', '--out-dir', %r]))"
    )
    printed = _py(code % str(out_dir), HELDOUT_SET="v2", VERDICT_HELDOUT_DIR=str(src))
    tar = Path(printed)
    assert tar.parent == out_dir and tar.name.startswith("heldout-v2-")
    assert oct(tar.stat().st_mode & 0o777) == "0o600"
