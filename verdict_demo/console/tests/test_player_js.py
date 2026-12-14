"""The console's JavaScript: node runs player.test.js, and every inline script must parse.

Skipped when node isn't installed (the console itself needs no node).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "site"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def test_player_unit_tests_pass():
    out = subprocess.run(
        [NODE, "--test", str(HERE / "player.test.js")],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_every_script_on_the_page_parses(tmp_path):
    html = (SITE / "index.html").read_text()
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(scripts) >= 2
    files = [SITE / "player.js", SITE / "rig.js"]
    for i, body in enumerate(scripts):
        f = tmp_path / f"inline-{i}.js"
        f.write_text(body)
        files.append(f)
    for f in files:
        out = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, f"{f.name}: {out.stderr}"
