"""Static assets for the widget: they exist, avoid unsafe DOM writes and pass the JS tests."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "motorvarmare" / "web" / "static"
FORBIDDEN = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|setAttribute\(\s*[\"']style[\"']")


def test_widget_assets_exist():
    for name in ("widget.js", "daylabel.js", "widget.css"):
        assert (STATIC / name).is_file(), name


def test_static_js_never_uses_inner_html():
    for path in STATIC.glob("*.js"):
        assert not FORBIDDEN.search(path.read_text(encoding="utf-8")), path.name


def test_daylabel_node_tests_pass():
    result = subprocess.run(["node", "--test", "tests/js"], cwd=ROOT, capture_output=True,
                            text=True)
    assert result.returncode == 0, result.stdout + result.stderr
