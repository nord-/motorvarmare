"""Discovered plugs that are not yet adopted."""

import logging
from collections.abc import Callable

from motorvarmare.clock import Clock
from motorvarmare.contracts import Discovered
from motorvarmare.core.plugs import Contact
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus

log = logging.getLogger(__name__)

_IGNORED_SECONDS = 3600


class Discovery:
    def __init__(self, clock: Clock, contact_factory: Callable[[], Contact],
                 max_entries: int = 20, retry_seconds: float = 300):
        self._clock = clock
        self._factory = contact_factory
        self._max = max_entries
        self._retry = retry_seconds
        self._entries: dict[str, tuple[DeviceInfo, Discovered, Contact]] = {}
        self._probing: set[str] = set()
        self._backoff: dict[str, float] = {}
        self._ignored: dict[str, float] = {}

    def _prune(self) -> None:
        now = self._clock.monotonic()
        self._backoff = {p: t for p, t in self._backoff.items() if t > now}
        self._ignored = {p: t for p, t in self._ignored.items() if now - t < _IGNORED_SECONDS}

    def observe(self, prefix: str) -> bool:
        """True if a probe (GetDeviceInfo and GetStatus) should be sent to the prefix."""
        self._prune()
        entry = self._entries.get(prefix)
        if entry is not None:
            entry[2].heard()
            return False
        if prefix in self._probing:
            return False
        until = self._backoff.get(prefix)
        if until is not None:
            if self._clock.monotonic() < until:
                return False
            del self._backoff[prefix]
        self._probing.add(prefix)
        return True

    def _back_off(self, prefix: str) -> None:
        self._backoff[prefix] = self._clock.monotonic() + self._retry

    def _add(self, prefix: str, info: DeviceInfo) -> bool:
        if prefix in self._entries:
            return False
        if len(self._entries) >= self._max:
            if prefix not in self._ignored:
                self._ignored[prefix] = self._clock.monotonic()
                log.warning("More than %d discovered plugs; ignoring %s", self._max, prefix)
            return False
        contact = self._factory()
        contact.heard()
        self._entries[prefix] = (info, Discovered(prefix, info.model, self._clock.now()),
                                 contact)
        self._ignored.pop(prefix, None)
        log.info("Discovered plug %s (%s)", prefix, info.model)
        return True

    def probe_result(self, prefix: str, info: DeviceInfo | None,
                     status: DeviceStatus | None) -> bool:
        self._probing.discard(prefix)
        if info is None or status is None or status.switch is None:
            self._back_off(prefix)
            return False
        if not self._add(prefix, info):
            self._back_off(prefix)
            return False
        return True

    def add_direct(self, prefix: str, info: DeviceInfo) -> None:
        self._add(prefix, info)

    def drop(self, prefix: str) -> None:
        self._entries.pop(prefix, None)

    def offline(self, prefix: str) -> None:
        self.drop(prefix)

    def polls_due(self) -> list[str]:
        due = []
        for prefix, (_, _, contact) in self._entries.items():
            if contact.needs_poll():
                contact.polled()
                due.append(prefix)
        return due

    def expire(self) -> list[str]:
        gone = [p for p, (_, _, contact) in self._entries.items() if contact.timed_out()]
        for prefix in gone:
            del self._entries[prefix]
        return gone

    def get(self, prefix: str) -> tuple[DeviceInfo, Discovered] | None:
        entry = self._entries.get(prefix)
        return None if entry is None else (entry[0], entry[1])

    def entries(self) -> tuple[Discovered, ...]:
        return tuple(d for _, d, _ in self._entries.values())
