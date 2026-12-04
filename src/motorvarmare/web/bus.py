"""The web MQTT bus: latest `state`/`config`/`core/online` in memory and commands with replies."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol

from motorvarmare.clock import Clock
from motorvarmare.contracts import (
    SCHEMA_VERSION,
    TOPIC_COMMAND,
    TOPIC_CONFIG,
    TOPIC_CORE_ONLINE,
    TOPIC_MYWEBLOG_DATA,
    TOPIC_MYWEBLOG_FETCH,
    TOPIC_MYWEBLOG_ONLINE,
    TOPIC_STATE,
    WEB_CLIENT_ID,
    Command,
    Config,
    ContractError,
    MyweblogData,
    Reply,
    State,
    decode_config,
    decode_myweblog_data,
    decode_reply,
    decode_state,
    encode,
    to_iso,
)
from motorvarmare.mqtt import Message, MqttClient
from motorvarmare.settings import WebSettings

log = logging.getLogger(__name__)

REPLY_PREFIX = "motorvarmare/reply/"
REPLY_PATTERN = REPLY_PREFIX + "#"


class Bus(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def state(self) -> State | None: ...

    def config(self) -> Config | None: ...

    def core_online(self) -> bool: ...

    def myweblog(self) -> MyweblogData | None:
        """The latest `data`, with the last non-null results kept across failed attempts."""
        ...

    def myweblog_online(self) -> bool: ...

    def request_fetch(self) -> bool:
        """Asks the myweblog service to fetch now. False if the publish failed."""
        ...

    def is_stale(self) -> bool: ...

    def state_age(self) -> float | None:
        """Seconds since the latest fresh `state` (monotonic clock), otherwise None."""
        ...

    async def send(self, action: str, fields: dict[str, Any]) -> Reply: ...


class WebBus:
    def __init__(self, settings: WebSettings, clock: Clock,
                 mqtt_factory: Callable[..., Any] = MqttClient,
                 reply_timeout: float = 8.0):
        self._settings = settings
        self._clock = clock
        self._mqtt_factory = mqtt_factory
        self._reply_timeout = reply_timeout
        self._client: Any = None
        self._state: State | None = None
        self._config: Config | None = None
        self._core_online = False
        self._myweblog: MyweblogData | None = None
        self._myweblog_online = False
        self._fresh_at: float | None = None
        self._pending: dict[str, asyncio.Future[Reply]] = {}

    async def start(self) -> None:
        s = self._settings
        self._client = self._mqtt_factory(s.mqtt_host, s.mqtt_port, s.mqtt_user, s.mqtt_password,
                                          WEB_CLIENT_ID, asyncio.get_running_loop(), will=None)
        for pattern in (TOPIC_STATE, TOPIC_CONFIG, TOPIC_CORE_ONLINE, TOPIC_MYWEBLOG_DATA,
                        TOPIC_MYWEBLOG_ONLINE, REPLY_PATTERN):
            self._client.subscribe(pattern, self.handle)
        self._client.start()

    async def stop(self) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(Reply.error_of("internal"))
        self._pending.clear()
        if self._client is not None:
            self._client.stop()
            self._client = None

    def state(self) -> State | None:
        return self._state

    def config(self) -> Config | None:
        return self._config

    def core_online(self) -> bool:
        return self._core_online

    def myweblog(self) -> MyweblogData | None:
        return self._myweblog

    def myweblog_online(self) -> bool:
        return self._myweblog_online

    def request_fetch(self) -> bool:
        if self._client is None:
            return False
        payload = json.dumps({"v": SCHEMA_VERSION, "sent_at": to_iso(self._clock.now())},
                             separators=(",", ":")).encode()
        return bool(self._client.publish(TOPIC_MYWEBLOG_FETCH, payload))

    def state_age(self) -> float | None:
        if self._fresh_at is None:
            return None
        return self._clock.monotonic() - self._fresh_at

    def is_stale(self) -> bool:
        age = self.state_age()
        return age is None or age >= self._settings.state_stale_seconds

    def handle(self, msg: Message) -> None:
        try:
            if msg.topic == TOPIC_STATE:
                self._state = decode_state(msg.payload)
                # A retained message on (re)connect may be old: stale until the next regular one.
                self._fresh_at = None if msg.retain else self._clock.monotonic()
            elif msg.topic == TOPIC_CONFIG:
                self._config = decode_config(msg.payload)
            elif msg.topic == TOPIC_CORE_ONLINE:
                self._core_online = self._decode_online(msg.payload)
            elif msg.topic == TOPIC_MYWEBLOG_DATA:
                self._handle_myweblog_data(decode_myweblog_data(msg.payload))
            elif msg.topic == TOPIC_MYWEBLOG_ONLINE:
                self._myweblog_online = self._decode_online(msg.payload)
            elif msg.topic.startswith(REPLY_PREFIX):
                self._handle_reply(msg)
        except ContractError as e:
            log.warning("Invalid message on %s ignored: %s", msg.topic, e)

    def _handle_myweblog_data(self, data: MyweblogData) -> None:
        previous = self._myweblog
        if data.bookings is None and previous is not None and previous.bookings is not None:
            # A failed attempt carries no results: keep the last good ones next to the new status.
            data = replace(data, fetched_at=previous.fetched_at, objects=previous.objects,
                           bookings=previous.bookings)
        self._myweblog = data

    @staticmethod
    def _decode_online(payload: bytes) -> bool:
        text = payload.strip()
        if text == b"true":
            return True
        if text == b"false":
            return False
        raise ContractError(f"Invalid online flag: {payload!r}")

    def _handle_reply(self, msg: Message) -> None:
        command_id = msg.topic[len(REPLY_PREFIX):]
        future = self._pending.get(command_id)
        if future is None or future.done():
            return  # unknown or already finished command
        try:
            reply = decode_reply(msg.payload)
        except ContractError as e:
            log.warning("Invalid reply on %s: %s", msg.topic, e)
            reply = Reply.error_of("internal")
        future.set_result(reply)

    async def send(self, action: str, fields: dict[str, Any]) -> Reply:
        if self._client is None:
            return Reply.error_of("internal")
        command_id = str(uuid.uuid4())
        command = Command(command_id, self._clock.now(), action, **fields)
        future: asyncio.Future[Reply] = asyncio.get_running_loop().create_future()
        self._pending[command_id] = future
        try:
            if not self._client.publish(TOPIC_COMMAND, encode(command)):
                return Reply.error_of("internal")  # disconnected: reply immediately
            return await asyncio.wait_for(future, self._reply_timeout)
        except TimeoutError:
            return Reply.error_of("timeout")
        finally:
            self._pending.pop(command_id, None)
