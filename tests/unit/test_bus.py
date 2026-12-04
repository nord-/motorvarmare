import asyncio
import json
from datetime import UTC, datetime

from helpers import FakeClock
from motorvarmare.contracts import (
    TOPIC_COMMAND,
    TOPIC_MYWEBLOG_DATA,
    TOPIC_MYWEBLOG_FETCH,
    TOPIC_MYWEBLOG_ONLINE,
    WEB_CLIENT_ID,
    Config,
    Reply,
    decode_command,
    encode,
    reply_topic,
)
from motorvarmare.mqtt import Message
from motorvarmare.settings import WebSettings
from motorvarmare.web.bus import WebBus
from web.fakes import sample_state

STATE_TOPIC = "motorvarmare/state"


class FakeMqtt:
    instances: list["FakeMqtt"] = []

    def __init__(self, host, port, user, password, client_id, loop, will=None):
        self.args = (host, port, user, password, client_id, will)
        self.subs: list[str] = []
        self.published: list[tuple[str, bytes, bool]] = []
        self.started = False
        self.stopped = False
        self.connected = True
        FakeMqtt.instances.append(self)

    def subscribe(self, pattern, handler):
        self.subs.append(pattern)

    def publish(self, topic, payload, retain=False):
        if not self.connected:
            return False
        self.published.append((topic, payload, retain))
        return True

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def make_settings(stale=90.0) -> WebSettings:
    return WebSettings(mqtt_host="h", mqtt_port=1883, mqtt_user="web", mqtt_password="pw",
                       widget_password_hash="x", admin_password_hash="x", session_secret="s",
                       public_url="https://x", host="127.0.0.1", port=8080, cookie_secure=True,
                       frame_ancestors="", state_stale_seconds=stale)


def make_bus(clock, timeout=8.0, stale=90.0):
    FakeMqtt.instances.clear()
    return WebBus(make_settings(stale), clock, FakeMqtt, reply_timeout=timeout)


def state_msg(retain=False):
    return Message(STATE_TOPIC, encode(sample_state()), retain)


def run(coro):
    return asyncio.run(coro)


def test_start_subscribes_and_stop_stops():
    async def go():
        bus = make_bus(FakeClock())
        await bus.start()
        m = FakeMqtt.instances[0]
        assert m.args == ("h", 1883, "web", "pw", WEB_CLIENT_ID, None)
        assert m.subs == ["motorvarmare/state", "motorvarmare/config",
                          "motorvarmare/core/online", "motorvarmare/myweblog/data",
                          "motorvarmare/myweblog/online", "motorvarmare/reply/#"]
        assert m.started
        await bus.stop()
        assert m.stopped
    run(go())


def test_stale_without_any_state():
    bus = make_bus(FakeClock())
    assert bus.is_stale() and bus.state() is None and bus.state_age() is None


def test_retained_state_counts_as_stale():
    bus = make_bus(FakeClock())
    bus.handle(state_msg(retain=True))
    assert bus.state() is not None
    assert bus.is_stale()
    assert bus.state_age() is None
    bus.handle(state_msg(retain=False))
    assert not bus.is_stale()


def test_retained_after_fresh_state_makes_stale(clock):
    bus = make_bus(clock)
    bus.handle(state_msg())
    clock.advance(10)
    assert not bus.is_stale()
    bus.handle(state_msg(retain=True))
    assert bus.is_stale() and bus.state_age() is None
    assert bus.state() is not None
    bus.handle(state_msg())
    assert not bus.is_stale()


def test_fresh_state_not_stale_until_timeout(clock):
    bus = make_bus(clock, stale=90)
    bus.handle(state_msg())
    clock.advance(89)
    assert not bus.is_stale()
    clock.advance(1)
    assert bus.is_stale()


def test_stale_uses_monotonic(clock):
    bus = make_bus(clock)
    bus.handle(state_msg())
    clock.jump_wall(3600)
    assert not bus.is_stale()
    clock.jump_wall(-7200)
    assert not bus.is_stale()


def test_state_age(clock):
    bus = make_bus(clock)
    bus.handle(state_msg())
    clock.advance(12.5)
    assert bus.state_age() == 12.5


def test_core_online_from_topic():
    bus = make_bus(FakeClock())
    assert not bus.core_online()
    bus.handle(Message("motorvarmare/core/online", b"true", True))
    assert bus.core_online()
    bus.handle(Message("motorvarmare/core/online", b"false", True))
    assert not bus.core_online()


def test_config_stored():
    bus = make_bus(FakeClock())
    bus.handle(Message("motorvarmare/config", encode(Config()), True))
    assert bus.config() is not None and bus.config().plugs == ()


def test_broken_messages_ignored_and_keep_old_value(clock):
    bus = make_bus(clock)
    bus.handle(state_msg())
    old = bus.state()
    bus.handle(Message(STATE_TOPIC, b"{trasigt", False))
    bus.handle(Message("motorvarmare/config", b"[]", True))
    bus.handle(Message("motorvarmare/core/online", b"kanske", True))
    bus.handle(Message(reply_topic("x"), b"nej", False))
    assert bus.state() is old
    assert bus.config() is None
    assert bus.core_online() is False


def test_send_resolves_on_reply(clock):
    async def go():
        bus = make_bus(clock)
        await bus.start()
        m = FakeMqtt.instances[0]
        task = asyncio.create_task(bus.send("on", {"plug": "p1"}))
        await asyncio.sleep(0)
        topic, payload, retain = m.published[0]
        assert topic == TOPIC_COMMAND and not retain
        cmd = decode_command(payload)
        assert cmd.action == "on" and cmd.plug == "p1" and cmd.sent_at == clock.now()
        bus.handle(Message(reply_topic(cmd.id), encode(Reply(ok=True)), False))
        assert (await task) == Reply(ok=True)
        assert bus._pending == {}
    run(go())


def test_reply_for_unknown_id_ignored(clock):
    bus = make_bus(clock)
    bus.handle(Message(reply_topic("okand"), encode(Reply(ok=True)), False))
    assert bus._pending == {}


def test_send_timeout_gives_timeout_reply(clock):
    async def go():
        bus = make_bus(clock, timeout=0.05)
        await bus.start()
        reply = await bus.send("off", {"plug": "p1"})
        assert reply == Reply.error_of("timeout")
        assert bus._pending == {}
        # A late reply after the timeout is ignored.
        cmd = decode_command(FakeMqtt.instances[0].published[0][1])
        bus.handle(Message(reply_topic(cmd.id), encode(Reply(ok=True)), False))
        assert bus._pending == {}
    run(go())


def test_send_while_disconnected_answers_at_once(clock):
    async def go():
        bus = make_bus(clock, timeout=30)
        await bus.start()
        FakeMqtt.instances[0].connected = False
        reply = await asyncio.wait_for(bus.send("on", {"plug": "p1"}), 1)
        assert reply == Reply.error_of("internal")
        assert bus._pending == {}
        assert FakeMqtt.instances[0].published == []
    run(go())


def test_broken_reply_to_pending_gives_internal(clock):
    async def go():
        bus = make_bus(clock)
        await bus.start()
        task = asyncio.create_task(bus.send("on", {"plug": "p1"}))
        await asyncio.sleep(0)
        cmd = decode_command(FakeMqtt.instances[0].published[0][1])
        bus.handle(Message(reply_topic(cmd.id), b"trasigt", False))
        assert (await task) == Reply.error_of("internal")
        assert bus._pending == {}
    run(go())


def test_stop_resolves_pending_with_internal(clock):
    async def go():
        bus = make_bus(clock)
        await bus.start()
        task = asyncio.create_task(bus.send("on", {"plug": "p1"}))
        await asyncio.sleep(0)
        await bus.stop()
        assert (await task) == Reply.error_of("internal")
        assert bus._pending == {}
    run(go())


# --- MyWeblog ---------------------------------------------------------------------


def _data_msg(bookings=True, last_attempt="2026-12-03T10:00:00Z", error=None):
    d = {"v": 1, "last_attempt_at": last_attempt, "next_at": "2026-12-03T10:30:00Z",
         "error": error, "fetched_at": None, "objects": None, "bookings": None}
    if bookings:
        d.update(fetched_at=last_attempt,
                 objects=[{"id": 7, "registration": "SE-XAA", "type_designator": "C172",
                           "active": True}],
                 bookings=[{"id": 11, "object_id": 7, "start_at": "2026-12-04T08:00:00Z",
                            "booker": "Test Pilot", "booking_type": "Flight"}])
    return Message(TOPIC_MYWEBLOG_DATA, json.dumps(d).encode(), True)


def test_bus_keeps_last_results_when_data_has_null_bookings(clock):
    bus = make_bus(clock)
    assert bus.myweblog() is None
    bus.handle(_data_msg())
    good = bus.myweblog()
    assert good.bookings[0].id == 11
    bus.handle(_data_msg(bookings=False, last_attempt="2026-12-03T10:30:00Z",
                         error="unavailable"))
    now = bus.myweblog()
    assert now.error == "unavailable"
    assert now.last_attempt_at == datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
    assert now.fetched_at == good.fetched_at
    assert now.objects == good.objects and now.bookings == good.bookings


def test_bus_myweblog_data_without_earlier_results_stays_null(clock):
    bus = make_bus(clock)
    bus.handle(_data_msg(bookings=False, error="unauthorized"))
    assert bus.myweblog().bookings is None and bus.myweblog().objects is None


def test_bus_ignores_invalid_myweblog_data(clock):
    bus = make_bus(clock)
    bus.handle(Message(TOPIC_MYWEBLOG_DATA, b"not json", True))
    assert bus.myweblog() is None


def test_bus_myweblog_online(clock):
    bus = make_bus(clock)
    assert bus.myweblog_online() is False
    bus.handle(Message(TOPIC_MYWEBLOG_ONLINE, b"true", True))
    assert bus.myweblog_online() is True
    bus.handle(Message(TOPIC_MYWEBLOG_ONLINE, b"false", True))
    assert bus.myweblog_online() is False
    bus.handle(Message(TOPIC_MYWEBLOG_ONLINE, b"true", True))
    bus.handle(Message(TOPIC_MYWEBLOG_ONLINE, b"garbage", True))
    assert bus.myweblog_online() is True  # invalid input is ignored


def test_bus_request_fetch_publishes(clock):
    async def go():
        bus = make_bus(clock)
        assert bus.request_fetch() is False  # not started
        await bus.start()
        m = FakeMqtt.instances[0]
        assert bus.request_fetch() is True
        topic, payload, retain = m.published[-1]
        assert topic == TOPIC_MYWEBLOG_FETCH and retain is False
        assert json.loads(payload) == {"v": 1, "sent_at": "2026-11-29T07:00:00Z"}
        m.connected = False
        assert bus.request_fetch() is False
    run(go())
