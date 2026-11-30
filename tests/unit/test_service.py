"""CoreService with a fake MQTT factory: start, routing and publishing."""

import asyncio
import json
import random

import paho.mqtt.client as mqtt

from helpers import load_fixture
from motorvarmare.contracts import (
    CORE_CLIENT_ID, CORE_RPC_TOPIC, TOPIC_COMMAND, TOPIC_CONFIG, TOPIC_CORE_ONLINE,
    TOPIC_STATE, Config, PlugConfig, Reply, decode_config, decode_reply, decode_state,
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
        "switch:0": _recorded_result("Switch.GetConfig"),
        "cloud": {"enable": False},
        "ble": {"enable": False},
        "wifi": {"ap": {"enable": False}},
        "sys": {"device": {"name": name}},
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
}


def test_reconnect_republishes_retained(tmp_path, clock):
    async def main():
        async with Harness(tmp_path, clock, [PLUG]) as h:
            m = h.mqtt
            assert m.client_id == CORE_CLIENT_ID
            assert m.will == (TOPIC_CORE_ONLINE, b"false", True)
            assert m.started
            assert sorted(p for p, _ in m.subs) == sorted(
                [TOPIC_COMMAND, "+/online", "+/status/switch:0", "+/events/rpc", CORE_RPC_TOPIC])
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
            await h.answer_all(RESULTS)
            assert h.service.registry.plugs[PLUG.id].reachable

            m.deliver(f"{PREFIX}/online", b"false")
            await settle()
            assert not h.service.registry.plugs[PLUG.id].reachable
            mark = len(m.published)
            m.deliver(f"{PREFIX}/online", b"true")
            await settle()
            frames = m.requests(mark)
            assert sorted(f["method"] for f in frames) == sorted(
                ["Shelly.GetDeviceInfo", "Shelly.GetStatus", "Shelly.GetConfig"])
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
