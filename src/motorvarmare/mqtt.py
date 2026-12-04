"""Shared MQTT client for `core` and `web`.

paho-mqtt runs the network in its own thread. Everything that reaches the
caller's code (messages and `on_connect`) is handed over to the asyncio loop with
`call_soon_threadsafe`, so handlers always run in the loop's thread.
"""

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)

QOS = 1


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes
    retain: bool


Handler = Callable[[Message], None]
Will = tuple[str, bytes, bool]
MqttFactory = Callable[[str, Will | None, Callable[[], None]], "MqttClient"]


class MqttClient:
    def __init__(self, host: str, port: int, user: str, password: str, client_id: str,
                 loop: asyncio.AbstractEventLoop,
                 will: Will | None = None):
        self._host = host
        self._port = port
        self._loop = loop
        self._subs: list[tuple[str, Handler]] = []
        self._lock = threading.Lock()
        self._connected = False
        self._offline_warned = False  # at most one warning per disconnect
        self._stopped = False
        self.on_connect: Callable[[], None] | None = None

        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                   protocol=mqtt.MQTTv311, clean_session=True)
        self._client.username_pw_set(user, password)
        if will is not None:
            topic, payload, retain = will
            self._client.will_set(topic, payload, qos=QOS, retain=retain)
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message

    # --- called from the loop -------------------------------------------------

    def subscribe(self, pattern: str, handler: Handler) -> None:
        """The handler is called in the loop. The subscription is renewed on reconnect."""
        with self._lock:
            self._subs.append((pattern, handler))
            if self._connected:
                self._subscribe(pattern)

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def publish(self, topic: str, payload: bytes, retain: bool = False) -> bool:
        """True if the message was sent. While disconnected nothing is queued (paho queues QoS 1
        without limit and resends after reconnect, when it is stale), and false is returned."""
        if not self.connected:
            if not self._offline_warned:
                self._offline_warned = True
                log.warning("MQTT is disconnected; publishes are skipped until the connection "
                            "is back")
            return False
        info = self._client.publish(topic, payload, qos=QOS, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            log.warning("Publish to %s failed: %s", topic, mqtt.error_string(info.rc))
            return False
        return True

    def start(self) -> None:
        self._client.reconnect_delay_set(1, 30)
        self._client.connect_async(self._host, self._port)
        self._client.loop_start()

    def stop(self) -> None:
        """Clean disconnect (no LWT). No handlers are called afterwards."""
        self._stopped = True
        self._client.disconnect()
        self._client.loop_stop()

    # --- called from the paho thread --------------------------------------------

    def _subscribe(self, pattern: str) -> None:
        rc, _mid = self._client.subscribe(pattern, QOS)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            log.warning("Subscription to %s failed: %s",
                        pattern, mqtt.error_string(rc))

    def _handle_connect(self, _client, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            log.warning("MQTT connection refused: %s", reason_code)
            return
        log.info("Connected to MQTT at %s:%s", self._host, self._port)
        with self._lock:
            self._connected = True
            self._offline_warned = False
            for pattern in dict.fromkeys(p for p, _h in self._subs):
                self._subscribe(pattern)
        self._call_soon(self._run_on_connect)

    def _handle_disconnect(self, _client, _userdata, _flags, reason_code, _props) -> None:
        with self._lock:
            self._connected = False
        if not self._stopped:
            log.warning("MQTT connection lost (%s), reconnecting", reason_code)

    def _handle_message(self, _client, _userdata, msg: mqtt.MQTTMessage) -> None:
        message = Message(msg.topic, msg.payload, bool(msg.retain))
        with self._lock:
            handlers = [h for p, h in self._subs if mqtt.topic_matches_sub(p, msg.topic)]
        for handler in handlers:
            self._call_soon(handler, message)

    def _call_soon(self, fn: Callable, *args) -> None:
        if self._stopped:
            return
        try:
            self._loop.call_soon_threadsafe(self._run, fn, *args)
        except RuntimeError:
            # The loop is closed: the process is shutting down.
            pass

    # --- runs in the loop ---------------------------------------------------------

    def _run_on_connect(self) -> None:
        if self.on_connect is not None:
            self.on_connect()

    def _run(self, fn: Callable, *args) -> None:
        if self._stopped:
            return
        try:
            fn(*args)
        except Exception:
            log.exception("Error in MQTT handler")
