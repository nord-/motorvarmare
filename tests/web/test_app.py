"""The web app: routes, status codes, password flow, session and security headers."""

import asyncio
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from helpers import FakeClock
from motorvarmare.contracts import (ACTION_FIELDS, ERROR_MESSAGES, Command, Config, MwBooking,
                                    MwObject, MyweblogData, Reply, encode, to_iso)
from motorvarmare.settings import DEFAULT_FRAME_ANCESTORS, WebSettings
from motorvarmare.web.app import ERROR_STATUS, MAX_BODY_BYTES, WIDGET_BUCKET, create_app
from motorvarmare.web.auth import PasswordChecker, hash_password
from motorvarmare.web.ratelimit import RateLimiter, client_key
from web.fakes import FakeBus, sample_config, sample_state

WIDGET_PW = "widget-lösen"
ADMIN_PW = "admin-lösen"
WIDGET_HASH = hash_password(WIDGET_PW)
ADMIN_HASH = hash_password(ADMIN_PW)
BASE = "https://testserver"
ORIGIN = {"Origin": BASE}
CLIENT = ("203.0.113.5", 1234)
PUBLIC_URL = "https://motorvarmare.example.ts.net"
TEMPLATES = Path(__file__).parents[2] / "src" / "motorvarmare" / "web" / "templates"


def make_settings(admin_hash: str = ADMIN_HASH) -> WebSettings:
    return WebSettings(mqtt_host="h", mqtt_port=1883, mqtt_user="web", mqtt_password="pw",
                       widget_password_hash=WIDGET_HASH, admin_password_hash=admin_hash,
                       session_secret="dev-hemlighet", public_url=PUBLIC_URL,
                       host="127.0.0.1", port=8080, cookie_secure=True,
                       frame_ancestors=DEFAULT_FRAME_ANCESTORS, state_stale_seconds=90)


class FastChecker:
    """Fast stand-in for argon2 in tests that only exercise the block."""

    def __init__(self, password: str, error: Exception | None = None):
        self._password = password
        self.error = error

    async def verify(self, pw: str) -> bool:
        if self.error is not None:
            raise self.error
        return pw == self._password


class Env:
    def __init__(self, bus=None, admin_hash=ADMIN_HASH, widget_checker=None, admin_checker=None):
        self.bus = bus if bus is not None else FakeBus(sample_state(), sample_config())
        self.clock = FakeClock()
        self.limiter = RateLimiter(self.clock)
        self.sleeps: list[float] = []
        self.app = create_app(
            make_settings(admin_hash), self.bus, self.limiter,
            widget_checker or PasswordChecker(WIDGET_HASH),
            admin_checker or PasswordChecker(admin_hash), self.clock, sleep=self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def client(self, host: str = CLIENT[0], **kw) -> TestClient:
        return TestClient(self.app, base_url=BASE, client=(host, CLIENT[1]), **kw)


def widget_on(c: TestClient, password=WIDGET_PW, plug="p1", action="on"):
    return c.post(f"/api/plug/{plug}/{action}", json={"password": password})


def login(c: TestClient, password=ADMIN_PW):
    return c.post("/login", json={"password": password}, headers=ORIGIN)


# --- /api/status ---------------------------------------------------------------

def test_api_status_never_leaks():
    env = Env()
    with env.client() as c:
        r = c.get("/api/status")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"core_online", "stale", "plugs"}
    assert [p["id"] for p in body["plugs"]] == ["p1", "p2", "p3", "p4"]
    for word in ("prefix", "rssi", "fw", "discovered", "device_id", "last_seen", "fake-"):
        assert word not in r.text
    assert body["plugs"][0]["auto_off_at"] == "2026-11-29T13:32:00Z"


def _state_with_departures(**kw):
    state = sample_state()
    return replace(state, plugs=tuple(replace(p, **kw.get(p.id, {})) for p in state.plugs))


def test_api_status_plug_keys_are_exactly():
    state = _state_with_departures(p1=dict(
        next_departure_at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC), next_booking_id=11))
    env = Env(FakeBus(state, sample_config(), myweblog=_myweblog()))
    with env.client() as c:
        r = c.get("/api/status")
    expected = {"id", "name", "reachable", "output", "apower", "low_power", "auto_off_ok",
                "auto_off_delay", "auto_off_at", "next_on_at", "departure_at",
                "next_departure_at", "next_departure_source"}
    for plug in r.json()["plugs"]:
        assert set(plug) == expected
    for word in ("next_booking_id", "booker", "booking_type", "Test Pilot", "Flight"):
        assert word not in r.text


def test_api_status_next_departure_source():
    state = _state_with_departures(
        p1=dict(next_departure_at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC), next_booking_id=11),
        p2=dict(next_departure_at=datetime(2026, 11, 30, 10, 0, tzinfo=UTC)))
    env = Env(FakeBus(state, sample_config()))
    with env.client() as c:
        plugs = {p["id"]: p for p in c.get("/api/status").json()["plugs"]}
    assert plugs["p1"]["next_departure_at"] == "2026-11-30T09:00:00Z"
    assert plugs["p1"]["next_departure_source"] == "myweblog"
    assert plugs["p2"]["next_departure_at"] == "2026-11-30T10:00:00Z"
    assert plugs["p2"]["next_departure_source"] == "manual"
    assert plugs["p3"]["next_departure_at"] is None
    assert plugs["p3"]["next_departure_source"] is None


def _config_with_departures(**departures):
    config = sample_config()
    return Config(tuple(replace(p, departure_at=departures.get(p.id)) for p in config.plugs),
                  config.low_power)


def test_api_status_departure_at_active_and_passed():
    # FakeClock now is 2026-11-29 07:00Z; a departure counts until 1 h after it.
    config = _config_with_departures(
        p1=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        p2=datetime(2026, 11, 29, 5, 30, tzinfo=UTC),
        p3=datetime(2026, 11, 29, 6, 30, tzinfo=UTC))
    env = Env(FakeBus(sample_state(), config))
    with env.client() as c:
        plugs = {p["id"]: p["departure_at"] for p in c.get("/api/status").json()["plugs"]}
    assert plugs == {"p1": "2026-11-29T09:00:00Z", "p2": None, "p3": "2026-11-29T06:30:00Z",
                     "p4": None}


def test_api_status_departure_at_null_without_config():
    env = Env(FakeBus(sample_state(), None))
    with env.client() as c:
        plugs = c.get("/api/status").json()["plugs"]
    assert all(p["departure_at"] is None for p in plugs)


def test_api_status_plugs_null_without_state():
    env = Env(FakeBus(None, None))
    with env.client() as c:
        body = c.get("/api/status").json()
    assert body == {"core_online": True, "stale": True, "plugs": None}


def test_api_status_no_store():
    env = Env()
    with env.client() as c:
        r = c.get("/api/status")
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("core_online,stale", [(True, False), (False, False), (True, True)])
def test_api_status_stale_and_core_online(core_online, stale):
    env = Env(FakeBus(sample_state(), sample_config(), core_online=core_online, stale=stale))
    with env.client() as c:
        body = c.get("/api/status").json()
    assert body["core_online"] is core_online
    assert body["stale"] is stale


def test_lifespan_starts_and_stops_bus():
    env = Env()
    with env.client():
        assert env.bus.started
    assert env.bus.stopped


# --- widget commands ------------------------------------------------------------

def test_widget_command_ok():
    env = Env()
    with env.client() as c:
        r = c.post("/api/plug/p2/off", json={"password": WIDGET_PW, "extra": 1})
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert env.bus.sent == [("off", {"plug": "p2"})]
    assert r.headers["cache-control"] == "no-store"


def test_switch_logged_with_source_and_address(caplog):
    env = Env()
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        c.post("/api/plug/p2/off", json={"password": WIDGET_PW})
        login(c)
        c.post("/admin/api/command", json={"action": "on", "plug": "p1"}, headers=ORIGIN)
        c.post("/admin/api/command", json={"action": "on", "plug": "nope"}, headers=ORIGIN)
        c.post("/admin/api/command", json={"action": "rename", "plug": "p1", "name": "X"},
               headers=ORIGIN)
    lines = [r.getMessage() for r in caplog.records if "switched" in r.getMessage()]
    assert lines == [
        f"Plug SE-DEF switched off from widget by {CLIENT[0]}",
        f"Plug SE-ABC switched on from admin by {CLIENT[0]}",
        f"Plug nope switched on from admin by {CLIENT[0]}",
    ]


def widget_book(c: TestClient, body, plug="p1"):
    return c.post(f"/api/plug/{plug}/book", json=body)


def test_widget_book_ok_and_logged(caplog):
    env = Env()
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        r = widget_book(c, {"password": WIDGET_PW, "departure_at": "2026-12-02T08:00:00Z"})
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert env.bus.sent == [("book", {"plug": "p1",
                                      "departure_at": datetime(2026, 12, 2, 8, 0, tzinfo=UTC)})]
    lines = [r.getMessage() for r in caplog.records if "booked" in r.getMessage()]
    assert lines == [f"Plug SE-ABC booked for 2026-12-02 09:00 from widget by {CLIENT[0]}"]


def test_widget_book_null_removes_and_logged(caplog):
    env = Env()
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        r = widget_book(c, {"password": WIDGET_PW, "departure_at": None})
    assert r.status_code == 200
    assert env.bus.sent == [("book", {"plug": "p1", "departure_at": None})]
    lines = [r.getMessage() for r in caplog.records if "booking" in r.getMessage()]
    assert lines == [f"Plug SE-ABC booking removed from widget by {CLIENT[0]}"]


@pytest.mark.parametrize("body", [
    {"password": WIDGET_PW},
    {"password": WIDGET_PW, "departure_at": "x"},
    {"password": WIDGET_PW, "departure_at": "2026-12-02T08:00:00.000Z"},
    {"password": WIDGET_PW, "departure_at": 5},
])
def test_widget_book_missing_or_bad_departure_400(body):
    env = Env()
    with env.client() as c:
        r = widget_book(c, body)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert env.bus.sent == []


def test_widget_book_wrong_password_401():
    env = Env()
    with env.client() as c:
        r = widget_book(c, {"password": "nope", "departure_at": None})
    assert r.status_code == 401
    assert env.bus.sent == []


def test_widget_book_invalid_reply_keeps_core_message(caplog):
    env = Env(bus=FakeBus(sample_state(), sample_config(),
                          reply=Reply.error_of("invalid", "Pick a departure within 7 days")))
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        r = widget_book(c, {"password": WIDGET_PW, "departure_at": "2026-12-20T08:00:00Z"})
    assert r.status_code == 400
    assert r.json() == {"ok": False, "error": "invalid",
                        "message": "Pick a departure within 7 days"}
    assert not [r for r in caplog.records if "booked" in r.getMessage()]


def admin_book(c, departure_at, plug="p1"):
    return c.post("/admin/api/command",
                  json={"action": "book", "plug": plug, "departure_at": departure_at},
                  headers=ORIGIN)


def test_admin_command_book_forwarded_with_time_and_null():
    env = Env()
    with env.client() as c:
        login(c)
        assert admin_book(c, "2026-12-02T08:00:00Z").status_code == 200
        assert admin_book(c, None).status_code == 200
    assert env.bus.sent == [
        ("book", {"plug": "p1", "departure_at": datetime(2026, 12, 2, 8, 0, tzinfo=UTC)}),
        ("book", {"plug": "p1", "departure_at": None}),
    ]
    # The forwarded values must be encodable as a wire command.
    for _, fields in env.bus.sent:
        encode(Command("c", datetime(2026, 12, 1, tzinfo=UTC), "book", **fields))


@pytest.mark.parametrize("value", ["x", "2026-12-02T08:00:00.000Z", 5])
def test_admin_command_book_bad_time_400(value):
    env = Env()
    with env.client() as c:
        login(c)
        r = admin_book(c, value)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert env.bus.sent == []


def test_admin_book_logged_from_admin(caplog):
    env = Env()
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        login(c)
        admin_book(c, "2026-12-02T08:00:00Z")
        admin_book(c, None)
    lines = [r.getMessage() for r in caplog.records if "booking" in r.getMessage()
             or "booked" in r.getMessage()]
    assert lines == [f"Plug SE-ABC booked for 2026-12-02 09:00 from admin by {CLIENT[0]}",
                     f"Plug SE-ABC booking removed from admin by {CLIENT[0]}"]


def test_failed_switch_not_logged_as_switched(caplog):
    env = Env(bus=FakeBus(sample_state(), sample_config(), reply=Reply.error_of("timeout")))
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        c.post("/api/plug/p2/on", json={"password": WIDGET_PW})
    assert not [r for r in caplog.records if "switched" in r.getMessage()]


def test_widget_wrong_password_401():
    env = Env()
    with env.client() as c:
        r = widget_on(c, password="fel")
    assert r.status_code == 401
    assert r.json()["ok"] is False
    assert env.bus.sent == []
    assert 1.0 in env.sleeps


def test_admin_password_rejected_in_widget():
    env = Env()
    with env.client() as c:
        assert widget_on(c, password=ADMIN_PW).status_code == 401
    assert env.bus.sent == []


def test_widget_password_rejected_in_login():
    env = Env()
    with env.client() as c:
        assert login(c, password=WIDGET_PW).status_code == 401
        assert c.get("/admin", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("body", [b"{trasig", b"[]", b'{"password": 5}', b"{}",
                                  b'"password"'])
def test_widget_invalid_body_400(body):
    env = Env()
    with env.client() as c:
        r = c.post("/api/plug/p1/on", content=body,
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert env.bus.sent == []


def test_widget_unknown_action_404():
    env = Env()
    with env.client() as c:
        assert widget_on(c, action="remove").status_code == 404
    assert env.bus.sent == []


def test_widget_block_after_five_fails():
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    with env.client() as c:
        for _ in range(5):
            assert widget_on(c, password="fel").status_code == 401
        r = widget_on(c)
        assert r.status_code == 429
        assert r.json()["ok"] is False
        env.clock.advance(61)
        assert widget_on(c).status_code == 200


def test_other_ip_not_blocked():
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    with env.client() as c:
        for _ in range(5):
            widget_on(c, password="fel")
        assert widget_on(c).status_code == 429
    with env.client("198.51.100.7") as other:
        assert widget_on(other).status_code == 200


def test_inflight_released_after_failure():
    checker = FastChecker(WIDGET_PW, error=RuntimeError("argon2 failed"))
    env = Env(widget_checker=checker)
    with env.client(raise_server_exceptions=False) as c:
        assert widget_on(c).status_code == 500
        checker.error = None
        assert widget_on(c, password="fel").status_code == 401
        assert widget_on(c).status_code == 200
        # The exception and a wrong password count as two failures: three more block.
        for _ in range(3):
            assert widget_on(c, password="fel").status_code == 401
        assert widget_on(c).status_code == 429


def test_unhandled_error_is_json_500_with_security_headers():
    env = Env(widget_checker=FastChecker(WIDGET_PW, error=RuntimeError("argon2 failed")))
    with env.client(raise_server_exceptions=False) as c:
        r = widget_on(c)
    assert r.status_code == 500
    assert r.json() == {"ok": False, "error": "internal", "message": ERROR_MESSAGES["internal"]}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"
    assert r.headers["content-security-policy"] == "default-src 'self'; frame-ancestors 'none'"
    assert r.headers["cache-control"] == "no-store"


def _http_scope(path: str, body: bytes) -> dict:
    return {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "https", "path": path, "raw_path": path.encode(),
            "query_string": b"", "root_path": "", "client": CLIENT,
            "server": ("testserver", 443),
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode())]}


def test_cancelled_verify_counts_as_failure_and_releases_inflight():
    class BlockingChecker:
        def __init__(self):
            self.started: asyncio.Event | None = None

        async def verify(self, pw: str) -> bool:
            self.started.set()
            await asyncio.Event().wait()   # blocks until the call is cancelled
            return True

    checker = BlockingChecker()
    env = Env(widget_checker=checker)
    body = json.dumps({"password": WIDGET_PW}).encode()

    async def run():
        checker.started = asyncio.Event()
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            pass

        task = asyncio.create_task(env.app(_http_scope("/api/plug/p1/on", body), receive, send))
        await checker.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    key = client_key(CLIENT[0])
    # The in-progress attempt is released: the same address may start again.
    for _ in range(4):
        assert env.limiter.begin(WIDGET_BUCKET, key) is not None
        env.limiter.end(WIDGET_BUCKET, key, failed=True)
    # The abort counted as failed: 1 + 4 = 5 triggers the block.
    assert env.limiter.begin(WIDGET_BUCKET, key) is None
    assert env.bus.sent == []


def _big_password_body() -> bytes:
    return json.dumps({"password": "a" * (MAX_BODY_BYTES + 1)}).encode()


@pytest.mark.parametrize("path,headers", [("/api/plug/p1/on", {}), ("/login", ORIGIN)])
def test_oversized_body_400_content_length(path, headers):
    env = Env(widget_checker=FastChecker(WIDGET_PW), admin_checker=FastChecker(ADMIN_PW))
    with env.client() as c:
        r = c.post(path, content=_big_password_body(),
                   headers={**headers, "Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert env.sleeps == []


@pytest.mark.parametrize("path,headers", [("/api/plug/p1/on", {}), ("/login", ORIGIN)])
def test_oversized_body_400_chunked(path, headers):
    env = Env(widget_checker=FastChecker(WIDGET_PW), admin_checker=FastChecker(ADMIN_PW))
    big = _big_password_body()
    chunks = (big[i:i + 1000] for i in range(0, len(big), 1000))
    with env.client() as c:
        r = c.post(path, content=chunks,
                   headers={**headers, "Content-Type": "application/json"})
    assert "content-length" not in r.request.headers
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert env.sleeps == []


def test_bad_content_length_400():
    env = Env()
    with env.client() as c:
        r = c.post("/api/plug/p1/on", content=b"{}",
                   headers={"Content-Type": "application/json", "Content-Length": "x"})
    assert r.status_code == 400


def test_chunked_small_body_ok():
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    body = json.dumps({"password": WIDGET_PW}).encode()
    with env.client() as c:
        r = c.post("/api/plug/p1/on", content=iter([body[:5], body[5:]]),
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 200


def test_deeply_nested_json_400(monkeypatch):
    # Under the 4 KiB cap Python 3.13's json parser handles the depth, but RecursionError
    # (e.g. if the cap is raised) should still give 400, not 500.
    real_loads = json.loads
    nested = b"[" * 2000 + b"]" * 2000

    def loads(raw, *args, **kw):
        if raw == nested:
            raise RecursionError("too deep")
        return real_loads(raw, *args, **kw)

    monkeypatch.setattr(json, "loads", loads)
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    with env.client() as c:
        r = c.post("/api/plug/p1/on", content=nested,
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"


def test_admin_command_oversized_body_400():
    env = Env()
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/command",
                   json={"action": "rename", "plug": "p1", "name": "x" * MAX_BODY_BYTES},
                   headers=ORIGIN)
    assert r.status_code == 400
    assert env.bus.sent == []


def _attack(env: Env, path: str, headers=None):
    """31 failed attempts from 7 addresses (5 per address), over the global limit 30."""
    for i in range(31):
        c = env.client(f"192.0.2.{i // 5 + 10}")
        r = c.post(path, json={"password": "fel"}, headers=headers)
        assert r.status_code == 401


def test_widget_attack_does_not_delay_login():
    env = Env(widget_checker=FastChecker(WIDGET_PW), admin_checker=FastChecker(ADMIN_PW))
    _attack(env, "/api/plug/p1/on")
    with env.client() as c:
        env.sleeps.clear()
        assert login(c).status_code == 200
        assert 2.0 not in env.sleeps
        env.sleeps.clear()
        assert widget_on(c).status_code == 200
        assert env.sleeps == [2.0]


def test_login_attack_does_not_delay_widget():
    env = Env(widget_checker=FastChecker(WIDGET_PW), admin_checker=FastChecker(ADMIN_PW))
    _attack(env, "/login", headers=ORIGIN)
    with env.client() as c:
        env.sleeps.clear()
        assert widget_on(c).status_code == 200
        assert 2.0 not in env.sleeps
        env.sleeps.clear()
        assert login(c).status_code == 200
        assert env.sleeps == [2.0]


@pytest.mark.parametrize("code", sorted(ERROR_STATUS))
def test_widget_error_mapping(code):
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    env.bus.reply = Reply.error_of(code)
    with env.client() as c:
        r = widget_on(c)
    assert r.status_code == ERROR_STATUS[code]
    assert r.json() == {"ok": False, "error": code, "message": ERROR_MESSAGES[code]}


def test_error_status_table():
    assert ERROR_STATUS == {"invalid": 400, "unknown_plug": 404, "unreachable": 409,
                            "internal": 500, "stale": 503, "timeout": 504}


def test_widget_internal_keeps_plug_message():
    env = Env(widget_checker=FastChecker(WIDGET_PW))
    env.bus.reply = Reply.error_of("internal", "Plug replied: error")
    with env.client() as c:
        r = widget_on(c)
    assert r.status_code == 500
    assert r.json()["message"] == "Plug replied: error"


@pytest.mark.parametrize("core_online,stale", [(False, False), (True, True)])
def test_widget_503_when_core_offline(core_online, stale):
    env = Env(FakeBus(sample_state(), sample_config(), core_online=core_online, stale=stale),
              widget_checker=FastChecker(WIDGET_PW))
    with env.client() as c:
        r = widget_on(c)
    assert r.status_code == 503
    assert r.json()["error"] == "stale"
    assert env.bus.sent == []


# --- login and admin ------------------------------------------------------------

def test_login_sets_session_and_admin_200():
    env = Env()
    with env.client() as c:
        r = login(c)
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie
        assert "max-age=2592000" in cookie
        assert ADMIN_HASH not in c.cookies.get("session", "")
        admin = c.get("/admin")
        assert admin.status_code == 200
        assert "/static/admin.js" in admin.text


def test_login_page_and_widget_page_render():
    env = Env()
    with env.client() as c:
        assert "/static/login.js" in c.get("/login").text
        widget = c.get("/widget")
        assert widget.status_code == 200
        assert "/static/widget.js" in widget.text


def test_time_picker_module_is_served_as_javascript():
    # Module scripts are refused unless served with a JavaScript type (and nosniff is set).
    env = Env()
    with env.client() as c:
        for path in ("/static/timepicker.js",
                     "/static/vendor/vanilla-js-timepicker-0.2.2/timepicker.esm.js"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert "javascript" in r.headers["content-type"], path
        assert '<script type="module" src="/static/timepicker.js">' in c.get("/widget").text


def test_admin_redirects_without_session():
    env = Env()
    with env.client() as c:
        r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


@pytest.mark.parametrize("method,path", [("GET", "/admin/api/state"),
                                         ("POST", "/admin/api/command")])
def test_admin_api_401_json_without_session(method, path):
    env = Env()
    with env.client() as c:
        r = c.request(method, path, json={"action": "on", "plug": "p1"}, headers=ORIGIN)
    assert r.status_code == 401
    assert r.json()["ok"] is False
    assert r.headers["cache-control"] == "no-store"
    assert env.bus.sent == []


def test_admin_state_contents():
    env = Env()
    with env.client() as c:
        login(c)
        r = c.get("/admin/api/state")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"core_online", "stale", "state_age_seconds", "public_url",
                         "state", "config", "myweblog"}
    assert body["public_url"] == PUBLIC_URL
    assert body["core_online"] is True and body["stale"] is False
    assert body["state_age_seconds"] == 5.0
    assert body["state"]["plugs"][0]["rssi"] == -60
    assert body["config"]["plugs"][0]["prefix"] == "fake-prefix-p1"


ATTEMPT = datetime(2026, 11, 29, 6, 59, 30, tzinfo=UTC)  # 30 s before the FakeClock's now


def _myweblog(last_attempt=ATTEMPT, error=None):
    objects = (MwObject(7, "SE-XAA", "C172", True), MwObject(8, None, None, False))
    bookings = (MwBooking(11, 7, datetime(2026, 11, 30, 9, 0, tzinfo=UTC), "Test Pilot", "Flight"),)
    return MyweblogData(last_attempt, last_attempt + timedelta(minutes=30), error,
                        last_attempt, objects, bookings)


def test_admin_state_myweblog_section():
    env = Env(FakeBus(sample_state(), sample_config(), myweblog=_myweblog(error="unavailable")))
    with env.client() as c:
        login(c)
        section = c.get("/admin/api/state").json()["myweblog"]
    assert section == {
        "online": True, "last_attempt_at": "2026-11-29T06:59:30Z",
        "fetched_at": "2026-11-29T06:59:30Z", "next_at": "2026-11-29T07:29:30Z",
        "error": "unavailable", "fetch_allowed": False,
        "objects": [{"id": 7, "registration": "SE-XAA", "type_designator": "C172",
                     "active": True},
                    {"id": 8, "registration": None, "type_designator": None, "active": False}]}


def test_admin_state_myweblog_section_without_data():
    env = Env(FakeBus(sample_state(), sample_config(), myweblog_online=False))
    with env.client() as c:
        login(c)
        section = c.get("/admin/api/state").json()["myweblog"]
    assert section == {"online": False, "last_attempt_at": None, "fetched_at": None,
                       "next_at": None, "error": None, "objects": None, "fetch_allowed": False}


def test_admin_state_fetch_allowed_60s():
    def allowed(online=True, **kw):
        env = Env(FakeBus(sample_state(), sample_config(), myweblog=_myweblog(**kw),
                          myweblog_online=online))
        with env.client() as c:
            login(c)
            return c.get("/admin/api/state").json()["myweblog"]["fetch_allowed"]
    now = datetime(2026, 11, 29, 7, 0, tzinfo=UTC)
    assert allowed(last_attempt=now - timedelta(seconds=59)) is False
    assert allowed(last_attempt=now - timedelta(seconds=60)) is True
    assert allowed(last_attempt=now - timedelta(seconds=60), online=False) is False
    env = Env(FakeBus(sample_state(), sample_config(), myweblog_online=True))
    with env.client() as c:
        login(c)
        assert c.get("/admin/api/state").json()["myweblog"]["fetch_allowed"] is True


def test_admin_state_next_booking_per_plug():
    state = _state_with_departures(p1=dict(next_booking_id=11), p2=dict(next_booking_id=99))
    env = Env(FakeBus(state, sample_config(), myweblog=_myweblog()))
    with env.client() as c:
        login(c)
        plugs = {p["id"]: p for p in c.get("/admin/api/state").json()["state"]["plugs"]}
    assert plugs["p1"]["next_booking"] == {"booker": "Test Pilot", "booking_type": "Flight"}
    assert plugs["p2"]["next_booking"] is None  # id not among the bookings
    assert plugs["p3"]["next_booking"] is None


def test_fetch_route_requires_session_and_origin():
    env = Env()
    with env.client() as c:
        assert c.post("/admin/api/myweblog/fetch", headers=ORIGIN).status_code == 401
        login(c)
        assert c.post("/admin/api/myweblog/fetch").status_code == 403
        r = c.post("/admin/api/myweblog/fetch", headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
    assert env.bus.fetches == 0


def test_fetch_route_publishes():
    env = Env()
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/myweblog/fetch", headers=ORIGIN)
        assert r.status_code == 200 and r.json() == {"ok": True}
        env.bus.fetch_ok = False
        r = c.post("/admin/api/myweblog/fetch", headers=ORIGIN)
    assert r.status_code == 500 and r.json()["error"] == "internal"
    assert env.bus.fetches == 2


@pytest.mark.parametrize("fields, valid", [
    ({"plug": "p1", "object_id": 7, "follow": True}, True),
    ({"plug": "p1", "object_id": 0, "follow": False}, True),
    ({"plug": "p1", "object_id": None, "follow": True}, True),
    ({"plug": "p1", "object_id": True, "follow": True}, False),
    ({"plug": "p1", "object_id": -1, "follow": True}, False),
    ({"plug": "p1", "object_id": "7", "follow": True}, False),
    ({"plug": "p1", "object_id": 7.0, "follow": True}, False),
    ({"plug": "p1", "follow": True}, False),
    ({"plug": "p1", "object_id": 7}, False),
    ({"plug": "p1", "object_id": 7, "follow": 1}, False),
    ({"plug": "p1", "object_id": 7, "follow": None}, False),
    ({"object_id": 7, "follow": True}, False),
])
def test_link_validation(fields, valid):
    env = Env()
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/command", json={"action": "link", **fields}, headers=ORIGIN)
    assert (r.status_code == 200) is valid
    assert len(env.bus.sent) == (1 if valid else 0)
    if valid:
        assert env.bus.sent[0] == ("link", fields)


def test_link_logged_without_names(caplog):
    env = Env()
    with caplog.at_level("INFO", logger="motorvarmare.web.app"), env.client() as c:
        login(c)
        c.post("/admin/api/command", headers=ORIGIN,
               json={"action": "link", "plug": "p1", "object_id": 7, "follow": False})
        c.post("/admin/api/command", headers=ORIGIN,
               json={"action": "link", "plug": "p2", "object_id": None, "follow": True})
    lines = [r.getMessage() for r in caplog.records if "link set" in r.getMessage()]
    assert lines == [
        "Plug SE-ABC link set: object 7, MyWeblog off from admin by 203.0.113.5",
        "Plug SE-DEF link set: object none, MyWeblog on from admin by 203.0.113.5"]


def test_admin_state_null_without_state():
    env = Env(FakeBus(None, None))
    with env.client() as c:
        login(c)
        body = c.get("/admin/api/state").json()
    assert body["state"] is None and body["config"] is None
    assert body["state_age_seconds"] is None and body["stale"] is True


def test_admin_command_requires_origin_403():
    env = Env()
    with env.client() as c:
        login(c)
        for headers in ({}, {"Origin": "https://evil.example"}):
            r = c.post("/admin/api/command", json={"action": "on", "plug": "p1"},
                       headers=headers)
            assert r.status_code == 403
    assert env.bus.sent == []


@pytest.mark.parametrize("body", [
    {"action": "on", "plug": "p1", "extra": "x"},
    {"action": "on"},
    {"action": "explode", "plug": "p1"},
    {"plug": "p1"},
    {"action": "rename", "plug": "p1", "name": 5},
    {"action": "reorder", "order": "p1"},
    {"action": "reorder", "order": ["p1", 2]},
    ["on"],
])
def test_admin_command_rejects_extra_fields_400(body):
    env = Env()
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/command", json=body, headers=ORIGIN)
        broken = c.post("/admin/api/command", content=b"{",
                        headers={**ORIGIN, "Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid"
    assert broken.status_code == 400
    assert env.bus.sent == []


@pytest.mark.parametrize("core_online,stale", [(False, False), (True, True)])
def test_admin_command_503_when_stale(core_online, stale):
    env = Env(FakeBus(sample_state(), sample_config(), core_online=core_online, stale=stale))
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/command", json={"action": "on", "plug": "p1"}, headers=ORIGIN)
    assert r.status_code == 503
    assert r.json()["error"] == "stale"
    assert env.bus.sent == []


ALL_COMMANDS = {
    "on": {"plug": "p1"},
    "off": {"plug": "p1"},
    "remove": {"plug": "p2"},
    "rename": {"plug": "p1", "name": "SE-XYZ"},
    "reorder": {"order": ["p2", "p1"]},
    "adopt": {"prefix": "shellyplug-abc", "name": "SE-NEW"},
    "book": {"plug": "p1", "departure_at": "2026-12-02T08:00:00Z"},
    "link": {"plug": "p1", "object_id": 7, "follow": True},
}


def test_admin_command_forwards_all_actions():
    assert set(ALL_COMMANDS) == set(ACTION_FIELDS)
    env = Env()
    with env.client() as c:
        login(c)
        for action, fields in ALL_COMMANDS.items():
            r = c.post("/admin/api/command", json={"action": action, **fields}, headers=ORIGIN)
            assert r.status_code == 200, action
            assert r.json() == {"ok": True}
    sent = [(a, {k: list(v) if isinstance(v, tuple) else to_iso(v) if isinstance(v, datetime)
                 else v for k, v in f.items()})
            for a, f in env.bus.sent]
    assert sent == list(ALL_COMMANDS.items())


def test_admin_command_error_mapping():
    env = Env()
    env.bus.reply = Reply.error_of("unknown_plug")
    with env.client() as c:
        login(c)
        r = c.post("/admin/api/command", json={"action": "remove", "plug": "p9"},
                   headers=ORIGIN)
    assert r.status_code == 404
    assert r.json() == {"ok": False, "error": "unknown_plug",
                        "message": ERROR_MESSAGES["unknown_plug"]}


def test_login_requires_origin_403():
    env = Env()
    with env.client() as c:
        for headers in ({}, {"Origin": "https://evil.example"}):
            r = c.post("/login", json={"password": ADMIN_PW}, headers=headers)
            assert r.status_code == 403
        assert c.get("/admin", follow_redirects=False).status_code == 303
    assert env.sleeps == []


def test_logout_requires_origin_403():
    env = Env()
    with env.client() as c:
        login(c)
        assert c.post("/logout", headers={"Origin": "https://evil.example"}).status_code == 403
        assert c.get("/admin").status_code == 200


def test_logout_clears_session():
    env = Env()
    with env.client() as c:
        login(c)
        assert c.post("/logout", headers=ORIGIN).status_code == 200
        assert c.get("/admin", follow_redirects=False).status_code == 303
        assert c.get("/admin/api/state").status_code == 401


def test_session_invalid_after_admin_hash_change():
    env = Env()
    with env.client() as c:
        login(c)
        cookies = dict(c.cookies)
    new_hash = hash_password("nytt-admin-lösen")
    env2 = Env(admin_hash=new_hash)
    with env2.client(cookies=cookies) as c2:
        assert c2.get("/admin", follow_redirects=False).status_code == 303
        assert c2.get("/admin/api/state").status_code == 401
    with env.client(cookies=cookies) as c1:
        assert c1.get("/admin").status_code == 200


# --- other ----------------------------------------------------------------------------

def test_root_redirects_to_widget():
    env = Env()
    with env.client() as c:
        r = c.get("/", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/widget"


def test_healthz():
    env = Env()
    with env.client() as c:
        r = c.get("/healthz")
    assert r.status_code == 200


def test_csp_widget_frame_ancestors():
    env = Env()
    with env.client() as c:
        widget = c.get("/widget").headers["content-security-policy"]
        assert widget == f"default-src 'self'; frame-ancestors {DEFAULT_FRAME_ANCESTORS}"
        for path in ("/admin", "/login", "/api/status", "/healthz"):
            csp = c.get(path, follow_redirects=False).headers["content-security-policy"]
            assert csp == "default-src 'self'; frame-ancestors 'none'", path


def test_nosniff_and_referrer_everywhere():
    env = Env()
    with env.client() as c:
        login(c)
        responses = [c.get(p, follow_redirects=False) for p in
                     ("/widget", "/login", "/admin", "/api/status", "/admin/api/state",
                      "/healthz", "/does-not-exist")]
        responses.append(widget_on(c, password="fel"))
    for r in responses:
        assert r.headers["x-content-type-options"] == "nosniff", r.url
        assert r.headers["referrer-policy"] == "same-origin", r.url


def test_templates_have_no_inline_script_or_style():
    files = sorted(TEMPLATES.glob("*.html"))
    assert {f.name for f in files} == {"widget.html", "login.html", "admin.html"}
    for f in files:
        html = f.read_text(encoding="utf-8")
        for tag in re.findall(r"<script\b[^>]*>", html, re.IGNORECASE):
            assert "src=" in tag, f.name
        assert "<style" not in html.lower(), f.name
        assert "style=" not in html.lower(), f.name
