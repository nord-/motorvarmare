"""MyweblogService with a fake MQTT factory and a fake clock."""

import asyncio
import logging
import threading
from datetime import timedelta

import paho.mqtt.client as mqtt

from helpers import FakeClock
from motorvarmare.contracts import (
    FETCH_MIN_SECONDS, MYWEBLOG_MQTT_CLIENT_ID, TOPIC_MYWEBLOG_DATA, TOPIC_MYWEBLOG_FETCH,
    TOPIC_MYWEBLOG_ONLINE, MwBooking, MwObject, decode_myweblog_data)
from motorvarmare.mqtt import Message
from motorvarmare.myweblog.client import FetchError, FetchResult
from motorvarmare.myweblog.service import POLL_SECONDS, MyweblogService

SECRET = "sekret-api-key"


class FakeMqtt:
    def __init__(self, client_id, will, on_connect):
        self.client_id = client_id
        self.will = will
        self.on_connect = on_connect
        self.subs: list = []
        self.published: list[tuple[str, bytes, bool]] = []
        self.started = False
        self.stopped = False
        self.connected = False

    def subscribe(self, pattern, handler):
        self.subs.append((pattern, handler))

    def publish(self, topic, payload, retain=False):
        if not self.connected:
            return False
        self.published.append((topic, payload, retain))
        return True

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def connect(self):
        self.connected = True
        self.on_connect()

    def deliver(self, topic, payload=b""):
        for pattern, handler in list(self.subs):
            if mqtt.topic_matches_sub(pattern, topic):
                handler(Message(topic, payload, False))

    def of(self, topic):
        return [(p, r) for t, p, r in self.published if t == topic]


def result(booker="Test Pilot"):
    return FetchResult(
        (MwObject(7, "SE-XAA", "C172", True),),
        (MwBooking(1, 7, FakeClock().now() + timedelta(hours=9), booker, "Flight"),))


class Fetcher:
    """A scripted fetch: call n returns outcome n (a result or an exception to raise)."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes) or [result()]
        self.calls = 0
        self.gate: threading.Event | None = None

    def __call__(self, now):
        self.calls += 1
        if self.gate is not None:
            assert self.gate.wait(10)
        outcome = self.outcomes[min(self.calls, len(self.outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Setup:
    def __init__(self, fetcher):
        self.clock = FakeClock()
        self.clients: list[FakeMqtt] = []
        self.fetcher = fetcher

        def factory(client_id, will, on_connect):
            client = FakeMqtt(client_id, will, on_connect)
            self.clients.append(client)
            return client

        self.service = MyweblogService(self.clock, factory, fetcher)

    async def start(self, connect=True):
        self.task = asyncio.create_task(self.service.run())
        await settle()
        self.mqtt = self.clients[0]
        if connect:
            self.mqtt.connect()
            await settle()

    async def stop(self):
        self.service.request_stop()
        await asyncio.wait_for(self.task, 5)

    def data(self):
        return decode_myweblog_data(self.mqtt.of(TOPIC_MYWEBLOG_DATA)[-1][0])


async def settle():
    for _ in range(5):
        await asyncio.sleep(0.01)


def test_fetch_at_start_publishes_retained_data():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        await s.stop()
        assert s.mqtt.client_id == MYWEBLOG_MQTT_CLIENT_ID
        assert s.mqtt.will == (TOPIC_MYWEBLOG_ONLINE, b"false", True)
        assert s.fetcher.calls == 1
        published = s.mqtt.of(TOPIC_MYWEBLOG_DATA)
        assert published and published[-1][1] is True
        d = s.data()
        assert d.error is None
        assert d.last_attempt_at == FakeClock().now()
        assert d.next_at == FakeClock().now() + timedelta(seconds=POLL_SECONDS)
        assert d.fetched_at == FakeClock().now()
        assert d.objects[0].registration == "SE-XAA"
        assert d.bookings[0].booker == "Test Pilot"

    asyncio.run(main())


def test_interval_fetch_every_1800s_not_moved_by_fetch_now():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        s.clock.advance(100)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)
        await s.service.step()
        assert s.fetcher.calls == 2
        assert s.data().next_at == FakeClock().now() + timedelta(seconds=POLL_SECONDS)
        s.clock.advance(POLL_SECONDS - 101)
        await s.service.step()
        assert s.fetcher.calls == 2
        s.clock.advance(1)
        await s.service.step()
        assert s.fetcher.calls == 3
        assert s.data().next_at == FakeClock().now() + timedelta(seconds=2 * POLL_SECONDS)
        await s.stop()

    asyncio.run(main())


def test_late_fetch_moves_next_due_to_next_multiple():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        s.clock.advance(POLL_SECONDS + 500)
        await s.service.step()
        assert s.fetcher.calls == 2
        assert s.data().next_at == FakeClock().now() + timedelta(seconds=2 * POLL_SECONDS)
        await s.stop()

    asyncio.run(main())


def test_fetch_now_ignored_within_60s_of_attempt_start():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        s.clock.advance(FETCH_MIN_SECONDS - 1)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)
        await s.service.step()
        assert s.fetcher.calls == 1
        s.clock.advance(1)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)
        await s.service.step()
        assert s.fetcher.calls == 2
        await s.stop()

    asyncio.run(main())


def test_fetch_now_during_long_fetch_runs_once_after():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        s.clock.advance(POLL_SECONDS)
        s.fetcher.gate = threading.Event()
        t = asyncio.create_task(s.service.step())
        await settle()
        assert s.fetcher.calls == 2
        s.clock.advance(10)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)  # 10 s: ignored
        s.clock.advance(55)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)  # 65 s: pending
        s.clock.advance(15)
        s.mqtt.deliver(TOPIC_MYWEBLOG_FETCH)  # 80 s: already pending
        s.clock.advance(10)
        s.fetcher.gate.set()
        await t
        s.fetcher.gate = None
        assert s.fetcher.calls == 2
        await s.service.step()
        assert s.fetcher.calls == 3
        await s.service.step()
        assert s.fetcher.calls == 3
        await s.stop()

    asyncio.run(main())


def test_null_results_before_first_success():
    async def main():
        s = Setup(Fetcher(FetchError("unauthorized", "code 401")))
        await s.start()
        d = s.data()
        assert d.error == "unauthorized"
        assert d.fetched_at is None and d.objects is None and d.bookings is None
        await s.stop()

    asyncio.run(main())


def test_failure_keeps_last_result_and_sets_error():
    async def main():
        s = Setup(Fetcher(result(), FetchError("unavailable")))
        await s.start()
        first = s.data()
        s.clock.advance(POLL_SECONDS)
        await s.service.step()
        d = s.data()
        assert d.error == "unavailable"
        assert d.fetched_at == first.fetched_at
        assert d.objects == first.objects and d.bookings == first.bookings
        assert d.last_attempt_at == FakeClock().now() + timedelta(seconds=POLL_SECONDS)
        await s.stop()

    asyncio.run(main())


def test_reconnect_publishes_online_and_republishes_data():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        assert s.mqtt.of(TOPIC_MYWEBLOG_ONLINE)[-1] == (b"true", True)
        n = len(s.mqtt.of(TOPIC_MYWEBLOG_DATA))
        s.mqtt.connected = False
        s.mqtt.connect()
        assert len(s.mqtt.of(TOPIC_MYWEBLOG_DATA)) == n + 1
        assert s.mqtt.of(TOPIC_MYWEBLOG_DATA)[-1] == s.mqtt.of(TOPIC_MYWEBLOG_DATA)[-2]
        assert s.fetcher.calls == 1
        await s.stop()

    asyncio.run(main())


def test_shutdown_publishes_online_false():
    async def main():
        s = Setup(Fetcher())
        await s.start()
        await s.stop()
        assert s.mqtt.of(TOPIC_MYWEBLOG_ONLINE)[-1] == (b"false", True)
        assert s.mqtt.stopped

    asyncio.run(main())


def test_unexpected_exception_is_unavailable(caplog):
    async def main():
        s = Setup(Fetcher(RuntimeError(f"boom {SECRET}")))
        with caplog.at_level(logging.DEBUG):
            await s.start()
        assert s.data().error == "unavailable"
        await s.stop()

    asyncio.run(main())
    assert "RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_no_names_in_log(caplog):
    async def main():
        s = Setup(Fetcher(result("Test Pilot"), FetchError("unavailable", "code 500"),
                          result("Test Pilot")))
        with caplog.at_level(logging.DEBUG):
            await s.start()
            s.clock.advance(POLL_SECONDS)
            await s.service.step()
            s.clock.advance(POLL_SECONDS)
            await s.service.step()
        await s.stop()

    asyncio.run(main())
    assert "Test Pilot" not in caplog.text
    assert SECRET not in caplog.text
    assert "code 500" in caplog.text
    assert "recovered" in caplog.text.lower()
