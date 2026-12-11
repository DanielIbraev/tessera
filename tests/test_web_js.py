"""The console's JavaScript: every file parses, and the pure helpers' tests pass
(tests/js, Node's own test runner). Skipped where Node isn't installed."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is not installed")


@pytest.mark.parametrize("name", ["lib.js", "app.js", "intro.js"])
def test_script_parses(name):
    r = subprocess.run([NODE, "--check", str(ROOT / "web" / name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_helpers():
    files = sorted(str(p) for p in (ROOT / "tests" / "js").glob("*.test.mjs"))
    r = subprocess.run([NODE, "--test", *files], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_page_loads_lib_before_app():
    html = (ROOT / "web" / "index.html").read_text()
    assert html.index("/static/lib.js") < html.index("/static/app.js")
