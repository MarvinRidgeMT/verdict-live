from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from faults import heldout, paths


def _make(root: Path) -> None:
    (root / "ground_truth").mkdir(parents=True)
    (root / "hx-0a1b2c.yaml").write_text("id: hx-0a1b2c\nfamily: oom\n")
    (root / "hx-3d4e5f.yaml").write_text("id: hx-3d4e5f\nfamily: bad_probe\n")
    (root / "ground_truth" / "hx-0a1b2c.yaml").write_text("id: hx-0a1b2c\n")


def test_hash_file_has_per_file_lines_and_summary_comments(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "heldout.sha256"
    _make(src)
    total = heldout.write_hash_file(src, out)
    lines = out.read_text().splitlines()
    assert len(lines) == 5
    assert lines[-2] == f"# ALL {total}" and lines[-1].startswith("# CODE ")
    assert heldout.read_hash_file(out)["ALL"] == total
    assert heldout.listed_spec_count(out) == 2  # ground truth isn't a spec


def test_p10_guard_reads_our_hash_file_as_files_only(tmp_path):
    """scripts/guards reads faults/heldout.sha256 in sha256sum format; ALL/CODE must not look
    like files, or `make reveal-heldout` would report them missing."""
    sys.path.insert(0, str(paths.REPO_ROOT / "scripts" / "guards"))
    try:
        import guardlib
    finally:
        sys.path.pop(0)
    src, out = tmp_path / "heldout", tmp_path / "heldout.sha256"
    _make(src)
    heldout.write_hash_file(src, out)
    manifest = guardlib.Manifest.parse(out.read_text())
    assert set(manifest.by_path) == {
        "faults/heldout/hx-0a1b2c.yaml",
        "faults/heldout/hx-3d4e5f.yaml",
        "faults/heldout/ground_truth/hx-0a1b2c.yaml",
    }


def test_heldout_hash_names_are_opaque(tmp_path):
    src = tmp_path / "heldout"
    _make(src)
    (src / "oom-cart-b.yaml").write_text("id: oom-cart-b\n")
    with pytest.raises(heldout.HeldoutError, match="not opaque"):
        heldout.write_hash_file(src, tmp_path / "h.sha256")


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
    assert yaml.safe_load(texts[src / "hx-0a1b2c.yaml"])["id"] == "hx-0a1b2c"  # still YAML


def test_verify_fails_loudly_on_any_change(tmp_path):
    src, out = tmp_path / "heldout", tmp_path / "h.sha256"
    _make(src)
    heldout.write_hash_file(src, out)
    heldout.verify(src, out)
    (src / "hx-3d4e5f.yaml").write_text("id: hx-3d4e5f\nfamily: oom\n")  # edited after hash
    with pytest.raises(heldout.HeldoutError, match="MISMATCH"):
        heldout.verify(src, out)
    (src / "hx-3d4e5f.yaml").unlink()  # or removed
    with pytest.raises(heldout.HeldoutError, match="missing"):
        heldout.verify(src, out)


def test_code_hash_detects_injector_changes_but_not_specs(tmp_path):
    import shutil

    fake = tmp_path / "faults"
    shutil.copytree(paths.FAULTS_DIR, fake, ignore=shutil.ignore_patterns("heldout", ".runs"))
    before = heldout.code_hash(fake)
    for rel in ("families/oom.py", "vocab.py", "causes.yaml"):
        f = fake / rel
        original = f.read_text()
        f.write_text(original + "#\n")
        assert heldout.code_hash(fake) != before, rel
        f.write_text(original)
    (fake / "suite" / "train" / "oom-cart-fast.yaml").write_text("changed: true\n")
    (fake / "tests" / "test_core.py").write_text("# edited\n")
    assert heldout.code_hash(fake) == before  # specs and tests aren't code
    out = tmp_path / "h.sha256"
    out.write_text(f"x  hx-000000.yaml\n# ALL y\n# CODE {before}\n")
    assert not heldout.code_changed(out, fake)


def test_committed_hash_file_matches_private_files_when_present():
    if not paths.HELDOUT_HASH_FILE.exists() or not any(paths.HELDOUT_DIR.glob("*.yaml")):
        pytest.skip("held-out files or hash not present on this machine")
    heldout.verify(paths.HELDOUT_DIR)
