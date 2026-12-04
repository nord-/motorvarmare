"""motorvarmare-myweblog: fetches objects and bookings from MyWeblog and publishes them.

Nothing here decides anything: `core` reads the retained `data` message. The booker's name
and booking type are only held in memory and in that message, and never logged.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from motorvarmare.clock import Clock
from motorvarmare.contracts import (
    FETCH_MIN_SECONDS, MYWEBLOG_MQTT_CLIENT_ID, TOPIC_MYWEBLOG_DATA, TOPIC_MYWEBLOG_FETCH,
    TOPIC_MYWEBLOG_ONLINE, MyweblogData, encode)
from motorvarmare.mqtt import MqttClient, MqttFactory
from motorvarmare.myweblog.client import FetchError, FetchResult

log = logging.getLogger(__name__)

POLL_SECONDS = 1800
TICK_SECONDS = 1.0


class MyweblogService:
    def __init__(self, clock: Clock, mqtt_factory: MqttFactory,
                 fetch: Callable[[datetime], FetchResult]) -> None:
        self._clock = clock
        self._factory = mqtt_factory
        self._fetch = fetch
        self._mqtt: MqttClient | None = None
        self._stopping = asyncio.Event()
        self._lock = asyncio.Lock()
        self._start = clock.monotonic()
        self._next_due = self._start  # the first fetch runs at start
        self._last_begin: float | None = None
        self._pending = False
        self._failing = False
        self._last_ok: FetchResult | None = None
        self._fetched_at: datetime | None = None
        self._data: bytes | None = None

    # --- lifecycle ---------------------------------------------------------------

    async def run(self) -> None:
        mqtt = self._factory(MYWEBLOG_MQTT_CLIENT_ID, (TOPIC_MYWEBLOG_ONLINE, b"false", True),
                             self._on_connect)
        self._mqtt = mqtt
        mqtt.subscribe(TOPIC_MYWEBLOG_FETCH, self._on_fetch_request)
        mqtt.start()
        try:
            while not self._stopping.is_set():
                try:
                    await self.step()
                except Exception:
                    log.exception("Unexpected error in the MyWeblog service")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), TICK_SECONDS)
        finally:
            # A clean disconnect gives no LWT, so `online` is cleared here.
            mqtt.publish(TOPIC_MYWEBLOG_ONLINE, b"false", retain=True)
            mqtt.stop()

    def request_stop(self) -> None:
        self._stopping.set()

    # --- MQTT --------------------------------------------------------------------

    def _on_connect(self) -> None:
        assert self._mqtt is not None
        self._mqtt.publish(TOPIC_MYWEBLOG_ONLINE, b"true", retain=True)
        if self._data is not None:
            self._mqtt.publish(TOPIC_MYWEBLOG_DATA, self._data, retain=True)

    def _on_fetch_request(self, _msg) -> None:
        """Fetch now. The payload is not read."""
        if self._pending:
            return
        if (self._last_begin is not None
                and self._clock.monotonic() - self._last_begin < FETCH_MIN_SECONDS):
            return
        self._pending = True

    # --- fetching ------------------------------------------------------------------

    async def step(self) -> None:
        """One loop iteration: runs one fetch if it is due or was requested."""
        async with self._lock:
            now = self._clock.monotonic()
            if not self._pending and now < self._next_due:
                return
            self._pending = False
            self._last_begin = now
            began = self._clock.now()
            error: str | None = None
            try:
                result = await asyncio.to_thread(self._fetch, began)
            except FetchError as e:
                error = e.code
                self._note_failure(e.code, e.detail)
            except Exception as e:  # noqa: BLE001 - anything else counts as unavailable
                error = "unavailable"
                self._note_failure(error, type(e).__name__)
            else:
                self._last_ok = result
                self._fetched_at = began
                self._note_success()
            end = self._clock.monotonic()
            periods = int((end - self._start) // POLL_SECONDS) + 1
            self._next_due = self._start + periods * POLL_SECONDS
            next_at = self._clock.now() + timedelta(seconds=self._next_due - end)
            self._publish(began, next_at, error)

    def _note_failure(self, code: str, detail: str | None) -> None:
        if self._failing:
            log.debug("MyWeblog fetch failed: %s (%s)", code, detail)
        else:
            log.info("MyWeblog fetch failed: %s (%s)", code, detail)
        self._failing = True

    def _note_success(self) -> None:
        if self._failing:
            log.info("MyWeblog fetch recovered")
        else:
            log.debug("MyWeblog fetch succeeded")
        self._failing = False

    def _publish(self, began: datetime, next_at: datetime, error: str | None) -> None:
        ok = self._last_ok
        self._data = encode(MyweblogData(
            last_attempt_at=began, next_at=next_at, error=error,
            fetched_at=self._fetched_at,
            objects=ok.objects if ok else None,
            bookings=ok.bookings if ok else None))
        if self._mqtt is not None:
            self._mqtt.publish(TOPIC_MYWEBLOG_DATA, self._data, retain=True)
