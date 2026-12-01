from __future__ import annotations

from pathlib import Path

import pytest

from faults import heldout


def _make(root: Path) -> None:
    (root / "ground_truth").mkdir(parents=True)
    (root / "hx-0a1b2c.yaml").write_text("id: hx-0a1b2c\nfamily: oom\n")
    (root / "hx-3d4e5f.yaml").write_text("id: hx-3d4e5f\nfamily: bad_probe\n")
    (root / "ground_truth" / "hx-0a1b2c.yaml").write_text("id: hx-0a1b2c\n")


def test_hash_file_has_per_file_lines_and_all(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "heldout.sha256"
    _make(src)
    total = heldout.write_hash_file(src, out)
    lines = out.read_text().splitlines()
    assert lines[-2] == f"{total}  ALL" and lines[-1].endswith("  CODE") and len(lines) == 5
    assert heldout.listed_spec_count(out) == 2  # ground truth not counted as a spec


def test_heldout_hash_names_are_opaque(tmp_path):
    src = tmp_path / "heldout"
    _make(src)
    (src / "oom-cart-b.yaml").write_text("id: oom-cart-b\n")
    with pytest.raises(heldout.HeldoutError, match="not opaque"):
        heldout.write_hash_file(src, tmp_path / "h.sha256")


def test_reveal_copies_and_verifies(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "h.sha256"
    _make(src)
    heldout.write_hash_file(src, out)
    specs, gts = tmp_path / "suite_heldout", tmp_path / "gt"
    gts.mkdir()
    copied = heldout.reveal(src, out, specs, gts)
    assert len(copied) == 3
    assert (specs / "hx-0a1b2c.yaml").exists() and (gts / "hx-0a1b2c.yaml").exists()


def test_reveal_fails_loudly_on_any_change(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "h.sha256"
    _make(src)
    heldout.write_hash_file(src, out)
    (src / "hx-3d4e5f.yaml").write_text("id: hx-3d4e5f\nfamily: oom\n")  # edited after hash
    with pytest.raises(heldout.HeldoutError, match="MISMATCH"):
        heldout.reveal(src, out, tmp_path / "s", tmp_path / "g")
    (src / "hx-3d4e5f.yaml").unlink()  # or removed
    with pytest.raises(heldout.HeldoutError, match="missing"):
        heldout.verify(src, out)


def test_committed_hash_file_matches_private_files_when_present():
    from faults import paths

    if not paths.HELDOUT_HASH_FILE.exists() or not any(paths.HELDOUT_DIR.glob("*.yaml")):
        pytest.skip("held-out files or hash not present on this machine")
    heldout.verify(paths.HELDOUT_DIR)


def test_hash_salts_every_file_once(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "h.sha256"
    _make(src)
    first = heldout.write_hash_file(src, out)
    texts = {p: p.read_text() for p in src.rglob("*.yaml")}
    assert all(
        t.startswith(heldout.NONCE_PREFIX) and len(t.split("\n")[0]) == 9 + 32
        for t in texts.values()
    )
    assert heldout.write_hash_file(src, out) == first  # idempotent: no second nonce
    import yaml

    assert yaml.safe_load(texts[src / "hx-0a1b2c.yaml"])["id"] == "hx-0a1b2c"  # still YAML


def test_code_hash_detects_injector_changes(tmp_path):
    import shutil

    from faults import paths

    fake = tmp_path / "faults"
    shutil.copytree(paths.FAULTS_DIR, fake, ignore=shutil.ignore_patterns("heldout", ".runs"))
    before = heldout.code_hash(fake)
    (fake / "families" / "oom.py").write_text((fake / "families" / "oom.py").read_text() + "#\n")
    assert heldout.code_hash(fake) != before
    (fake / "suite" / "train" / "oom-cart-fast.yaml").write_text("changed: true\n")
    out = tmp_path / "h.sha256"
    out.write_text(f"x  hx-000000.yaml\ny  ALL\n{heldout.code_hash(fake)}  CODE\n")
    assert not heldout.code_changed(out, fake)  # specs aren't code
