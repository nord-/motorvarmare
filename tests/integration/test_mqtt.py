"""The MQTT wrapper: the paho thread hands messages to the asyncio loop."""

import asyncio
import gc
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from integration.broker import REPO, Collector, connect, dev_passwords, unique_id, wait_until
from motorvarmare.mqtt import Message, MqttClient

pytestmark = pytest.mark.integration

PASSWORD = dev_passwords()["core"]


def make_client(broker, loop, client_id=None, will=None) -> MqttClient:
    return MqttClient("127.0.0.1", broker.port, "core", PASSWORD,
                      client_id or unique_id("mv-test"), loop, will=will)


def publisher(broker):
    return connect(broker, "core", PASSWORD, unique_id("pub"))


async def eventually(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


async def started(client: MqttClient) -> list[int]:
    """Starts the client and waits for the first `on_connect`. The list counts the calls."""
    calls: list[int] = []
    client.on_connect = lambda: calls.append(threading.get_ident())
    client.start()
    assert await eventually(lambda: calls), "no connection"
    return calls


def clear_retained(pub, topic: str) -> None:
    pub.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)


def test_handler_runs_in_loop_thread(broker):
    topic = f"t/{unique_id('thread')}"

    async def main():
        loop_thread = threading.get_ident()
        client = make_client(broker, asyncio.get_running_loop())
        received: list[tuple[int, Message]] = []
        client.subscribe(topic, lambda m: received.append((threading.get_ident(), m)))
        try:
            calls = await started(client)
            publisher(broker).publish(topic, b"hej", qos=1)
            assert await eventually(lambda: received)
        finally:
            client.stop()
        assert calls == [loop_thread]
        thread, msg = received[0]
        assert thread == loop_thread
        assert msg == Message(topic, b"hej", False)

    asyncio.run(main())


def test_wildcard_dispatch(broker):
    async def main():
        client = make_client(broker, asyncio.get_running_loop())
        wild: list[str] = []
        exact: list[str] = []
        client.subscribe("+/status/switch:0", lambda m: wild.append(m.topic))
        client.subscribe("a/b/status/switch:0", lambda m: exact.append(m.topic))
        try:
            await started(client)
            pub = publisher(broker)
            pub.publish("a/status/switch:0", b"1", qos=1)
            pub.publish("a/b/status/switch:0", b"2", qos=1)
            # The same sender is delivered in order: once the second has arrived,
            # the first has too.
            assert await eventually(lambda: exact)
        finally:
            client.stop()
        assert "a/status/switch:0" in wild
        assert "a/b/status/switch:0" not in wild
        assert exact == ["a/b/status/switch:0"]

    asyncio.run(main())


def test_subscribe_after_connect(broker):
    topic = f"t/{unique_id('late')}"

    async def main():
        client = make_client(broker, asyncio.get_running_loop())
        received: list[Message] = []
        try:
            await started(client)
            client.subscribe(topic, received.append)
            pub = publisher(broker)
            # The subscription is asynchronous: publish until it has taken effect.
            for _ in range(100):
                pub.publish(topic, b"x", qos=1)
                if await eventually(lambda: received, 0.05):
                    break
            assert received
        finally:
            client.stop()

    asyncio.run(main())


def test_retain_flag_passed_through(broker):
    topic = f"t/{unique_id('retain')}"
    pub = publisher(broker)
    pub.publish(topic, b"kvar", qos=1, retain=True).wait_for_publish(5)

    async def main():
        client = make_client(broker, asyncio.get_running_loop())
        received: list[Message] = []
        client.subscribe(topic, received.append)
        try:
            await started(client)
            assert await eventually(lambda: received)
            client.publish(topic, b"live")
            assert await eventually(lambda: len(received) >= 2)
        finally:
            client.stop()
        assert received[0] == Message(topic, b"kvar", True)
        assert received[1] == Message(topic, b"live", False)

    try:
        asyncio.run(main())
    finally:
        clear_retained(pub, topic)


def test_publish_retained(broker):
    topic = f"t/{unique_id('pubret')}"
    pub = publisher(broker)

    async def main():
        client = make_client(broker, asyncio.get_running_loop())
        try:
            await started(client)
            client.publish(topic, b"sparad", retain=True)
            listener = Collector(publisher(broker), topic)
            assert await eventually(lambda: listener.payloads(topic))
            assert listener.payloads(topic) == [b"sparad"]
        finally:
            client.stop()

    try:
        asyncio.run(main())
    finally:
        clear_retained(pub, topic)


def test_on_connect_called_after_reconnect(broker):
    client_id = unique_id("reconnect")
    topic = f"t/{unique_id('resub')}"

    async def main():
        client = make_client(broker, asyncio.get_running_loop(), client_id=client_id)
        received: list[Message] = []
        client.subscribe(topic, received.append)
        try:
            calls = await started(client)
            assert len(calls) == 1
            # The same client id takes over the connection and disconnects at once.
            usurper = connect(broker, "core", PASSWORD, client_id)
            usurper.disconnect()
            usurper.loop_stop()
            assert await eventually(lambda: len(calls) >= 2, 15)
            # The subscription was renewed after the reconnect.
            publisher(broker).publish(topic, b"igen", qos=1)
            assert await eventually(lambda: received)
        finally:
            client.stop()

    asyncio.run(main())


def test_no_handlers_after_stop(broker):
    topic = f"t/{unique_id('stopped')}"

    async def main():
        client = make_client(broker, asyncio.get_running_loop())
        received: list[Message] = []
        client.subscribe(topic, received.append)
        await started(client)
        pub = publisher(broker)
        # The subscription is asynchronous: wait until a message has arrived.
        for _ in range(100):
            pub.publish(topic, b"x", qos=1)
            if await eventually(lambda: received, 0.05):
                break
        assert received
        received.clear()
        # The loop is blocked while the paho thread queues a message, and
        # stop() runs before the loop gets to run the handler.
        pub.publish(topic, b"sent", qos=1).wait_for_publish(5)
        time.sleep(0.5)
        client.stop()
        await asyncio.sleep(0.3)
        assert received == []

    asyncio.run(main())


WILL_CLIENT = """
import asyncio, sys
from motorvarmare.mqtt import MqttClient
port, password, client_id, topic = sys.argv[1:5]
loop = asyncio.new_event_loop()
client = MqttClient("127.0.0.1", int(port), "core", password, client_id, loop,
                    will=(topic, b"false", True))
client.on_connect = lambda: print("connected", flush=True)
client.start()
loop.run_forever()
"""


def spawn_will_client(broker, topic: str) -> subprocess.Popen:
    env = dict(os.environ, PYTHONPATH=str(REPO / "src"))
    proc = subprocess.Popen(
        [sys.executable, "-c", WILL_CLIENT, str(broker.port), PASSWORD,
         unique_id("will"), topic],
        stdout=subprocess.PIPE, env=env)
    ready, _, _ = select.select([proc.stdout], [], [], 10)
    if not ready or proc.stdout.readline().strip() != b"connected":
        proc.kill()
        proc.wait()
        pytest.fail("the subprocess did not connect")
    return proc


def test_will_published_retained_on_unclean_exit(broker):
    topic = "t/will"
    pub = publisher(broker)
    clear_retained(pub, topic)
    # The listener sees the LWT live, so we know when it remains as retained.
    live = Collector(publisher(broker), topic)
    proc = spawn_will_client(broker, topic)
    try:
        proc.send_signal(signal.SIGKILL)
        proc.wait(5)
        assert wait_until(lambda: live.payloads(topic) == [b"false"])

        async def main():
            client = make_client(broker, asyncio.get_running_loop())
            received: list[Message] = []
            client.subscribe(topic, received.append)
            try:
                await started(client)
                assert await eventually(lambda: received)
            finally:
                client.stop()
            assert received == [Message(topic, b"false", True)]

        asyncio.run(main())
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        clear_retained(pub, topic)


def test_no_will_on_clean_stop(broker):
    topic = f"t/{unique_id('cleanwill')}"
    live = Collector(publisher(broker), topic)

    async def main():
        client = make_client(broker, asyncio.get_running_loop(),
                             will=(topic, b"false", True))
        await started(client)
        client.stop()

    asyncio.run(main())
    # Without DISCONNECT the socket would be closed here and the LWT sent.
    gc.collect()
    time.sleep(0.5)
    assert live.payloads(topic) == []


def test_publish_while_disconnected_is_not_queued(caplog):
    """Nothing is queued while disconnected (paho would otherwise queue QoS 1 without a cap), and the warning is logged once."""
    with socket.socket() as s:  # a port where no broker is listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def main():
        client = MqttClient("127.0.0.1", port, "core", PASSWORD, unique_id("offline"),
                            asyncio.get_running_loop())
        client.start()
        try:
            assert client.connected is False
            with caplog.at_level("WARNING", logger="motorvarmare.mqtt"):
                assert client.publish("t/x", b"1") is False
                assert client.publish("t/x", b"2", retain=True) is False
            assert client._client._out_messages == {}
            assert [r.message for r in caplog.records].count(
                "MQTT is disconnected; publishes are skipped until the connection "
                "is back") == 1
        finally:
            client.stop()

    asyncio.run(main())


def test_publish_during_disconnect_not_sent_after_reconnect(broker):
    client_id = unique_id("drop")
    topic = f"t/{unique_id('drop')}"

    async def main():
        client = make_client(broker, asyncio.get_running_loop(), client_id=client_id)
        sub = publisher(broker)
        seen = Collector(sub, topic)
        try:
            calls = await started(client)
            assert client.connected and client.publish(topic, b"fore") is True
            # The same client id takes over; the client reconnects after 1 s.
            usurper = connect(broker, "core", PASSWORD, client_id)
            assert await eventually(lambda: not client.connected, 1)
            assert client.publish(topic, b"under") is False
            usurper.disconnect()
            usurper.loop_stop()
            assert await eventually(lambda: len(calls) >= 2 and client.connected, 15)
            assert client.publish(topic, b"efter") is True
            assert await eventually(lambda: b"efter" in seen.payloads())
            assert seen.payloads() == [b"fore", b"efter"]
        finally:
            client.stop()

    asyncio.run(main())
