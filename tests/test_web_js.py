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


def test_no_top_level_name_is_declared_twice():
    # lib.js and app.js share one global scope: a second `function x` silently replaces
    # the first (a const would at least throw), which once broke the site picker.
    import re
    from collections import Counter
    names = Counter()
    for f in ("lib.js", "app.js"):
        for m in re.finditer(r"^(?:async\s+)?function\s+(\w+)|^(?:const|let|var)\s+(\w+)\s*=",
                             (ROOT / "web" / f).read_text(), re.M):
            names[m.group(1) or m.group(2)] += 1
    assert not [n for n, k in names.items() if k > 1]
