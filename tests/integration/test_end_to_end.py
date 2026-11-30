"""The whole chain: simulator -> core -> web, via HTTP like the browser."""

import http.cookiejar
import json
import time
import urllib.error
import urllib.request

import pytest

from integration.broker import wait_until

pytestmark = pytest.mark.integration

WIDGET_PW = "widget"
ADMIN_PW = "admin"


class Browser:
    """HTTP client with cookies. Origin is set the way the browser does on a same-origin fetch."""

    def __init__(self, base: str):
        self.base = base
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Content-Type": "application/json", "Origin": self.base})
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def get(self, path: str):
        return self.request("GET", path)

    def post(self, path: str, body: dict):
        return self.request("POST", path, body)

    def login(self) -> None:
        status, _ = self.post("/login", {"password": ADMIN_PW})
        assert status == 200

    def admin_state(self) -> dict:
        status, body = self.get("/admin/api/state")
        assert status == 200
        return body

    def plug_status(self, plug_id: str) -> dict | None:
        _, body = self.get("/api/status")
        return next((p for p in body["plugs"] or [] if p["id"] == plug_id), None)

    def wait_plug(self, plug_id: str, pred, timeout: float = 10.0) -> dict:
        found = []

        def check() -> bool:
            p = self.plug_status(plug_id)
            if p is not None and pred(p):
                found.append(p)
                return True
            return False

        assert wait_until(check, timeout), f"the plug never became right: {self.plug_status(plug_id)}"
        return found[-1]

    def adopt(self, prefix: str, name: str) -> str:
        def discovered() -> bool:
            state = self.admin_state()["state"] or {}
            return any(d["prefix"] == prefix for d in state.get("discovered", []))

        assert wait_until(discovered, 10), "the plug was not discovered"
        status, body = self.post("/admin/api/command",
                                 {"action": "adopt", "prefix": prefix, "name": name})
        assert (status, body) == (200, {"ok": True})
        config = self.admin_state()["config"]
        return next(p["id"] for p in config["plugs"] if p["prefix"] == prefix)


@pytest.fixture
def browser(core_proc, sim, web_proc):
    b = Browser(web_proc.base)
    b.login()
    # A retained state does not count as fresh: wait for the first regular publish.
    assert wait_until(lambda: (s := b.admin_state())["core_online"] and not s["stale"], 10)
    return b


def widget_on(browser: Browser, plug_id: str):
    return browser.post(f"/api/plug/{plug_id}/on", {"password": WIDGET_PW})


def test_discover_adopt_widget_on(browser, sim):
    prefix = sim.prefixes[0]
    plug_id = browser.adopt(prefix, "SE-ABC")
    browser.wait_plug(plug_id, lambda p: p["reachable"])

    assert widget_on(browser, plug_id) == (200, {"ok": True})
    started = time.monotonic()
    browser.wait_plug(plug_id, lambda p: p["output"] is True, timeout=2)
    assert time.monotonic() - started < 2
    assert sim.get(prefix)["output"] is True

    # The plug's prefix must never leak in the public status.
    _, status = browser.get("/api/status")
    assert prefix not in json.dumps(status)


def test_auto_off_off_still_turns_on(browser, sim):
    prefix = sim.prefixes[2]
    sim.set_mode(prefix, "auto_off_off")
    plug_id = browser.adopt(prefix, "Utan timer")
    p = browser.wait_plug(plug_id, lambda p: p["reachable"] and p["auto_off_ok"] is False)
    assert p["auto_off_ok"] is False

    assert widget_on(browser, plug_id) == (200, {"ok": True})
    browser.wait_plug(plug_id, lambda p: p["output"] is True)
    assert sim.get(prefix)["output"] is True


def test_unreachable_within_limits(browser, sim):
    prefix = sim.prefixes[1]
    plug_id = browser.adopt(prefix, "Tyst")
    browser.wait_plug(plug_id, lambda p: p["reachable"])

    sim.set_mode(prefix, "silent")
    # PLUG_SILENCE_SECONDS + PLUG_REPLY_SECONDS = 4 s, plus margin.
    browser.wait_plug(plug_id, lambda p: p["reachable"] is False, timeout=10)
    status, body = widget_on(browser, plug_id)
    assert (status, body["error"]) == (409, "unreachable")


def test_core_stopped_gives_stale_503(browser, sim, core_proc):
    prefix = sim.prefixes[0]
    plug_id = browser.adopt(prefix, "SE-ABC")
    browser.wait_plug(plug_id, lambda p: p["reachable"])

    core_proc.stop()

    def stale() -> bool:
        _, body = browser.get("/api/status")
        return body["stale"] or not body["core_online"]

    assert wait_until(stale, 10)
    status, body = widget_on(browser, plug_id)
    assert (status, body["error"]) == (503, "stale")
    assert sim.get(prefix)["output"] is False
