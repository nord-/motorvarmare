"""CoreService with a fake MQTT factory: start, routing and publishing."""

import asyncio
import contextlib
import json
import logging
import random
from dataclasses import replace
from datetime import timedelta

import paho.mqtt.client as mqtt

from helpers import load_fixture
from motorvarmare.contracts import (
    CORE_CLIENT_ID, CORE_RPC_TOPIC, TOPIC_COMMAND, TOPIC_CONFIG, TOPIC_CORE_ONLINE,
    TOPIC_MYWEBLOG_DATA, TOPIC_STATE, Config, MwBooking, MyweblogData, PlugConfig, Reply,
    decode_config, decode_reply, decode_state, encode,
    reply_topic, to_iso)
from motorvarmare.core.commands import RpcTimeout
from motorvarmare.core.config_store import ConfigStore
from motorvarmare.core.rpc import RpcClient
from motorvarmare.core.service import CoreService
from motorvarmare.core.shelly import RpcCorrelator
from motorvarmare.mqtt import Message
from motorvarmare.settings import CoreSettings

PREFIX = "shellyflyg1-e4b063000001"
DEVICE_ID = "shellyoutdoorsg3-e4b063000001"
PLUG = PlugConfig("a1b2c3d4", PREFIX, DEVICE_ID, "Flyg 1")


def _recorded_result(method: str) -> dict:
    """`result` for the first call of `method` in rpc.tsv."""
    records = load_fixture("rpc")
    for i, r in enumerate(records):
        if r.topic.endswith("/rpc") and json.loads(r.payload).get("method") == method:
            return json.loads(records[i + 1].payload)["result"]
    raise KeyError(method)


def matching_config(name: str = "Flyg 1", **overrides) -> dict:
    config = {
        "mqtt": {"enable": True, "status_ntf": True, "rpc_ntf": True},
        "switch:0": dict(_recorded_result("Switch.GetConfig"), initial_state="restore_last"),
        "cloud": {"enable": False},
        "ble": {"enable": False},
        "wifi": {"ap": {"enable": False}},
        "sys": {"device": {"name": name}, "location": {"tz": "Europe/Stockholm"}},
    }
    config.update(overrides)
    return config


def status_result(output: bool) -> dict:
    result = _recorded_result("Shelly.GetStatus")
    result["switch:0"]["output"] = output
    return result


class FakeMqtt:
    def __init__(self, client_id, will, on_connect):
        self.client_id = client_id
        self.will = will
        self.on_connect = on_connect
        self.subs: list = []
        self.published: list[tuple[str, bytes, bool]] = []
        self.answered: set[int] = set()
        self.started = False
        self.connected = False
        self.offline_attempts: list[str] = []

    def subscribe(self, pattern, handler):
        self.subs.append((pattern, handler))

    def publish(self, topic, payload, retain=False):
        if not self.connected:
            self.offline_attempts.append(topic)
            return False  # like MqttClient: nothing is queued while the client is disconnected
        self.published.append((topic, payload, retain))
        return True

    def start(self):
        self.started = True

    def stop(self):
        pass

    def connect(self):
        self.connected = True
        self.on_connect()

    def deliver(self, topic: str, payload: bytes, retain: bool = False):
        for pattern, handler in list(self.subs):
            if mqtt.topic_matches_sub(pattern, topic):
                handler(Message(topic, payload, retain))

    def requests(self, since: int = 0) -> list[dict]:
        return [json.loads(p) for t, p, _ in self.published[since:]
                if t.endswith("/rpc") and t != CORE_RPC_TOPIC]

    def answer(self, results: dict) -> int:
        """Answers all unanswered calls whose method is in `results`."""
        n = 0
        for frame in self.requests():
            if frame["id"] in self.answered or frame["method"] not in results:
                continue
            self.answered.add(frame["id"])
            reply = {"id": frame["id"], "src": DEVICE_ID, "dst": frame["src"],
                     "result": results[frame["method"]]}
            self.deliver(CORE_RPC_TOPIC, json.dumps(reply).encode())
            n += 1
        return n

    def retained(self, since: int = 0) -> list[tuple[str, bytes]]:
        return [(t, p) for t, p, r in self.published[since:] if r]


async def settle():
    for _ in range(30):
        await asyncio.sleep(0)


class Harness:
    def __init__(self, tmp_path, clock, plugs=()):
        path = tmp_path / "config.json"
        if plugs:
            ConfigStore(path).save(Config(plugs=tuple(plugs)))
        settings = CoreSettings(
            mqtt_host="mosquitto", mqtt_port=1883, mqtt_user="core", mqtt_password="pw",
            config_path=path, plug_silence_seconds=60, plug_reply_seconds=30,
            state_publish_seconds=30, plug_auto_off_seconds=28800)
        self.clients: list[FakeMqtt] = []

        def factory(client_id, will, on_connect):
            client = FakeMqtt(client_id, will, on_connect)
            self.clients.append(client)
            return client

        self.service = CoreService(settings, clock, factory, random.Random(1))

    async def __aenter__(self):
        self.task = asyncio.create_task(self.service.run())
        await settle()
        self.mqtt = self.clients[0]
        return self

    async def __aexit__(self, *exc):
        await self.service.stop()
        await asyncio.wait_for(self.task, 5)

    async def answer_all(self, results: dict):
        for _ in range(10):
            await settle()
            if not self.mqtt.answer(results):
                return
        await settle()


RESULTS = {
    "Shelly.GetDeviceInfo": _recorded_result("Shelly.GetDeviceInfo"),
    "Shelly.GetStatus": status_result(False),
    "Shelly.GetConfig": matching_config(),
    "Schedule.List": {"jobs": [], "rev": 0},
}


def test_reconnect_republishes_retained(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            assert m.client_id == CORE_CLIENT_ID
            assert m.will == (TOPIC_CORE_ONLINE, b"false", True)
            assert m.started
            assert sorted(p for p, _ in m.subs) == sorted(
                [TOPIC_COMMAND, "+/online", "+/status/switch:0", "+/events/rpc", CORE_RPC_TOPIC,
                 TOPIC_MYWEBLOG_DATA])
            for _ in range(2):  # the first connection and a reconnect
                mark = len(m.published)
                m.connect()
                await settle()
                retained = dict(m.retained(mark))
                assert retained[TOPIC_CORE_ONLINE] == b"true"
                assert decode_config(retained[TOPIC_CONFIG]).plugs == (PLUG,)
                assert [p.id for p in decode_state(retained[TOPIC_STATE]).plugs] == [PLUG.id]
                await h.answer_all(RESULTS)

    asyncio.run(main())


def test_online_triggers_info_status_config(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            # Start (steg 4): adopted plugs are queried directly.
            await settle()
            assert {f["method"] for f in m.requests()} == {
                "Shelly.GetDeviceInfo", "Shelly.GetStatus", "Shelly.GetConfig"}
            await h.answer_all(RESULTS)  # the schedule is read once the plug has contact
            assert h.service.registry.plugs[PLUG.id].reachable
            assert "Schedule.List" in [f["method"] for f in m.requests()]

            m.deliver(f"{PREFIX}/online", b"false")
            await settle()
            assert not h.service.registry.plugs[PLUG.id].reachable
            mark = len(m.published)
            m.deliver(f"{PREFIX}/online", b"true")
            await settle()
            frames = m.requests(mark)
            assert sorted(f["method"] for f in frames) == sorted(
                ["Shelly.GetDeviceInfo", "Shelly.GetStatus", "Shelly.GetConfig",
                 "Schedule.List"])
            assert all(f["src"] == CORE_CLIENT_ID for f in frames)
            topics = {t for t, _, _ in m.published[mark:] if t.endswith("/rpc")}
            assert topics == {f"{PREFIX}/rpc"}
            await h.answer_all(RESULTS)

    asyncio.run(main())


def test_command_reply_published_on_reply_topic(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock) as h:
            m = h.mqtt
            m.connect()
            await settle()
            sent_at = to_iso(clock.now())
            m.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "cmd-1", "sent_at": sent_at, "action": "reorder",
                 "order": []}).encode())
            m.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "cmd-2", "sent_at": sent_at, "action": "on",
                 "plug": "deadbeef"}).encode())
            m.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "cmd-3", "sent_at": sent_at, "action": "explode"}).encode())
            await settle()
            replies = {t: (p, r) for t, p, r in m.published if t.startswith("motorvarmare/reply/")}
            payload, retain = replies[reply_topic("cmd-1")]
            assert decode_reply(payload) == Reply(ok=True) and not retain
            assert decode_reply(replies[reply_topic("cmd-2")][0]) == Reply.error_of("unknown_plug")
            assert decode_reply(replies[reply_topic("cmd-3")][0]) == Reply.error_of("invalid")

    asyncio.run(main())


def test_refresh_reads_config_but_never_writes(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            results = dict(RESULTS, **{
                "Shelly.GetConfig": matching_config(cloud={"enable": True}),
            })
            await h.answer_all(results)
            m.deliver(f"{PREFIX}/online", b"false")
            m.deliver(f"{PREFIX}/online", b"true")
            await h.answer_all(results)
            methods = [f["method"] for f in m.requests()]
            assert methods.count("Shelly.GetConfig") == 2  # start and reconnect
            assert not [x for x in methods if x.endswith(".SetConfig")]

    asyncio.run(main())


def test_periodic_check_is_hourly_and_status_only(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            await h.answer_all(RESULTS)
            for _ in range(59):  # contact keeps polling; reply so it stays reachable
                clock.advance(60)
                mark = len(m.published)
                h.service._tick()
                await h.answer_all(RESULTS)
                assert "Shelly.GetConfig" not in [f["method"] for f in m.requests(mark)]
            mark = len(m.published)
            clock.advance(61)
            h.service._tick()
            await h.answer_all(RESULTS)
            methods = [f["method"] for f in m.requests(mark)]
            assert "Shelly.GetStatus" in methods
            assert "Shelly.GetConfig" not in methods

    asyncio.run(main())


def test_config_changed_event_rereads_config(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            await h.answer_all(RESULTS)
            assert h.service.registry.state().plugs[0].auto_off_ok is True
            event = next(r.payload for r in load_fixture("timer_expiry")
                         if r.topic.endswith("/events/rpc") and b"switch:0" in r.payload)
            mark = len(m.published)
            m.deliver(f"{PREFIX}/events/rpc", event)
            off = matching_config(**{"switch:0": dict(
                matching_config()["switch:0"], auto_off=False)})
            await h.answer_all(dict(RESULTS, **{"Shelly.GetConfig": off}))
            assert [f["method"] for f in m.requests(mark)] == ["Shelly.GetConfig"]
            assert h.service.registry.state().plugs[0].auto_off_ok is False
            # Events from unknown prefixes are ignored.
            mark = len(m.published)
            m.deliver("someoneelse/events/rpc", event)
            await settle()
            assert m.requests(mark) == []

    asyncio.run(main())


def test_restart_required_reboots_only_when_off(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            results = dict(RESULTS, **{
                "Shelly.GetStatus": status_result(True),
                "Shelly.GetConfig": matching_config(cloud={"enable": True}),
                "Cloud.SetConfig": {"restart_required": True},
            })
            await h.answer_all(results)
            m.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "cmd-rename", "sent_at": to_iso(clock.now()),
                 "action": "rename", "plug": PLUG.id, "name": PLUG.name}).encode())
            await h.answer_all(results)
            methods = [f["method"] for f in m.requests()]
            assert "Cloud.SetConfig" in methods
            assert "Shelly.Reboot" not in methods  # the plug is on

            status = status_result(False)["switch:0"]
            m.deliver(f"{PREFIX}/status/switch:0", json.dumps(status).encode())
            await settle()
            assert [f["method"] for f in m.requests()].count("Shelly.Reboot") == 1

    asyncio.run(main())


def test_nothing_published_while_disconnected(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            await h.answer_all(RESULTS)
            m.connected = False
            mark = len(m.published)
            # Silence, the 10-minute check and the periodic state are all due.
            clock.advance(700)
            h.service._tick()
            m.deliver(f"{PREFIX}/online", b"false")
            m.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "cmd-1", "sent_at": to_iso(clock.now()), "action": "on",
                 "plug": PLUG.id}).encode())
            await settle()
            assert m.published[mark:] == []
            assert m.offline_attempts == []  # core does not even try to publish

            m.connect()  # a reconnect publishes everything again and queries the plug
            await settle()
            assert {t for t, _ in m.retained(mark)} == {
                TOPIC_CORE_ONLINE, TOPIC_CONFIG, TOPIC_STATE}
            assert m.requests(mark)
            await h.answer_all(RESULTS)

    asyncio.run(main())


def test_rpc_fails_at_once_when_not_sent():
    async def main():
        rpc = RpcClient(RpcCorrelator(CORE_CLIENT_ID, random.Random(1)),
                        lambda topic, payload: False, timeout=30)
        try:
            await asyncio.wait_for(rpc.call(PREFIX, "Switch.Set", {"id": 0, "on": True},
                                            DEVICE_ID), 1)
        except RpcTimeout:
            pass
        else:
            raise AssertionError("RpcTimeout was expected")
        assert rpc._correlator._pending == {}  # no forgotten pending entry

    asyncio.run(main())


def test_first_status_after_timeout_restores_contact(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            plug = h.service.registry.plugs[PLUG.id]
            m.connect()
            await h.answer_all(RESULTS)
            assert plug.reachable
            clock.advance(60)
            h.service._tick()  # silent for 60 s: GetStatus, which is not answered
            await settle()
            clock.advance(30)
            h.service._tick()  # no reply within 30 s
            assert not plug.reachable
            state = decode_state(m.retained()[-1][1])
            assert state.plugs[0].reachable is False

            mark = len(m.published)
            status = status_result(False)["switch:0"]
            m.deliver(f"{PREFIX}/status/switch:0", json.dumps(status).encode())
            await settle()
            assert plug.reachable
            assert {f["method"] for f in m.requests(mark)} >= {
                "Shelly.GetDeviceInfo", "Shelly.GetStatus", "Shelly.GetConfig"}
            await h.answer_all(RESULTS)

    asyncio.run(main())


def test_broken_payloads_ignored(tmp_path, clock):
    deep = b"[" * 100_000 + b"]" * 100_000

    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            m.connect()
            for payload in (b"{trasigt", b"null", b"[]", b'{"output":"ja"}', deep,
                            bytes([0xff])):
                m.deliver(f"{PREFIX}/status/switch:0", payload)
                m.deliver(CORE_RPC_TOPIC, payload)
                m.deliver(f"{PREFIX}/online", payload)
            await settle()
            # Everything works as usual afterwards.
            await h.answer_all(RESULTS)
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.reachable and plug.output is False

    asyncio.run(main())


def test_lost_config_reply_on_adopt_is_retried(tmp_path, clock, caplog):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            plug = h.service.registry.plugs[PLUG.id]
            h.service._rpc._timeout = 0.01  # real time: lets the unanswered read time out
            m.connect()
            await h.answer_all({k: v for k, v in RESULTS.items() if k != "Shelly.GetConfig"})
            assert plug.reachable
            await asyncio.sleep(0.1)  # the unanswered read from connecting times out first
            await settle()
            h.service._require_config_check(plug)
            await asyncio.sleep(0.1)
            await settle()
            assert PLUG.id in h.service._config_pending
            assert "will be retried" in caplog.text
            assert not [f for f in m.requests() if f["method"].endswith(".SetConfig")]

            clock.advance(31)  # past the retry time, still inside the plug's silence limit
            h.service._tick()
            await h.answer_all(dict(RESULTS, **{
                "Shelly.GetConfig": matching_config(cloud={"enable": True}),
                "Cloud.SetConfig": {}}))
            assert "Cloud.SetConfig" in [f["method"] for f in m.requests()]
            assert PLUG.id not in h.service._config_pending

    asyncio.run(main())


# --- sync of bookings to the plug's schedule ---------------------------------------

DEPARTURE = "2026-11-29T20:00:00Z"  # clock starts 07:00Z; window start 15:00Z = 16:00 local
SPEC = "0 0 16 29 11 * 2026"
SPEC_21 = "0 0 17 29 11 * 2026"  # departure 21:00Z
FOREIGN = {"id": 1, "enable": True, "timespec": "0 0 7 * * MON,TUE",
           "calls": [{"method": "Switch.Set", "params": {"id": 0, "on": True}}]}


def core_job(job_id: int, timespec: str = SPEC) -> dict:
    return {"id": job_id, "enable": True, "timespec": timespec, "calls": [
        {"method": "Switch.Set",
         "params": {"id": 0, "on": True, "toggle_after": 21600}}]}


class SchedulePlug:
    """Answers all RPCs; keeps a schedule and can fail or hold chosen methods."""

    def __init__(self, h, jobs=(), fail=(), hold=(), output=False):
        self.h = h
        self.output = output
        self.jobs = list(jobs)
        self.fail = set(fail)
        self.hold = set(hold)
        self.next_id = 100

    def _reply(self, frame, **body):
        self.h.mqtt.answered.add(frame["id"])
        reply = {"id": frame["id"], "src": DEVICE_ID, "dst": frame["src"], **body}
        self.h.mqtt.deliver(CORE_RPC_TOPIC, json.dumps(reply).encode())

    def answer(self) -> int:
        n = 0
        for frame in self.h.mqtt.requests():
            method = frame["method"]
            if frame["id"] in self.h.mqtt.answered or method in self.hold:
                continue
            if method in self.fail:
                self._reply(frame, error={"code": -1, "message": "boom"})
            elif method == "Schedule.List":
                self._reply(frame, result={"jobs": list(self.jobs), "rev": 1})
            elif method == "Schedule.Create":
                job = dict(frame["params"], id=self.next_id)
                self.next_id += 1
                self.jobs.append(job)
                self._reply(frame, result={"id": job["id"], "rev": 2})
            elif method == "Schedule.Delete":
                self.jobs = [j for j in self.jobs if j["id"] != frame["params"]["id"]]
                self._reply(frame, result={"rev": 3})
            elif method == "Switch.Set":
                self.output = frame["params"]["on"]
                self._reply(frame, result={"was_on": False})
            elif method == "Shelly.GetStatus":
                self._reply(frame, result=status_result(self.output))
            elif method in RESULTS:
                self._reply(frame, result=RESULTS[method])
            else:
                continue
            n += 1
        return n

    async def settle(self):
        for _ in range(10):
            await settle()
            if not self.answer():
                return
        await settle()


def book(h, clock, departure, cid="book-1"):
    h.mqtt.deliver(TOPIC_COMMAND, json.dumps(
        {"v": 1, "id": cid, "sent_at": to_iso(clock.now()), "action": "book",
         "plug": PLUG.id, "departure_at": departure}).encode())


def last_state(h):
    return decode_state(h.mqtt.retained()[-1][1]).plugs[0]


@contextlib.asynccontextmanager
async def started(tmp_path, clock, plugs=(PLUG,), **kw):
    """A connected harness whose plug has answered and is in `SchedulePlug`'s hands."""
    async with Harness(tmp_path, clock, list(plugs)) as h:
        sp = SchedulePlug(h, **kw)
        h.mqtt.connect()
        await sp.settle()
        yield h, sp


def tick(h, clock, seconds=1.0):
    clock.advance(seconds)
    h.service._tick()


def test_schedule_synced_none_before_first_attempt(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is None and plug.next_on_at is None

    asyncio.run(main())


def test_book_creates_job_and_sets_next_on_at(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, jobs=[FOREIGN]) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            assert [j["id"] for j in sp.jobs] == [1, 100]
            assert sp.jobs[-1]["timespec"] == SPEC
            assert sp.jobs[-1]["calls"][0]["params"]["toggle_after"] == 21600
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is True
            assert plug.next_on_at == clock.now().replace(hour=15)
            assert last_state(h).schedule_synced is True

    asyncio.run(main())


def test_regained_contact_triggers_sync(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            sp.jobs.clear()  # the plug lost its schedule
            h.mqtt.deliver(f"{PREFIX}/online", b"false")
            h.mqtt.deliver(f"{PREFIX}/online", b"true")
            await sp.settle()
            tick(h, clock)
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC]

    asyncio.run(main())


def test_fired_and_foreign_jobs(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock,
                              jobs=[FOREIGN, core_job(7, "0 0 1 1 1 * 2026")]) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            assert sorted(j["id"] for j in sp.jobs) == [1, 100]

    asyncio.run(main())


def test_failed_create_sets_unsynced_and_retries_after_30_s(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, fail={"Schedule.Create"}) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is False and plug.next_on_at is None
            assert last_state(h).schedule_synced is False
            mark = len(h.mqtt.published)
            tick(h, clock, 20)
            await sp.settle()
            assert "Schedule.List" not in [f["method"] for f in h.mqtt.requests(mark)]
            sp.fail.clear()
            tick(h, clock, 11)
            await sp.settle()
            assert plug.schedule_synced is True
            assert [j["timespec"] for j in sp.jobs] == [SPEC]

    asyncio.run(main())


def test_refused_schedule_call_warns_once_then_retries_at_debug(tmp_path, clock, caplog):
    async def main():
        async with started(tmp_path, clock, fail={"Schedule.Create"}) as (h, sp):
            caplog.set_level(logging.DEBUG, logger="motorvarmare.core.service")
            book(h, clock, DEPARTURE)
            await sp.settle()
            for _ in range(3):
                tick(h, clock, 31)
                await sp.settle()
            failures = [r for r in caplog.records if "Schedule.Create failed" in r.getMessage()]
            assert len(failures) >= 3
            assert [r.levelno for r in failures].count(logging.WARNING) == 1
            assert all(r.levelno == logging.DEBUG for r in failures[1:])

    asyncio.run(main())


def test_failed_pass_for_old_booking_leaves_new_booking_state(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, hold={"Schedule.Create"}) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()  # the Create is held
            assert "Schedule.Create" in [f["method"] for f in h.mqtt.requests()]
            book(h, clock, "2026-11-29T21:00:00Z", cid="book-2")
            await settle()
            sp.hold.clear()
            sp.fail.add("Schedule.Create")
            await sp.settle()  # the old pass fails now
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is None and plug.next_on_at is None
            sp.fail.clear()
            tick(h, clock)
            await sp.settle()
            assert plug.schedule_synced is True
            assert [j["timespec"] for j in sp.jobs] == [SPEC_21]

    asyncio.run(main())


def test_no_job_created_after_margin_start(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            # The window started 1 h ago: the book command switches on at once.
            book(h, clock, "2026-11-29T11:00:00Z")
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.confirmed
            assert sp.jobs == []
            assert plug.schedule_synced is True and plug.next_on_at is None

    asyncio.run(main())


def test_book_moved_into_running_window_deletes_old_job(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC]
            book(h, clock, "2026-11-29T11:00:00Z", cid="book-2")
            await sp.settle()
            assert sp.jobs == []

    asyncio.run(main())


def test_sync_requested_during_sync_reruns_with_current_booking(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, hold={"Schedule.List"}) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()  # the List for the old booking is unanswered
            book(h, clock, "2026-11-29T21:00:00Z", cid="book-2")
            await settle()
            sp.hold.clear()
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is None  # never true for the old booking
            assert sp.jobs == []
            tick(h, clock)
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC_21]
            assert plug.schedule_synced is True
            assert plug.next_on_at == clock.now().replace(hour=16) - timedelta(seconds=1)

    asyncio.run(main())


# --- start guard and confirmation ------------------------------------------------------

DEP_SOON = "2026-11-29T12:05:00Z"  # window 07:05Z - 13:05Z; the clock starts 07:00Z
START_IN = 300  # seconds from the clock's start to the window start


async def advance(h, clock, sp, seconds):
    """Advances the clock, lets the plug answer, and ticks again on the answers."""
    tick(h, clock, seconds)
    await sp.settle()
    tick(h, clock, 0)
    await sp.settle()


def switch_sets(h, since=0):
    return [f for f in h.mqtt.requests(since) if f["method"] == "Switch.Set"]


def notify(h, output):
    h.mqtt.deliver(f"{PREFIX}/status/switch:0", json.dumps({"id": 0, "output": output}).encode())


def test_guard_switches_on_once_after_60_s_and_sets_guard_at(tmp_path, clock, caplog):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 30)
            assert switch_sets(h) == []
            mark = len(h.mqtt.published)
            await advance(h, clock, sp, 31)
            sets = switch_sets(h)
            assert len(sets) == 1
            assert sets[0]["params"] == {"id": 0, "on": True, "toggle_after": 21600 - 61}
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.output is True and plug.confirmed
            assert plug.guard_at == clock.now()
            assert last_state(h).guard_at == clock.now()
            assert "Schedule.List" in [f["method"] for f in h.mqtt.requests(mark)]
            assert "core switched it on" in caplog.text
            await advance(h, clock, sp, 60)
            assert len(switch_sets(h)) == 1

    asyncio.run(main())


def test_guard_not_before_60_s(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 59)
            assert switch_sets(h) == []
            assert h.service.registry.plugs[PLUG.id].guard_at is None

    asyncio.run(main())


def test_job_fired_output_on_confirms_no_guard(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 5)
            sp.output = True
            notify(h, True)  # the plug's own job fired
            await settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.confirmed
            await advance(h, clock, sp, 120)
            assert switch_sets(h) == [] and plug.guard_at is None

    asyncio.run(main())


def test_plug_on_before_window_no_event_inside_is_confirmed_by_tick(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, output=True) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 61)
            plug = h.service.registry.plugs[PLUG.id]
            assert switch_sets(h) == [] and plug.guard_at is None and plug.confirmed

    asyncio.run(main())


def test_guard_waits_while_book_in_progress(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 30)
            sp.hold.add("Switch.Set")
            book(h, clock, "2026-11-29T12:06:00Z", cid="book-2")  # running window: Switch.Set
            await sp.settle()
            assert len(switch_sets(h)) == 1  # the book's own, held
            await advance(h, clock, sp, 100)
            assert len(switch_sets(h)) == 1
            assert h.service.registry.plugs[PLUG.id].guard_at is None

    asyncio.run(main())


def test_guard_skips_when_book_changes_booking_during_switch(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            sp.hold.add("Switch.Set")
            await advance(h, clock, sp, START_IN + 61)
            assert len(switch_sets(h)) == 1  # the guard's, held
            book(h, clock, "2026-11-29T13:00:00Z", cid="book-2")  # window starts 08:00Z
            await sp.settle()
            sp.hold.clear()
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.config.departure_at.hour == 13
            assert plug.guard_at is None
            assert plug.config.departure_at - timedelta(hours=5) not in plug.confirmed

    asyncio.run(main())


def test_manual_off_after_confirmation_not_switched_on_again(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 61)
            assert len(switch_sets(h)) == 1
            sp.output = False
            notify(h, False)  # switched off by hand
            await settle()
            await advance(h, clock, sp, 120)
            assert len(switch_sets(h)) == 1

    asyncio.run(main())


def test_guard_unreachable_waits_then_switches_on_regained_contact(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            h.mqtt.deliver(f"{PREFIX}/online", b"false")
            await advance(h, clock, sp, START_IN + 120)
            assert switch_sets(h) == []
            h.mqtt.deliver(f"{PREFIX}/online", b"true")
            await sp.settle()
            await advance(h, clock, sp, 1)
            assert len(switch_sets(h)) == 1
            assert h.service.registry.plugs[PLUG.id].guard_at is not None

    asyncio.run(main())


def test_guard_failed_switch_retried_next_tick(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, fail={"Switch.Set"}) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 61)
            plug = h.service.registry.plugs[PLUG.id]
            failed = len(switch_sets(h))  # retried on every tick while it fails
            assert failed >= 1
            assert plug.guard_at is None and not plug.confirmed
            sp.fail.clear()
            await advance(h, clock, sp, 1)
            assert len(switch_sets(h)) == failed + 1
            assert plug.guard_at is not None and plug.confirmed

    asyncio.run(main())


def test_guard_after_reconnect_waits_for_status_and_sees_on(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 30)
            h.mqtt.connected = False  # MQTT drops; the plug's job fires meanwhile
            sp.output = True
            tick(h, clock, 40)  # start + 70 s
            h.mqtt.connect()
            await settle()
            tick(h, clock, 0)
            assert switch_sets(h) == []  # the status has not been read yet
            await sp.settle()
            await advance(h, clock, sp, 5)
            plug = h.service.registry.plugs[PLUG.id]
            assert switch_sets(h) == [] and plug.guard_at is None and plug.confirmed

    asyncio.run(main())


def test_core_restart_inside_window_plug_off_is_switched_on(tmp_path, clock):
    async def main():
        dep = clock.now() + timedelta(hours=2)  # the window started 3 h ago
        async with Harness(tmp_path, clock, [replace(PLUG, departure_at=dep)]) as h:
            sp = SchedulePlug(h)
            h.mqtt.connect()
            await sp.settle()
            await advance(h, clock, sp, 1)
            sets = switch_sets(h)
            assert [f["params"] for f in sets] == [
                {"id": 0, "on": True, "toggle_after": 10799}]
            assert h.service.registry.plugs[PLUG.id].guard_at is not None

    asyncio.run(main())


def test_guard_caught_up_after_reconnect_plug_off(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 30)
            h.mqtt.connected = False
            tick(h, clock, 40)  # start + 70 s, plug still off
            h.mqtt.connect()
            await settle()
            tick(h, clock, 0)
            assert switch_sets(h) == []
            mark = len(h.mqtt.published)
            await sp.settle()
            await advance(h, clock, sp, 1)
            assert len(switch_sets(h, mark)) == 1
            assert h.service.registry.plugs[PLUG.id].guard_at is not None
            assert "Schedule.List" in [f["method"] for f in h.mqtt.requests(mark)]

    asyncio.run(main())


def test_guard_success_requests_sync(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            assert len(sp.jobs) == 1  # the plug's job, which did not fire
            await advance(h, clock, sp, START_IN + 61)
            assert sp.jobs == []  # deleted, so it cannot extend the heating later

    asyncio.run(main())


def test_guard_at_cleared_when_window_ends(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 61)
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.guard_at is not None
            await advance(h, clock, sp, 21600)  # past the window's end
            assert plug.guard_at is None
            assert last_state(h).guard_at is None

    asyncio.run(main())


def test_guard_failed_switch_warns_once_per_booking(tmp_path, clock, caplog):
    async def main():
        async with started(tmp_path, clock, fail={"Switch.Set"}) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            caplog.set_level(logging.DEBUG, logger="motorvarmare.core.service")
            await advance(h, clock, sp, START_IN + 61)
            for _ in range(4):
                await advance(h, clock, sp, 1)
            assert len(switch_sets(h)) >= 4  # still retried on every tick
            failures = [r for r in caplog.records if "Switch.Set failed" in r.getMessage()]
            assert [r.levelno for r in failures].count(logging.WARNING) == 1
            assert all(r.levelno == logging.DEBUG for r in failures[1:])

    asyncio.run(main())


# --- per-window confirmation ------------------------------------------------------------

def link(h, *bookings, object_id=7):
    """Links the plug to a MyWeblog aircraft and hands the registry its bookings."""
    reg = h.service.registry
    plug = reg.plugs[PLUG.id]
    plug.config = replace(plug.config, object_id=object_id)
    reg.config = replace(reg.config, plugs=(plug.config,))
    reg.bookings = tuple(MwBooking(i, object_id, at, "Test Pilot", None)
                         for i, at in enumerate(bookings, 1))
    return reg, plug


def test_confirmation_dropped_when_departure_goes(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 61)  # the guard confirms
            reg = h.service.registry
            plug = reg.plugs[PLUG.id]
            departure = plug.config.departure_at
            assert plug.confirmed
            h.mqtt.deliver(f"{PREFIX}/online", b"false")
            await settle()
            reg.book(PLUG.id, None)  # cancelled while unreachable
            tick(h, clock)
            assert plug.confirmed == set()
            reg.book(PLUG.id, departure)  # the same time again
            sp.output = False
            h.mqtt.deliver(f"{PREFIX}/online", b"true")
            await sp.settle()
            mark = len(h.mqtt.published)
            await advance(h, clock, sp, 1)
            assert len(switch_sets(h, mark)) == 1

    asyncio.run(main())


def test_guard_two_overlapping_windows_second_confirmed_by_output_on(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            book(h, clock, DEP_SOON)  # window A 07:05Z - 13:05Z
            await sp.settle()
            b_at = clock.now() + timedelta(hours=8)  # window B 10:00Z - 16:00Z
            _, plug = link(h, b_at)
            await advance(h, clock, sp, START_IN + 61)  # A: the guard switches on
            assert len(switch_sets(h)) == 1
            await advance(h, clock, sp, 3 * 3600)  # B's start; the plug reads on
            assert len(switch_sets(h)) == 1
            assert b_at - timedelta(hours=5) in plug.confirmed

    asyncio.run(main())


def test_guard_switches_on_for_unconfirmed_window_to_block_end(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            a_at = clock.now() + timedelta(hours=1)  # window A started 4 h ago, ends 08:00Z
            b_at = clock.now() + timedelta(hours=3)  # window B ends 11:00Z: one block
            reg, plug = link(h, b_at)
            reg.book(PLUG.id, a_at)
            await advance(h, clock, sp, 1)
            assert [f["params"] for f in switch_sets(h)] == [
                {"id": 0, "on": True, "toggle_after": 4 * 3600 - 1}]
            assert len(plug.confirmed) == 2

    asyncio.run(main())


def test_unchanged_event_while_on_inside_window_schedules_no_publish(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, output=True) as (h, sp):
            book(h, clock, DEP_SOON)
            await sp.settle()
            await advance(h, clock, sp, START_IN + 5)
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.output is True and plug.confirmed
            await settle()
            h.service._flush_state()
            assert not h.service._state_scheduled
            notify(h, True)
            h.service._flush_state()
            notify(h, True)  # the same status again: nothing changed
            assert not h.service._state_scheduled

    asyncio.run(main())


# --- MyWeblog bookings in core ---------------------------------------------------------

LINKED = replace(PLUG, object_id=7)
STALE = "0 0 1 30 11 * 2026"
SPEC_22 = "0 0 18 29 11 * 2026"  # departure 22:00Z


def at(clock, **delta):
    return clock.now() + timedelta(**delta)


def send_data(h, clock, *pairs, object_id=7):
    """Delivers a `data` message holding the bookings `(id, departure)`."""
    now = clock.now()
    bookings = tuple(MwBooking(i, object_id, dep, "Test Pilot", "Rental") for i, dep in pairs)
    h.mqtt.deliver(TOPIC_MYWEBLOG_DATA,
                   encode(MyweblogData(now, now, None, now, (), bookings)))


def send_failure(h, clock):
    now = clock.now()
    h.mqtt.deliver(TOPIC_MYWEBLOG_DATA,
                   encode(MyweblogData(now, now, "unavailable", None, None, None)))


def lists(h):
    return sum(f["method"] == "Schedule.List" for f in h.mqtt.requests())


def test_book_while_bookings_unknown_creates_only(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED],
                           jobs=[core_job(7, STALE)]) as (h, sp):
            assert [j["timespec"] for j in sp.jobs] == [STALE]  # create-only: kept
            book(h, clock, DEPARTURE)
            await sp.settle()
            assert sorted(j["timespec"] for j in sp.jobs) == sorted([STALE, SPEC])
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is True
            assert plug.next_on_at == clock.now().replace(hour=15)  # the stale job is ignored

    asyncio.run(main())


def test_first_known_bookings_run_no_change_rule_but_full_sync(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED],
                           jobs=[core_job(7, STALE)]) as (h, sp):
            send_data(h, clock, (1, at(clock, hours=13)))
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC]  # stale deleted, new created
            assert switch_sets(h) == []
            assert h.service.registry.plugs[PLUG.id].schedule_synced is True

    asyncio.run(main())


def test_guard_switches_on_after_first_known_bookings(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            await advance(h, clock, sp, 3600)
            send_data(h, clock, (1, at(clock, hours=2)))  # its window started an hour ago
            await sp.settle()
            assert switch_sets(h) == []  # no change rule for the first known bookings
            await advance(h, clock, sp, 1)
            assert [f["params"] for f in switch_sets(h)] == [
                {"id": 0, "on": True, "toggle_after": 3 * 3600 - 1}]

    asyncio.run(main())


def test_data_with_null_bookings_after_known_changes_nothing(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_failure(h, clock)  # still unknown: nothing to learn
            await sp.settle()
            reg = h.service.registry
            assert reg.bookings is None
            send_data(h, clock, (1, at(clock, hours=13)))
            await sp.settle()
            known = reg.bookings
            assert known is not None
            mark = len(h.mqtt.published)
            send_failure(h, clock)
            await sp.settle()
            tick(h, clock)
            await sp.settle()
            assert reg.bookings == known
            assert h.mqtt.requests(mark) == []

    asyncio.run(main())


def test_invalid_data_message_is_ignored_with_a_warning(tmp_path, clock, caplog):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            h.mqtt.deliver(TOPIC_MYWEBLOG_DATA, b"not json")
            await sp.settle()
            assert h.service.registry.bookings is None

    asyncio.run(main())
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_stored_bookings_carry_no_names(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock, (1, at(clock, hours=13)))
            await sp.settle()
            (stored,) = h.service.registry.bookings
            assert stored.booker is None and stored.booking_type is None

    asyncio.run(main())


def test_contained_booking_added_while_guard_waits_still_guards(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock)
            await sp.settle()
            departure = at(clock, hours=1)  # the window started 4 h ago and is unconfirmed
            h.service.registry.book(PLUG.id, departure)
            send_data(h, clock, (1, departure))  # the same window again, from MyWeblog
            await sp.settle()
            assert switch_sets(h) == []
            await advance(h, clock, sp, 1)
            assert len(switch_sets(h)) == 1

    asyncio.run(main())


def test_data_change_unreachable_plug_sends_nothing_then_guard_starts_it(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock)
            await sp.settle()
            h.mqtt.deliver(f"{PREFIX}/online", b"false")
            await settle()
            send_data(h, clock, (1, at(clock, hours=2)))  # a running window
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert switch_sets(h) == [] and plug.confirmed == set()
            h.mqtt.deliver(f"{PREFIX}/online", b"true")
            await sp.settle()
            await advance(h, clock, sp, 1)
            assert [f["params"] for f in switch_sets(h)] == [
                {"id": 0, "on": True, "toggle_after": 3 * 3600 - 1}]

    asyncio.run(main())


def test_failed_sync_waits_for_retry_deadline(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, fail={"Schedule.Create"}) as (h, sp):
            book(h, clock, DEPARTURE)
            await sp.settle()
            assert h.service.registry.plugs[PLUG.id].schedule_synced is False
            n = lists(h)
            for _ in range(25):
                tick(h, clock)  # the desired set is unchanged: only the deadline restarts it
                await sp.settle()
            assert lists(h) == n
            tick(h, clock, 10)
            await sp.settle()
            assert lists(h) == n + 1

    asyncio.run(main())


def test_sync_forced_on_start_reconnect_regained_contact_and_known(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock) as (h, sp):
            assert lists(h) == 1  # start
            h.mqtt.connect()
            await sp.settle()
            assert lists(h) == 2  # reconnect
            h.mqtt.deliver(f"{PREFIX}/online", b"false")
            h.mqtt.deliver(f"{PREFIX}/online", b"true")
            await sp.settle()
            tick(h, clock)
            await sp.settle()
            assert lists(h) == 3  # regained contact
            send_data(h, clock)
            await sp.settle()
            assert lists(h) == 4  # the bookings became known

    asyncio.run(main())


def test_create_only_pass_does_not_count_once_bookings_known(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED],
                           jobs=[core_job(7, STALE)]) as (h, sp):
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is True and [j["timespec"] for j in sp.jobs] == [STALE]
            send_data(h, clock)  # known, and nothing booked
            await sp.settle()
            assert sp.jobs == []  # the full sync ran
            assert plug.schedule_synced is True and plug.next_on_at is None

    asyncio.run(main())


def test_sync_rerun_when_desired_set_changes_mid_pass(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock, (1, at(clock, hours=13)))
            await sp.settle()
            plug = h.service.registry.plugs[PLUG.id]
            assert [j["timespec"] for j in sp.jobs] == [SPEC]
            first = plug.next_on_at
            sp.hold.add("Schedule.List")
            send_data(h, clock, (2, at(clock, hours=14)))
            await settle()  # a pass for the 21:00Z booking waits for its List
            send_data(h, clock, (3, at(clock, hours=15)))  # the desired set changes again
            await settle()
            sp.hold.clear()
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC]  # the stale pass changed nothing
            assert plug.next_on_at == first  # and did not report its own set as installed
            tick(h, clock)
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC_22]
            assert plug.schedule_synced is True
            assert plug.next_on_at == clock.now().replace(hour=17) - timedelta(seconds=1)

    asyncio.run(main())


def test_sync_creates_one_job_per_window_and_next_on_at_earliest(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock, (1, at(clock, hours=13)), (2, at(clock, hours=37)))
            book(h, clock, "2026-11-29T22:00:00Z")
            await sp.settle()
            assert sorted(j["timespec"] for j in sp.jobs) == sorted(
                [SPEC, SPEC_22, "0 0 16 30 11 * 2026"])
            plug = h.service.registry.plugs[PLUG.id]
            assert plug.schedule_synced is True
            assert plug.next_on_at == clock.now().replace(hour=15)

    asyncio.run(main())


def test_follow_off_deletes_myweblog_jobs_keeps_manual(tmp_path, clock):
    async def main():
        async with started(tmp_path, clock, plugs=[LINKED]) as (h, sp):
            send_data(h, clock, (1, at(clock, hours=13)))
            book(h, clock, "2026-11-29T22:00:00Z")
            await sp.settle()
            assert sorted(j["timespec"] for j in sp.jobs) == sorted([SPEC, SPEC_22])
            h.mqtt.deliver(TOPIC_COMMAND, json.dumps(
                {"v": 1, "id": "link-1", "sent_at": to_iso(clock.now()), "action": "link",
                 "plug": PLUG.id, "object_id": 7, "follow": False}).encode())
            await sp.settle()
            assert [j["timespec"] for j in sp.jobs] == [SPEC_22]

    asyncio.run(main())
