"""Command handling in `core`: validate, execute and reply to commands from `web`."""

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta
from collections.abc import Awaitable, Callable
from typing import Protocol

from motorvarmare import booking
from motorvarmare.clock import Clock
from motorvarmare.contracts import Command, MwBooking, PlugConfig, Reply
from motorvarmare.core.plugs import Plug
from motorvarmare.core.registry import Registry, RegistryError

log = logging.getLogger(__name__)

_STALE_SECONDS = 10
_DUPLICATE_SECONDS = 60
_RPC_TIMEOUT = 5.0


class RpcTimeout(Exception):
    """The plug did not answer the RPC in time."""


class RpcFailed(Exception):
    """The plug answered with an `error` frame."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class RpcCaller(Protocol):
    async def call(self, prefix: str, method: str, params: dict,
                   expected_src: str | None) -> dict: ...


class CommandHandler:
    def __init__(self, registry: Registry, rpc: RpcCaller, clock: Clock,
                 publish: Callable[[bool], Awaitable[None]], rpc_timeout: float = _RPC_TIMEOUT,
                 auto_off_seconds: float = 28800,
                 booked: Callable[[Plug], None] = lambda p: None,
                 bookings_known: Callable[[], None] = lambda: None):
        self._registry = registry
        self._rpc = rpc
        self._clock = clock
        self._publish = publish
        self._timeout = rpc_timeout
        self._auto_off = auto_off_seconds
        self._booked = booked
        self._bookings_known = bookings_known
        self._book_lock = asyncio.Lock()
        self._booking: set[str] = set()
        # id -> (monotonic time when the command was seen, future reply)
        self._seen: dict[str, tuple[float, asyncio.Future[Reply]]] = {}

    async def handle(self, cmd: Command) -> Reply:
        now = self._clock.monotonic()
        self._seen = {i: (t, f) for i, (t, f) in self._seen.items()
                      if now - t <= _DUPLICATE_SECONDS or not f.done()}
        while (earlier := self._seen.get(cmd.id)) is not None:
            try:
                return await asyncio.shield(earlier[1])
            except asyncio.CancelledError:
                if not earlier[1].cancelled():
                    raise  # our own task was cancelled
                # The original was cancelled without replying: take over and execute the command.
        future: asyncio.Future[Reply] = asyncio.get_running_loop().create_future()
        self._seen[cmd.id] = (now, future)
        try:
            reply = await self._execute(cmd)
        except asyncio.CancelledError:
            if self._seen.get(cmd.id, (0, None))[1] is future:
                del self._seen[cmd.id]
            future.cancel()
            raise
        except Exception:
            log.exception("Unexpected error in command %s", cmd.action)
            reply = Reply.error_of("internal")
        future.set_result(reply)
        return reply

    def booking_in_progress(self, plug_id: str) -> bool:
        return plug_id in self._booking

    async def _publish_safely(self, config_changed: bool) -> None:
        # The change is already made; the next publish or reconnect corrects the state.
        try:
            await self._publish(config_changed)
        except Exception:
            log.exception("Could not publish state after command")

    async def _execute(self, cmd: Command) -> Reply:
        if (self._clock.now() - cmd.sent_at).total_seconds() > _STALE_SECONDS:
            return Reply.error_of("stale")
        if cmd.action in ("on", "off"):
            return await self._switch(cmd.plug, cmd.action == "on")
        if cmd.action == "book":
            return await self._book(cmd)
        if cmd.action == "link":
            return await self._link(cmd)
        try:
            self._apply(cmd)
        except RegistryError as e:
            return Reply.error_of(e.code)
        await self._publish_safely(True)
        return Reply(ok=True)

    def _apply(self, cmd: Command) -> None:
        reg = self._registry
        if cmd.action == "rename":
            reg.rename(cmd.plug, cmd.name)
        elif cmd.action == "reorder":
            reg.reorder(cmd.order)
        elif cmd.action == "adopt":
            reg.adopt(cmd.prefix, cmd.name)
        elif cmd.action == "remove":
            reg.remove(cmd.plug)
        else:
            raise RegistryError("invalid")

    async def _switch(self, plug_id: str | None, on: bool) -> Reply:
        plug = self._registry.plugs.get(plug_id) if plug_id is not None else None
        if plug is None:
            return Reply.error_of("unknown_plug")
        if not plug.reachable:
            return Reply.error_of("unreachable")
        try:
            await asyncio.wait_for(
                self._rpc.call(plug.config.prefix, "Switch.Set", {"id": 0, "on": on},
                               plug.config.device_id),
                self._timeout)
        except (RpcTimeout, TimeoutError) as e:
            log.warning("Plug %s did not respond to Switch.Set (%s)", plug.config.id,
                        type(e).__name__)
            return Reply.error_of("timeout")
        except RpcFailed as e:
            return Reply.error_of("internal", e.message)
        if self._registry.plugs.get(plug.config.id) is plug:
            plug.apply_output(on)
        await self._publish_safely(False)
        return Reply(ok=True)

    async def _locked(self, plug_id: str | None,
                      run: Callable[[], Awaitable[Reply]]) -> Reply:
        async with self._book_lock:
            self._booking.add(plug_id)
            try:
                return await run()
            finally:
                self._booking.discard(plug_id)

    async def _book(self, cmd: Command) -> Reply:
        return await self._locked(cmd.plug, lambda: self._book_locked(cmd.plug, cmd.departure_at))

    async def _link(self, cmd: Command) -> Reply:
        return await self._locked(cmd.plug, lambda: self._link_locked(cmd))

    async def _book_locked(self, plug_id: str | None, departure: datetime | None) -> Reply:
        plug = self._registry.plugs.get(plug_id) if plug_id is not None else None
        if plug is None:
            return Reply.error_of("unknown_plug")
        if departure is not None and (
                message := booking.validate_departure(departure, self._clock.now())):
            return Reply.error_of("invalid", message)
        return await self._change_locked(
            plug, replace(plug.config, departure_at=departure),
            lambda: self._registry.book(plug.config.id, departure), booking.BOOK_MARGIN)

    async def _link_locked(self, cmd: Command) -> Reply:
        plug = self._registry.plugs.get(cmd.plug) if cmd.plug is not None else None
        if plug is None:
            return Reply.error_of("unknown_plug")
        follow = cmd.follow is not False
        return await self._change_locked(
            plug, replace(plug.config, object_id=cmd.object_id, follow_myweblog=follow),
            lambda: self._registry.link(plug.config.id, cmd.object_id, follow),
            timedelta(0))

    async def _switch_set(self, plug: Plug, params: dict) -> Reply | None:
        """Sends a `Switch.Set`; the error reply if it fails, else `None`."""
        try:
            await asyncio.wait_for(
                self._rpc.call(plug.config.prefix, "Switch.Set", params, plug.config.device_id),
                self._timeout)
        except (RpcTimeout, TimeoutError) as e:
            log.warning("Plug %s did not respond to Switch.Set (%s)", plug.config.id,
                        type(e).__name__)
            return Reply.error_of("timeout")
        except RpcFailed as e:
            return Reply.error_of("internal", e.message)
        return None

    async def _change_locked(self, plug: Plug, new_config: PlugConfig,
                             save: Callable[[], None], margin: timedelta) -> Reply:
        """Apply the change rule for a new config: switch if needed, then save."""
        now = self._clock.now()
        ch = booking.change(self._registry.departures(plug.config, now),
                            self._registry.departures(new_config, now), now, self._auto_off,
                            margin)
        params = ch.params
        if params is not None:
            if not plug.reachable:
                return Reply.error_of("unreachable")
            if (error := await self._switch_set(plug, params)) is not None:
                return error
        try:
            save()
        except RegistryError as e:
            return Reply.error_of(e.code)
        plug.confirmed |= ch.confirm
        plug.guard_at = None
        plug.schedule_synced = None
        plug.next_on_at = None
        if params is not None:
            plug.apply_output(params["on"])
        self._booked(plug)
        await self._publish_safely(True)
        return Reply(ok=True)

    async def apply_bookings(self, bookings: tuple[MwBooking, ...]) -> None:
        """Takes the MyWeblog bookings from a `data` message and applies the change rule.

        There is no one to reply to: a plug that cannot be switched is left to the guard
        (a window that should start) or to its own timer (one that should end).
        """
        # Names are never kept in core.
        stored = tuple(replace(b, booker=None, booking_type=None) for b in bookings)
        reg = self._registry
        async with self._book_lock:
            if reg.bookings is None:
                # Not a change: the next sync runs in full and the guard acts as after a restart.
                reg.bookings = stored
                self._bookings_known()
                await self._publish_safely(False)
                return
            now = self._clock.now()
            plugs = list(reg.plugs.values())
            old = {p.config.id: reg.departures(p.config, now) for p in plugs}
            reg.bookings = stored
            changed = [p for p in plugs if reg.departures(p.config, now) != old[p.config.id]]
            # All marked before the first RPC, so the guard cannot act on a plug that waits.
            self._booking.update(p.config.id for p in changed)
            try:
                # The plugs are independent: one silent plug costs one timeout, not one each.
                await asyncio.gather(*(self._apply_data_change(p, old[p.config.id])
                                       for p in changed))
            finally:
                self._booking.difference_update(p.config.id for p in changed)
            await self._publish_safely(False)

    async def _apply_data_change(self, plug: Plug, old: list[booking.Departure]) -> None:
        if self._registry.plugs.get(plug.config.id) is not plug:
            return  # removed while an earlier plug's RPC was awaited: never switch it now
        now = self._clock.now()
        ch = booking.change(old, self._registry.departures(plug.config, now), now, self._auto_off)
        if ch.params is not None and plug.reachable:
            if await self._switch_set(plug, ch.params) is None:
                if self._registry.plugs.get(plug.config.id) is plug:
                    plug.apply_output(ch.params["on"])
                    plug.confirmed |= ch.confirm
            else:
                log.warning("Plug %s: could not apply a change from MyWeblog; "
                            "the start guard and the plug's timer cover it", plug.config.id)
        self._booked(plug)
