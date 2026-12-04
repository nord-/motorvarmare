"""Registry of adopted plugs. Owns `config.json` via `ConfigStore`."""

import logging
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from motorvarmare.booking import Departure, departures, next_departure
from motorvarmare.clock import Clock
from motorvarmare.contracts import Config, MwBooking, PlugConfig, State
from motorvarmare.core.config_store import ConfigStore
from motorvarmare.core.discovery import Discovery
from motorvarmare.core.plugs import Contact, Plug

log = logging.getLogger(__name__)

_NAME_MAX = 20


class RegistryError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _valid_name(name: str) -> str:
    if not isinstance(name, str):
        raise RegistryError("invalid")
    name = name.strip()
    if not 1 <= len(name) <= _NAME_MAX:
        raise RegistryError("invalid")
    return name


class Registry:
    def __init__(self, store: ConfigStore, clock: Clock, contact_factory: Callable[[], Contact],
                 discovery: Discovery):
        self._store = store
        self._clock = clock
        self._factory = contact_factory
        self._discovery = discovery
        self.config: Config = store.load()
        self.plugs: dict[str, Plug] = {
            p.id: Plug(p, clock, contact_factory()) for p in self.config.plugs}
        # The MyWeblog bookings in memory; `None` means unknown.
        self.bookings: tuple[MwBooking, ...] | None = None

    def by_prefix(self, prefix: str) -> Plug | None:
        return next((p for p in self.plugs.values() if p.config.prefix == prefix), None)

    def _commit(self, plugs: tuple[PlugConfig, ...]) -> None:
        cfg = replace(self.config, plugs=plugs)
        self._store.save(cfg)  # on failure the in-memory state is unchanged
        self.config = cfg

    def adopt(self, prefix: str, name: str) -> PlugConfig:
        name = _valid_name(name)
        found = self._discovery.get(prefix)
        if found is None or self.by_prefix(prefix) is not None:
            raise RegistryError("invalid")
        info, _ = found
        plug_id = secrets.token_hex(4)
        while plug_id in self.plugs:
            plug_id = secrets.token_hex(4)
        pc = PlugConfig(plug_id, prefix, info.id, name)
        self._commit((*self.config.plugs, pc))
        self._discovery.drop(prefix)
        # The prefix was just heard, so the new contact starts out reachable.
        contact = self._factory()
        contact.heard()
        plug = Plug(pc, self._clock, contact)
        plug.on_device_info(info)  # fw is visible immediately, without a new GetDeviceInfo
        self.plugs[plug_id] = plug
        log.info("Adopted plug %s as %s (%s)", prefix, plug_id, name)
        return pc

    def _known(self, plug_id: str) -> Plug:
        plug = self.plugs.get(plug_id)
        if plug is None:
            raise RegistryError("unknown_plug")
        return plug

    def rename(self, plug_id: str, name: str) -> None:
        plug = self._known(plug_id)
        name = _valid_name(name)
        new = replace(plug.config, name=name)
        self._commit(tuple(new if p.id == plug_id else p for p in self.config.plugs))
        plug.config = new

    def book(self, plug_id: str, departure_at: datetime | None) -> None:
        plug = self._known(plug_id)
        new = replace(plug.config, departure_at=departure_at)
        self._commit(tuple(new if p.id == plug_id else p for p in self.config.plugs))
        plug.config = new

    def link(self, plug_id: str, object_id: int | None, follow: bool) -> None:
        plug = self._known(plug_id)
        new = replace(plug.config, object_id=object_id, follow_myweblog=follow)
        self._commit(tuple(new if p.id == plug_id else p for p in self.config.plugs))
        plug.config = new

    def reorder(self, order: list[str] | tuple[str, ...]) -> None:
        ids = [p.id for p in self.config.plugs]
        if (not isinstance(order, (list, tuple)) or len(order) != len(ids)
                or sorted(order) != sorted(ids)):
            raise RegistryError("invalid")
        by_id = {p.id: p for p in self.config.plugs}
        self._commit(tuple(by_id[i] for i in order))

    def remove(self, plug_id: str) -> None:
        plug = self._known(plug_id)
        self._commit(tuple(p for p in self.config.plugs if p.id != plug_id))
        del self.plugs[plug_id]
        log.info("Removed plug %s (%s, %s)", plug_id, plug.config.name, plug.config.prefix)
        if plug.contact.reachable and plug.info is not None:
            self._discovery.add_direct(plug.config.prefix, plug.info)

    def departures(self, pc: PlugConfig, now: datetime) -> list[Departure]:
        """The plug's departures under `pc`, so a command can evaluate a config before saving it."""
        return departures(pc, self.bookings, now)

    def state(self) -> State:
        low = self.config.low_power
        now = self._clock.now()
        return State(
            published_at=now,
            plugs=tuple(
                self.plugs[p.id].snapshot(
                    low, next_departure(self.departures(self.plugs[p.id].config, now)))
                for p in self.config.plugs),
            discovered=self._discovery.entries())
