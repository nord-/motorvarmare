"""The `motorvarmare-core` service: ties MQTT together with the plug model, discovery,
plug configuration and the commands from `web`.

All logic that can be tested without a broker lives in the neighbouring modules.
This module holds message routing, RPC flows and timing (a tick once per second).
"""

import asyncio
import contextlib
import json
import logging
import random
from collections.abc import Awaitable, Callable

from motorvarmare.booking import (
    GUARD_DELAY, Job, desired_jobs, remaining_seconds, running, running_block, sync_calls, window)
from motorvarmare.clock import Clock
from motorvarmare.contracts import (
    CORE_CLIENT_ID, CORE_RPC_TOPIC, TOPIC_COMMAND, TOPIC_CONFIG, TOPIC_CORE_ONLINE,
    TOPIC_MYWEBLOG_DATA, TOPIC_STATE, Command, ContractError, Reply, decode_command,
    decode_myweblog_data, encode, reply_topic)
from motorvarmare.core.commands import CommandHandler, RpcFailed, RpcTimeout
from motorvarmare.core.config_store import ConfigStore
from motorvarmare.core.discovery import Discovery
from motorvarmare.core.plug_setup import desired_calls, needs_reboot
from motorvarmare.core.plugs import Contact, Plug
from motorvarmare.core.registry import Registry
from motorvarmare.core.rpc import RpcClient
from motorvarmare.core.shelly import (
    RpcCorrelator, ShellyError, is_switch_config_changed, parse_device_info, parse_get_status,
    parse_online, parse_switch_config, parse_switch_status, split_plug_topic)
from motorvarmare.mqtt import Message, MqttClient, MqttFactory
from motorvarmare.settings import CoreSettings

log = logging.getLogger(__name__)

TICK_SECONDS = 1.0
# Periodic `Shelly.GetStatus`, mainly for `wifi.rssi`; the plugs do not notify it.
STATUS_CHECK_SECONDS = 3600.0
# How often an adopt or rename configuration check is retried until it has completed.
CONFIG_RETRY_SECONDS = 30.0
# How long until a failed schedule sync is tried again.
SYNC_RETRY_SECONDS = 30.0
_REPLY_ID_MAX = 64


def _command_id(payload: bytes) -> str | None:
    """The id from an invalid command, so that `web` still gets a reply."""
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    cid = data.get("id") if isinstance(data, dict) else None
    return cid if isinstance(cid, str) else None


def _label(plug: Plug) -> str:
    return f"{plug.config.id} ({plug.config.name})"


class CoreService:
    def __init__(self, settings: CoreSettings, clock: Clock, mqtt_factory: MqttFactory,
                 rng: random.Random):
        self._settings = settings
        self._clock = clock
        self._factory = mqtt_factory

        def contact() -> Contact:
            return Contact(clock, settings.plug_silence_seconds, settings.plug_reply_seconds)

        self.discovery = Discovery(clock, contact)
        # Reads config.json; a broken file raises ConfigError before anything connects.
        self.registry = Registry(ConfigStore(settings.config_path), clock, contact,
                                 self.discovery)
        self._rpc = RpcClient(RpcCorrelator(CORE_CLIENT_ID, rng), self._publish_rpc)
        self._commands = CommandHandler(
            self.registry, self._rpc, clock, self._after_command,
            auto_off_seconds=settings.plug_auto_off_seconds, booked=self._request_sync,
            bookings_known=self._on_bookings_known)
        self._mqtt: MqttClient | None = None
        self._stopping = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()
        self._busy: set[tuple[str, str]] = set()
        self._guard_failed: dict[str, tuple] = {}  # plug id -> departures already warned about
        self._reboot_pending: set[str] = set()
        # Plugs whose adopt or rename configuration check has not completed yet, mapped to
        # the monotonic time of the next retry. This is the only place `auto_off` is installed.
        self._config_pending: dict[str, float] = {}
        # Plugs whose schedule needs a sync, mapped to the monotonic time it is due.
        self._sync_due: dict[str, float] = {}
        # The `_attempt_key` of each plug's last sync attempt. A missing entry means the
        # installed set is unknown, which forces a sync.
        self._attempted: dict[str, tuple] = {}
        self._state_scheduled = False
        self._last_state_at: float | None = None
        self._next_status_check = clock.monotonic() + STATUS_CHECK_SECONDS

    # --- lifecycle ---------------------------------------------------------------

    async def run(self) -> None:
        mqtt = self._factory(CORE_CLIENT_ID, (TOPIC_CORE_ONLINE, b"false", True),
                             self._on_connect)
        self._mqtt = mqtt
        mqtt.subscribe(TOPIC_COMMAND, self._on_command)
        mqtt.subscribe("+/online", self._on_plug_message)
        mqtt.subscribe("+/status/switch:0", self._on_plug_message)
        mqtt.subscribe("+/events/rpc", self._on_plug_message)
        mqtt.subscribe(CORE_RPC_TOPIC, lambda m: self._rpc.on_message(m.payload))
        mqtt.subscribe(TOPIC_MYWEBLOG_DATA, self._on_myweblog)
        mqtt.start()
        try:
            while not self._stopping.is_set():
                try:
                    self._tick()
                except Exception:
                    log.exception("Error in core's timing")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), TICK_SECONDS)
        finally:
            await self._shutdown()

    async def stop(self) -> None:
        self.request_stop()

    def request_stop(self) -> None:
        """Synchronous variant of `stop`, e.g. for signal handlers."""
        self._stopping.set()

    def _online(self) -> bool:
        return self._mqtt is not None and self._mqtt.connected

    async def _shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._mqtt is None:
            return
        # A clean disconnect gives no LWT, so `web` is told here. paho sends the
        # message before DISCONNECT, because the packets are written in order.
        self._mqtt.publish(TOPIC_CORE_ONLINE, b"false", retain=True)
        self._mqtt.stop()

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("Unexpected error in core", exc_info=task.exception())

    def _once(self, key: tuple[str, str], job: Callable[[], Awaitable[None]]) -> None:
        """Starts `job` unless a job with the same key is already running."""
        if key in self._busy:
            return
        self._busy.add(key)

        async def run() -> None:
            try:
                await job()
            finally:
                self._busy.discard(key)

        self._spawn(run())

    # --- publishing ---------------------------------------------------------------

    def _on_connect(self) -> None:
        assert self._mqtt is not None
        self._mqtt.publish(TOPIC_CORE_ONLINE, b"true", retain=True)
        self._publish_config()
        self._publish_state()
        self._attempted.clear()  # what the plugs hold is not known after an outage
        # The plugs' `online` may be missing after a broker restart; query them all. Nothing
        # is decided on pre-outage state: the guard waits for the status read here.
        for plug in list(self.registry.plugs.values()):
            plug.forget_output()
            self._refresh(plug, info=True)

    def _publish_rpc(self, topic: str, payload: bytes) -> bool:
        return self._online() and self._mqtt.publish(topic, payload)

    def _publish_config(self) -> None:
        if self._online():
            self._mqtt.publish(TOPIC_CONFIG, encode(self.registry.config), retain=True)

    def _publish_state(self) -> None:
        self._state_scheduled = False
        if not self._online():
            return
        self._mqtt.publish(TOPIC_STATE, encode(self.registry.state()), retain=True)
        self._last_state_at = self._clock.monotonic()

    def _changed(self) -> None:
        """Publishes `state` once when the loop has handled the current messages."""
        if not self._state_scheduled:
            self._state_scheduled = True
            asyncio.get_running_loop().call_soon(self._flush_state)

    def _flush_state(self) -> None:
        if self._state_scheduled:
            self._publish_state()

    async def _after_command(self, config_changed: bool) -> None:
        if config_changed:
            self._publish_config()
        self._publish_state()

    # --- commands -----------------------------------------------------------------

    def _reply(self, command_id: str, reply: Reply) -> None:
        if (not command_id or len(command_id) > _REPLY_ID_MAX
                or any(c in command_id for c in "/+#")):
            log.warning("Command id cannot be used in a topic; reply not sent")
            return
        if self._online():
            self._mqtt.publish(reply_topic(command_id), encode(reply))

    def _on_command(self, msg: Message) -> None:
        try:
            cmd = decode_command(msg.payload)
        except (ContractError, RecursionError) as e:
            log.warning("Invalid command: %s", e)
            command_id = _command_id(msg.payload)
            if command_id is not None:
                self._reply(command_id, Reply.error_of("invalid"))
            return
        self._spawn(self._run_command(cmd))

    async def _run_command(self, cmd: Command) -> None:
        reply = await self._commands.handle(cmd)
        self._reply(cmd.id, reply)
        if not reply.ok:
            return
        if cmd.action == "adopt":
            plug = self.registry.by_prefix(cmd.prefix or "")
            if plug is not None:
                self._refresh(plug, info=False, configure=True)
        elif cmd.action == "rename":
            plug = self.registry.plugs.get(cmd.plug or "")
            if plug is not None:
                self._require_config_check(plug)

    # --- MyWeblog bookings ---------------------------------------------------------------

    def _on_myweblog(self, msg: Message) -> None:
        try:
            data = decode_myweblog_data(msg.payload)
        except (ContractError, RecursionError) as e:
            log.warning("Invalid MyWeblog data: %s", e)
            return
        if data.bookings is not None:  # a failed fetch carries none: the last ones stay
            self._spawn(self._commands.apply_bookings(data.bookings))

    def _on_bookings_known(self) -> None:
        """The first known bookings: every plug gets a full sync, not a create-only one."""
        self._attempted.clear()
        for plug in list(self.registry.plugs.values()):
            self._request_sync(plug)

    # --- messages from plugs ----------------------------------------------------

    def _on_plug_message(self, msg: Message) -> None:
        parts = split_plug_topic(msg.topic)
        if parts is None:
            return
        prefix, kind = parts
        plug = self.registry.by_prefix(prefix)
        if kind == "online":
            value = parse_online(msg.payload)
            if value is None:
                return
            if plug is not None:
                self._update(plug, lambda: plug.on_online(value))
            elif value:
                self._observe(prefix)
            elif self.discovery.get(prefix) is not None:
                self.discovery.offline(prefix)
                log.info("Discovered plug %s has no contact any more", prefix)
                self._changed()
            return
        if kind == "events/rpc":
            self._on_event(plug, msg.payload)
            return
        if plug is None:
            self._observe(prefix)
            return
        try:
            status = parse_switch_status(json.loads(msg.payload))
        except (ValueError, RecursionError) as e:
            log.warning("Invalid status from %s: %s", _label(plug), e)
            return
        self._update(plug, lambda: plug.on_switch_status(status))

    def _on_event(self, plug: Plug | None, payload: bytes) -> None:
        """Rereads the configuration when an adopted plug reports it changed."""
        if plug is None:
            return
        try:
            frame = json.loads(payload)
        except (ValueError, RecursionError):
            return
        if is_switch_config_changed(frame):
            self._once((plug.config.id, "config"), lambda: self._read_config(plug))

    def _update(self, plug: Plug, event: Callable[[], bool]) -> None:
        """Applies an event to an adopted plug and reacts to changed contact."""
        was = plug.reachable
        changed = event()
        now = plug.reachable
        if was != now:
            log.info("Plug %s %s", _label(plug),
                     "has contact" if now else "has lost contact")
            if now:
                self._attempted.pop(plug.config.id, None)
                self._refresh(plug, info=True)
        if plug.output is True:
            t = self._clock.now()
            plug.confirmed.update(
                w.start for d in self.registry.departures(plug.config, t)
                if running(w := window(d.at), t))
        if changed or was != now:
            self._changed()
        self._maybe_reboot(plug)

    def _adopted(self, plug: Plug) -> bool:
        return self.registry.plugs.get(plug.config.id) is plug

    # --- RPC to adopted plugs ----------------------------------------------------

    async def _call(self, plug: Plug, method: str, params: dict | None = None,
                    warn: bool = True) -> dict | None:
        try:
            return await self._rpc.call(plug.config.prefix, method, params,
                                        plug.config.device_id)
        except RpcTimeout:
            log.debug("Plug %s did not respond to %s", _label(plug), method)
        except RpcFailed as e:
            log.log(logging.WARNING if warn else logging.DEBUG,
                    "Plug %s: %s failed: %s", _label(plug), method, e.message)
        return None

    def _refresh(self, plug: Plug, info: bool, configure: bool = False) -> None:
        """Status and configuration read, and device info if `info`.

        Called on start, on regained contact and on adopt. The plug is configured
        only if `configure` (on adopt); otherwise the configuration is only read.
        Later changes arrive as `config_changed` events.
        """
        if not self._adopted(plug):
            return
        self._request_sync(plug)

        async def job() -> None:
            jobs = [self._query_status(plug)]
            if info:
                jobs.append(self._query_info(plug))
            await asyncio.gather(*jobs)

        self._once((plug.config.id, "refresh"), job)
        if configure:
            self._require_config_check(plug)
        else:
            self._once((plug.config.id, "config"), lambda: self._read_config(plug))

    def _require_config_check(self, plug: Plug) -> None:
        """Checks now and keeps retrying from the tick until a check has completed."""
        self._config_pending[plug.config.id] = self._clock.monotonic() + CONFIG_RETRY_SECONDS
        self._config_check(plug)

    def _config_check(self, plug: Plug) -> None:
        """Configuration check; at most one at a time per plug."""
        self._once((plug.config.id, "config"), lambda: self._check_config(plug))

    async def _query_info(self, plug: Plug) -> None:
        result = await self._call(plug, "Shelly.GetDeviceInfo")
        if result is None:
            return
        try:
            info = parse_device_info(result)
        except ShellyError as e:
            log.warning("Plug %s: %s", _label(plug), e)
            return
        self._update(plug, lambda: plug.on_device_info(info))

    async def _query_status(self, plug: Plug) -> None:
        result = await self._call(plug, "Shelly.GetStatus")
        if result is None:
            return
        try:
            status = parse_get_status(result)
        except ShellyError as e:
            log.warning("Plug %s: %s", _label(plug), e)
            return
        self._update(plug, lambda: plug.on_get_status(status))

    async def _read_config(self, plug: Plug) -> dict | None:
        result = await self._call(plug, "Shelly.GetConfig")
        if result is None:
            return None
        try:
            switch = parse_switch_config(result.get("switch:0"))
        except ShellyError as e:
            log.warning("Plug %s: %s", _label(plug), e)
        else:
            self._update(plug, lambda: plug.on_config(switch))
        return result

    async def _check_config(self, plug: Plug) -> None:
        """Corrects deviating plug configuration against a fresh `Shelly.GetConfig`."""
        result = await self._read_config(plug)
        if not self._adopted(plug):
            return  # removed plugs are not configured
        if result is None:
            if plug.config.id in self._config_pending:
                log.warning("Plug %s: no reply to Shelly.GetConfig, configuration check "
                            "will be retried", _label(plug))
            return
        try:
            calls = desired_calls(result, plug.config.name, self._settings.plug_auto_off_seconds)
        except ShellyError as e:
            # A malformed reply will not improve by asking again.
            self._config_pending.pop(plug.config.id, None)
            log.warning("Plug %s: %s", _label(plug), e)
            return
        if not calls:
            self._config_pending.pop(plug.config.id, None)
            return
        done, failed, reboot = [], [], False
        for call in calls:
            if not self._adopted(plug):
                break  # removed in the middle of the check
            try:
                answer = await self._rpc.call(plug.config.prefix, call.method, call.params,
                                              plug.config.device_id)
            except (RpcTimeout, RpcFailed) as e:
                failed.append(f"{call.method} ({e})")
                continue
            done.append(call.method)
            reboot = reboot or needs_reboot(answer)
        log.log(logging.WARNING if failed else logging.INFO,
                "Plug %s: configuration changed: %s%s", _label(plug),
                ", ".join(done) or "nothing",
                f"; failed: {', '.join(failed)}" if failed else "")
        if not failed and self._adopted(plug):
            self._config_pending.pop(plug.config.id, None)
        # Read again, so that `auto_off_ok` shows what actually applies in the plug.
        await self._read_config(plug)
        if reboot:
            self._reboot_pending.add(plug.config.id)
            self._maybe_reboot(plug)

    # --- schedule sync ------------------------------------------------------------------

    def _request_sync(self, plug: Plug) -> None:
        """Marks the plug's schedule as due now; a pass already running is followed by another."""
        self._sync_due[plug.config.id] = 0.0
        self._start_sync_if_due(plug)

    def _start_sync_if_due(self, plug: Plug) -> None:
        plug_id = plug.config.id
        if (plug.reachable and self._online() and self._adopted(plug)
                and self._clock.monotonic() >= self._sync_due.get(plug_id, float("inf"))
                and (plug_id, "sync") not in self._busy):
            del self._sync_due[plug_id]
            self._once((plug_id, "sync"), lambda: self._sync(plug))

    def _attempt_key(self, plug: Plug) -> tuple[tuple[Job, ...], bool]:
        """What a sync would install, and whether it may only create jobs.

        The bookings are unknown for a linked, following plug until the first `data` message:
        then deleting would wipe the jobs of bookings the plug still has to heat.
        """
        pc = plug.config
        now = self._clock.now()
        create_only = (pc.object_id is not None and pc.follow_myweblog
                       and self.registry.bookings is None)
        return desired_jobs(self.registry.departures(pc, now), now), create_only

    async def _sync(self, plug: Plug) -> None:
        """Puts the plug's desired jobs into its schedule: `Schedule.List`, then the diff."""
        plug_id = plug.config.id
        key = self._attempt_key(plug)
        self._attempted[plug_id] = key
        desired, create_only = key
        now = self._clock.now()

        def current() -> bool:
            return self._adopted(plug) and self._attempt_key(plug) == key

        # A refusal is warned once when the sync first fails; the 30 s retries log at debug.
        warn = plug.schedule_synced is not False
        listed = await self._call(plug, "Schedule.List", warn=warn)
        ok = listed is not None
        if ok and current():
            for call in sync_calls(desired, listed, now, create_only=create_only):
                if not current():
                    break  # the pending re-run works from the current set
                ok = await self._call(plug, call.method, call.params, warn=warn) is not None
                if not ok:
                    break
        if not self._adopted(plug):
            return
        if not current():
            # The set changed during the pass; the re-run decides the state.
            self._sync_due.setdefault(plug_id, 0.0)
        elif ok:
            plug.schedule_synced = True
            plug.next_on_at = next((j.start for j in desired if j.start > now), None)
        else:
            plug.schedule_synced = False
            plug.next_on_at = None
            self._sync_due.setdefault(plug_id, self._clock.monotonic() + SYNC_RETRY_SECONDS)
        self._changed()

    # --- start guard -----------------------------------------------------------------------

    def _guard(self, plug: Plug) -> None:
        """Confirms that each running window started and switches the plug on if one did not."""
        now = self._clock.now()
        windows = [window(d.at) for d in self.registry.departures(plug.config, now)]
        starts = {w.start for w in windows}
        running_starts = {w.start for w in windows if running(w, now)}
        if plug.reachable and plug.output is True:
            plug.confirmed |= running_starts  # on already, or its job fired just before the window
        plug.confirmed &= starts  # ended, cancelled and moved windows are forgotten
        if not running_starts:
            if plug.guard_at is not None:
                plug.guard_at = None
                self._changed()
            return
        unconfirmed = running_starts - plug.confirmed
        if (not unconfirmed or not plug.reachable or plug.output is not False
                or now < min(unconfirmed) + GUARD_DELAY
                or self._commands.booking_in_progress(plug.config.id)):
            return
        deps = tuple(self.registry.departures(plug.config, now))
        self._once((plug.config.id, "guard"), lambda: self._run_guard(plug, deps))

    async def _run_guard(self, plug: Plug, deps: tuple) -> None:
        def unchanged() -> bool:
            return (self._adopted(plug)
                    and tuple(self.registry.departures(plug.config, self._clock.now())) == deps)

        now = self._clock.now()
        block = running_block(deps, now)
        starts = {w.start for d in deps if running(w := window(d.at), now)}
        if (not unchanged() or self._commands.booking_in_progress(plug.config.id)
                or block is None or starts <= plug.confirmed):
            return
        toggle_after = remaining_seconds(block, now, self._settings.plug_auto_off_seconds)
        # The tick retries every second: warn on the first failure per set of departures only.
        first_failure = self._guard_failed.get(plug.config.id, ...) != deps
        if await self._call(plug, "Switch.Set", {"id": 0, "on": True, "toggle_after": toggle_after},
                            warn=first_failure) is None:
            self._guard_failed[plug.config.id] = deps
            return  # the next tick tries again
        if not unchanged():
            return  # a book changed the departures meanwhile; it owns the state now
        plug.apply_output(True)
        plug.confirmed |= starts
        plug.guard_at = self._clock.now()
        self._request_sync(plug)  # deletes a job that did not fire, so it cannot extend later
        log.warning("Plug %s: core switched it on – it was off inside the heating window",
                    _label(plug))
        self._publish_state()

    def _maybe_reboot(self, plug: Plug) -> None:
        """`Shelly.Reboot` for a change that requires a restart, but only when the plug is off."""
        plug_id = plug.config.id
        if plug_id in self._reboot_pending and plug.output is False and self._adopted(plug):
            self._reboot_pending.discard(plug_id)
            log.info("Plug %s is being rebooted for the configuration to take effect", _label(plug))
            self._rpc.send(plug.config.prefix, "Shelly.Reboot")

    # --- discovery ------------------------------------------------------------------------

    def _observe(self, prefix: str) -> None:
        if self.discovery.observe(prefix):
            self._spawn(self._probe(prefix))

    async def _probe(self, prefix: str) -> None:
        info = status = None
        try:
            # The first reply is accepted without checking `src` (trust on first use).
            info = parse_device_info(
                await self._rpc.call(prefix, "Shelly.GetDeviceInfo", None, None))
            status = parse_get_status(
                await self._rpc.call(prefix, "Shelly.GetStatus", None, info.id))
        except (RpcTimeout, RpcFailed, ShellyError) as e:
            log.debug("Probe of %s gave nothing: %s", prefix, e)
        finally:
            # Must always be called, otherwise the prefix gets stuck as "being probed".
            if self.discovery.probe_result(prefix, info, status):
                self._changed()

    async def _poll_discovered(self, prefix: str) -> None:
        found = self.discovery.get(prefix)
        if found is None:
            return
        try:
            await self._rpc.call(prefix, "Shelly.GetStatus", None, found[0].id)
        except (RpcTimeout, RpcFailed):
            return
        if self.discovery.get(prefix) is not None:
            self.discovery.observe(prefix)  # marks contact for an existing entry

    # --- tick --------------------------------------------------------------------------

    def _tick(self) -> None:
        now = self._clock.monotonic()
        if not self._online():
            # No queries or publishes that would not get through anyway; `on_connect`
            # publishes everything and queries all plugs again. Plug contact state is not
            # aged during the outage; the full refresh in `_on_connect` re-establishes it
            # (a vanished plug shows as reachable for up to the poll timeout after reconnect).
            return
        plugs = list(self.registry.plugs.values())

        # Timeouts before new queries, otherwise a new query can postpone a timeout forever.
        lost = False
        for plug in plugs:
            was = plug.reachable
            if plug.contact.timed_out() and was and not plug.reachable:
                log.info("Plug %s has lost contact", _label(plug))
                lost = True
        gone = self.discovery.expire()
        for prefix in gone:
            log.info("Discovered plug %s has no contact any more", prefix)
        if lost or gone:
            self._publish_state()  # the snapshot resets the state on loss of contact

        for plug in plugs:
            key = (plug.config.id, "status")
            if plug.contact.needs_poll():
                plug.contact.polled()
                self._once(key, lambda p=plug: self._query_status(p))
            elif plug.reachable and plug.wants_status_refresh():
                self._once(key, lambda p=plug: self._query_status(p))
        for prefix in self.discovery.polls_due():
            self._spawn(self._poll_discovered(prefix))

        if now >= self._next_status_check:
            self._next_status_check = now + STATUS_CHECK_SECONDS
            for plug in plugs:
                self._once((plug.config.id, "status"), lambda p=plug: self._query_status(p))

        self._reboot_pending &= set(self.registry.plugs)
        for plug_id in list(self._config_pending):
            plug = self.registry.plugs.get(plug_id)
            if plug is None:
                del self._config_pending[plug_id]
            elif plug.reachable and now >= self._config_pending[plug_id]:
                self._config_pending[plug_id] = now + CONFIG_RETRY_SECONDS
                self._config_check(plug)
        for plug in plugs:
            self._maybe_reboot(plug)
        for plug in plugs:
            if self._attempted.get(plug.config.id) != self._attempt_key(plug):
                self._request_sync(plug)
        for plug_id in list(self._attempted):
            if plug_id not in self.registry.plugs:
                del self._attempted[plug_id]
        for plug_id in list(self._sync_due):
            plug = self.registry.plugs.get(plug_id)
            if plug is None:
                del self._sync_due[plug_id]
            else:
                self._start_sync_if_due(plug)
        for plug in plugs:
            self._guard(plug)

        if (self._last_state_at is None
                or now - self._last_state_at >= self._settings.state_publish_seconds):
            self._publish_state()
