"""Static assets for the widget: they exist, avoid unsafe DOM writes and pass the JS tests."""

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "motorvarmare" / "web" / "static"
FORBIDDEN = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|setAttribute\(\s*[\"']style[\"']")
TIMEPICKER = STATIC / "vendor" / "vanilla-js-timepicker-0.2.2"
# dist/ from the npm tarball, byte for byte (see the README in that folder). A change here
# means the vendored code changed: read the new version in full before updating these.
TIMEPICKER_SHA256 = {
    "timepicker.esm.js": "aabce91a09f95e738247bd64f171aacdc97f4bb0f27c037844d7fca478944c5b",
    "timepicker.css": "a0b1ab2827459a6be88ef1208999b7ce2327d31b45366bfeb2bcd6e759fa7fc6",
}


def test_widget_assets_exist():
    for name in ("widget.js", "daylabel.js", "booking.js", "bookbox.js", "widget.css",
                 "timepicker.js", "timepicker-theme.css"):
        assert (STATIC / name).is_file(), name
    assert (TIMEPICKER / "LICENSE").is_file()


def test_static_js_never_uses_inner_html():
    for path in STATIC.glob("*.js"):
        assert not FORBIDDEN.search(path.read_text(encoding="utf-8")), path.name


def test_vendored_timepicker_is_pinned():
    for name, digest in TIMEPICKER_SHA256.items():
        assert hashlib.sha256((TIMEPICKER / name).read_bytes()).hexdigest() == digest, name


def test_vendored_timepicker_inner_html_is_only_its_static_arrows():
    # The one allowed exception: the picker's up/down buttons get constant SVG strings.
    lines = (TIMEPICKER / "timepicker.esm.js").read_text(encoding="utf-8").splitlines()
    hits = [line.strip() for line in lines if FORBIDDEN.search(line)]
    assert hits == ["upBtn.innerHTML = SVG_ARROW_UP;", "downBtn.innerHTML = SVG_ARROW_DOWN;"]


def test_daylabel_node_tests_pass():
    result = subprocess.run(["node", "--test", "tests/js"], cwd=ROOT, capture_output=True,
                            text=True)
    assert result.returncode == 0, result.stdout + result.stderr
