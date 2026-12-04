"""State per Shelly plug: contact, status, `auto_off_at` and `low_power`.

Pure logic with an injected clock. All time arithmetic uses the monotonic clock
and is converted to wall time only in `snapshot`, so that jumps in the wall
clock do not move calculated times.
"""

from collections import deque
from datetime import datetime, timedelta

from motorvarmare.booking import Departure
from motorvarmare.clock import Clock
from motorvarmare.contracts import LowPower, PlugConfig, PlugStatus
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus, SwitchConfig, SwitchStatus

_HISTORY_SECONDS = 3600.0
_HISTORY_MAX = 2000


class Contact:
    """Tracks whether a plug is heard: silence, outstanding query and reply time."""

    def __init__(self, clock: Clock, silence: float, reply: float):
        self._clock = clock
        self._silence = silence
        self._reply = reply
        self._last = clock.monotonic()
        self._polled_at: float | None = None
        self._reachable = False

    @property
    def reachable(self) -> bool:
        return self._reachable

    def heard(self) -> None:
        self._last = self._clock.monotonic()
        self._polled_at = None
        self._reachable = True

    def needs_poll(self) -> bool:
        now = self._clock.monotonic()
        if self._polled_at is None:
            return now - self._last >= self._silence
        # An unanswered query is repeated, so that a silent plug is queried again and again.
        return now - self._polled_at >= max(self._silence, self._reply)

    def polled(self) -> None:
        self._polled_at = self._clock.monotonic()

    def timed_out(self) -> bool:
        if self._polled_at is None:
            return False
        if self._clock.monotonic() - self._polled_at >= self._reply:
            self._reachable = False
            return True
        return False

    def offline(self) -> None:
        self._reachable = False


class Plug:
    def __init__(self, config: PlugConfig, clock: Clock, contact: Contact):
        self.config = config
        self._clock = clock
        self._contact = contact
        self.info: DeviceInfo | None = None  # last known device info (for remove)
        self._last_seen: datetime | None = None
        self._output: bool | None = None
        self._apower: float | None = None
        self._timer_started_at: float | None = None
        self._timer_duration: float | None = None
        self._rssi: int | None = None
        self._fw: str | None = None
        self._auto_off_ok: bool | None = None
        self._auto_off_delay: float | None = None
        self._refresh = False
        self._said_offline = False  # the latest online was false
        # (monotonic time, power) while the plug is on; the threshold is applied only in snapshot.
        self._power: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAX)
        # Monotonic times (clock.monotonic()):
        self._synced_deadline: float | None = None  # from the plug's own clock
        self._on_observed: float | None = None  # when the turn-on was observed
        # Schedule state, owned by the scheduler and only published here.
        self.schedule_synced: bool | None = None
        self.guard_at: datetime | None = None
        self.next_on_at: datetime | None = None
        self.confirmed: set[datetime] = set()  # window starts; survives loss of contact

    @property
    def contact(self) -> Contact:
        return self._contact

    @property
    def reachable(self) -> bool:
        """Has contact and has not last reported `online: false`."""
        return self._reachable()

    @property
    def output(self) -> bool | None:
        """Last known state, or None when it is unknown or the plug has no contact."""
        return self._output if self._reachable() else None

    # --- helpers ------------------------------------------------------------

    def _key(self) -> tuple:
        return (self._reachable(), self._output, self._apower, self._timer_started_at,
                self._timer_duration, self._rssi, self._fw, self._auto_off_ok,
                self._auto_off_delay, self._synced_deadline, self._on_observed)

    def _reachable(self) -> bool:
        return self._contact.reachable and not self._said_offline

    def forget_output(self) -> None:
        """The known output becomes unknown until the next status; contact is untouched."""
        self._output = None
        self._on_observed = None
        self._synced_deadline = None
        self._power.clear()

    def _lost_contact(self) -> None:
        # A turn-on during the outage must not be taken as observed on return.
        self.forget_output()

    def _heard(self) -> None:
        self._contact.heard()
        self._last_seen = self._clock.now()

    def _record_power(self, watts: float | None, output: bool | None) -> None:
        if not output or watts is None:
            self._power.clear()
            return
        mono = self._clock.monotonic()
        self._power.append((mono, watts))
        while self._power and mono - self._power[0][0] > _HISTORY_SECONDS:
            self._power.popleft()

    def _apply_switch(self, s: SwitchStatus) -> None:
        was_on = self._output
        timer_changed = (s.timer_started_at, s.timer_duration) != (
            self._timer_started_at, self._timer_duration)
        if not s.output:
            self._on_observed = None
            self._synced_deadline = None
        elif was_on is False:
            self._on_observed = self._clock.monotonic()
            self._synced_deadline = None
        elif (was_on and timer_changed and self._timer_started_at is not None
                and s.timer_started_at is not None):
            # The timer was restarted without us seeing it; old calculations are wrong.
            self._on_observed = None
            self._synced_deadline = None
        if s.output and (was_on is not True or timer_changed):
            self._refresh = True
        self._output = s.output
        self._apower = s.apower
        self._timer_started_at = s.timer_started_at
        self._timer_duration = s.timer_duration
        self._record_power(s.apower, s.output)

    # --- events -----------------------------------------------------------

    def on_online(self, value: bool) -> bool:
        before = self._key()
        if value:
            self._said_offline = False
            self._heard()
        else:
            self._said_offline = True
            self._contact.offline()
            self._lost_contact()
        return self._key() != before

    def on_switch_status(self, s: SwitchStatus) -> bool:
        before = self._key()
        self._heard()
        self._apply_switch(s)
        return self._key() != before

    def on_get_status(self, ds: DeviceStatus) -> bool:
        before = self._key()
        self._heard()
        if ds.rssi is not None:
            self._rssi = ds.rssi
        s = ds.switch
        if s is not None:
            previous = self._synced_deadline
            self._apply_switch(s)
            self._synced_deadline = None
            if (s.output and ds.unixtime is not None
                    and s.timer_started_at is not None and s.timer_duration is not None):
                remaining = s.timer_started_at + s.timer_duration - ds.unixtime
                if remaining > 0:
                    deadline = self._clock.monotonic() + remaining
                    old = previous
                    # Whole seconds in the plug's clock give jitter; keep the old value.
                    keep = old is not None and abs(deadline - old) <= 2
                    self._synced_deadline = old if keep else deadline
        self._refresh = False
        return self._key() != before

    def on_config(self, c: SwitchConfig) -> bool:
        before = self._key()
        self._heard()
        self._auto_off_ok = c.auto_off
        self._auto_off_delay = c.auto_off_delay
        return self._key() != before

    def on_device_info(self, i: DeviceInfo) -> bool:
        before = self._key()
        self._heard()
        self._fw = i.ver
        self.info = i
        return self._key() != before

    def apply_output(self, on: bool) -> bool:
        """`Switch.Set` succeeded. An on command restarts the plug's `auto_off` timer."""
        before = self._key()
        self._output = on
        self._synced_deadline = None
        if on:
            self._on_observed = self._clock.monotonic()
            self._refresh = True
        else:
            self._on_observed = None
            self._apower = None
            self._timer_started_at = None
            self._timer_duration = None
            self._power.clear()
        return self._key() != before

    def wants_status_refresh(self) -> bool:
        return self._refresh

    # --- snapshot ------------------------------------------------------

    def _auto_off_deadline(self) -> float | None:
        if not self._output:
            return None
        if self._synced_deadline is not None:
            return self._synced_deadline
        if (self._on_observed is not None and self._auto_off_ok
                and self._auto_off_delay is not None):
            return self._on_observed + self._auto_off_delay
        return None

    def _is_low_power(self, low_power: LowPower) -> bool:
        if not self._output:
            return False
        since = None
        for t, watts in reversed(self._power):
            if watts >= low_power.watts:
                break
            since = t
        return since is not None and self._clock.monotonic() - since >= low_power.seconds

    def snapshot(self, low_power: LowPower, next_dep: Departure | None = None) -> PlugStatus:
        mono = self._clock.monotonic()
        cfg = self.config
        now = self._clock.now()
        next_on = self.next_on_at if self.next_on_at is not None and self.next_on_at > now else None
        schedule = dict(schedule_synced=self.schedule_synced, guard_at=self.guard_at,
                        next_on_at=next_on,
                        next_departure_at=None if next_dep is None else next_dep.at,
                        next_booking_id=None if next_dep is None else next_dep.booking_id)
        delay = None if self._auto_off_delay is None else int(self._auto_off_delay)
        if not self._reachable():
            self._lost_contact()
            return PlugStatus(
                id=cfg.id, name=cfg.name, reachable=False, output=None, apower=None,
                low_power=False, auto_off_ok=None, auto_off_delay=delay, auto_off_at=None,
                rssi=None, last_seen=self._last_seen, fw=self._fw, **schedule)
        deadline = self._auto_off_deadline()
        auto_off_at = None
        if deadline is not None and deadline > mono:
            auto_off_at = self._clock.now() + timedelta(seconds=deadline - mono)
        return PlugStatus(
            id=cfg.id, name=cfg.name, reachable=True, output=self._output,
            apower=self._apower, low_power=self._is_low_power(low_power),
            auto_off_ok=self._auto_off_ok, auto_off_delay=delay, auto_off_at=auto_off_at,
            rssi=self._rssi, last_seen=self._last_seen, fw=self._fw, **schedule)
