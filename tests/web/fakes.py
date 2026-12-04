"""Fake bus and sample state for web tests.

Imported with `from web.fakes import FakeBus, sample_state` (`tests` is on the pythonpath).
"""

from datetime import UTC, datetime
from typing import Any

from motorvarmare.contracts import (Config, MyweblogData, PlugConfig, PlugStatus, Reply,
                                    State)

NOW = datetime(2026, 11, 29, 8, 41, tzinfo=UTC)


def _plug(id: str, name: str, **kw) -> PlugStatus:
    values: dict[str, Any] = dict(
        reachable=True, output=False, apower=0.0, low_power=False, auto_off_ok=True,
        auto_off_delay=28800, auto_off_at=None, next_on_at=None, rssi=-60,
        last_seen=NOW, fw="1.0.0")
    values.update(kw)
    return PlugStatus(id=id, name=name, **values)


def sample_state() -> State:
    return State(NOW, (
        _plug("p1", "SE-ABC", output=True, apower=512.0,
              auto_off_at=datetime(2026, 11, 29, 13, 32, tzinfo=UTC)),
        _plug("p2", "SE-DEF", output=False,
              next_on_at=datetime(2026, 11, 30, 1, 0, tzinfo=UTC)),
        _plug("p3", "SE-GHI", output=True, apower=0.0, low_power=True,
              auto_off_at=datetime(2026, 11, 29, 17, 5, tzinfo=UTC)),
        _plug("p4", "SE-JKL", reachable=False, output=None, apower=None, auto_off_ok=None,
              auto_off_delay=None, rssi=None, last_seen=None, fw=None),
    ))


def sample_config() -> Config:
    return Config(tuple(PlugConfig(p.id, f"fake-prefix-{p.id}", f"fake-device-{p.id}", p.name)
                        for p in sample_state().plugs))


class FakeBus:
    """Implements the whole `Bus`. Settable state; sent commands are collected in `.sent`."""

    def __init__(self, state: State | None = None, config: Config | None = None,
                 core_online: bool = True, stale: bool = False,
                 reply: Reply | None = None, myweblog: MyweblogData | None = None,
                 myweblog_online: bool = True):
        self._state = state
        self._config = config
        self._core_online = core_online
        self._stale = stale
        self._myweblog = myweblog
        self._myweblog_online = myweblog_online
        self.fetch_ok = True
        self.fetches = 0
        self.reply = reply or Reply(ok=True)
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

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
        self.fetches += 1
        return self.fetch_ok

    def is_stale(self) -> bool:
        return self._stale or self._state is None

    def state_age(self) -> float | None:
        return None if self._state is None else (90.0 if self._stale else 5.0)

    async def send(self, action: str, fields: dict[str, Any]) -> Reply:
        self.sent.append((action, dict(fields)))
        return self.reply
