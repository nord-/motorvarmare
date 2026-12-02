"""Command handling in `core`: validate, execute and reply to commands from `web`."""

import asyncio
import logging
from datetime import datetime
from collections.abc import Awaitable, Callable
from typing import Protocol

from motorvarmare import booking
from motorvarmare.clock import Clock
from motorvarmare.contracts import Command, Reply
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
                 booked: Callable[[Plug], None] = lambda p: None):
        self._registry = registry
        self._rpc = rpc
        self._clock = clock
        self._publish = publish
        self._timeout = rpc_timeout
        self._auto_off = auto_off_seconds
        self._booked = booked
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

    async def _book(self, cmd: Command) -> Reply:
        plug_id = cmd.plug
        async with self._book_lock:
            self._booking.add(plug_id)
            try:
                return await self._book_locked(plug_id, cmd.departure_at)
            finally:
                self._booking.discard(plug_id)

    async def _book_locked(self, plug_id: str | None, departure: datetime | None) -> Reply:
        plug = self._registry.plugs.get(plug_id) if plug_id is not None else None
        if plug is None:
            return Reply.error_of("unknown_plug")
        now = self._clock.now()
        if departure is not None and (message := booking.validate_departure(departure, now)):
            return Reply.error_of("invalid", message)
        new = booking.active(departure, now)
        old = booking.active(plug.config.departure_at, now)
        params: dict | None = None
        if new is not None:
            w = booking.window(new)
            if w.start <= now + booking.BOOK_MARGIN and now < w.end:
                params = {"id": 0, "on": True,
                          "toggle_after": booking.remaining_seconds(w, now, self._auto_off)}
        if params is None and old is not None and booking.running(booking.window(old), now):
            params = {"id": 0, "on": False}
        if params is not None:
            if not plug.reachable:
                return Reply.error_of("unreachable")
            try:
                await asyncio.wait_for(
                    self._rpc.call(plug.config.prefix, "Switch.Set", params,
                                   plug.config.device_id),
                    self._timeout)
            except (RpcTimeout, TimeoutError) as e:
                log.warning("Plug %s did not respond to Switch.Set (%s)", plug.config.id,
                            type(e).__name__)
                return Reply.error_of("timeout")
            except RpcFailed as e:
                return Reply.error_of("internal", e.message)
        try:
            self._registry.book(plug.config.id, departure)
        except RegistryError as e:
            return Reply.error_of(e.code)
        plug.start_confirmed = params is not None and params["on"]
        plug.guard_at = None
        plug.schedule_synced = None
        plug.next_on_at = None
        if params is not None:
            plug.apply_output(params["on"])
        self._booked(plug)
        await self._publish_safely(True)
        return Reply(ok=True)
