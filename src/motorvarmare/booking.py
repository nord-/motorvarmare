"""Booking rules and schedule jobs.

Pure logic without I/O, shared by `core` and `web` (so it must not import
`motorvarmare.core`): departures (entered or from MyWeblog), the heating blocks
they merge into, the desired set of one-off jobs per plug, the diff against the jobs a
plug reports from `Schedule.List`, and the rule for when a change is applied.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from motorvarmare.contracts import MwBooking, PlugConfig

TZ = ZoneInfo("Europe/Stockholm")
LEAD = timedelta(hours=5)
TAIL = timedelta(hours=1)
WINDOW_SECONDS = 21600
BOOK_MARGIN = timedelta(minutes=2)
GUARD_DELAY = timedelta(seconds=60)
HORIZON_DAYS = 7
MYWEBLOG_HORIZON = timedelta(hours=48)
MAX_JOBS = 10


@dataclass(frozen=True)
class RpcCall:
    method: str
    params: dict


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Job:
    start: datetime
    timespec: str
    toggle_after: int


def window(departure: datetime) -> Window:
    return Window(departure - LEAD, departure + TAIL)


def active(departure: datetime | None, now: datetime) -> datetime | None:
    """The departure while the booking still counts, else `None`."""
    if departure is not None and departure + TAIL > now:
        return departure
    return None


def running(w: Window, now: datetime) -> bool:
    return w.start <= now < w.end


def remaining_seconds(w: Window, now: datetime, cap: float) -> int:
    return min(math.ceil((w.end - now).total_seconds()), int(cap))


def validate_departure(departure: datetime, now: datetime) -> str | None:
    if departure <= now:
        return "The departure has passed"
    days = (departure.astimezone(TZ).date() - now.astimezone(TZ).date()).days
    if days > HORIZON_DAYS:
        return "Pick a departure within 7 days"
    return None


def timespec(at: datetime) -> str:
    t = at.astimezone(TZ)
    return f"{t.second} {t.minute} {t.hour} {t.day} {t.month} * {t.year}"


@dataclass(frozen=True)
class Departure:
    at: datetime
    booking_id: int | None  # `None` is the manual booking


def departures(pc: PlugConfig, bookings: Sequence[MwBooking] | None,
               now: datetime) -> list[Departure]:
    """The manual booking and the plug's MyWeblog bookings that still count, soonest first."""
    deps = []
    manual = active(pc.departure_at, now)
    if manual is not None:
        deps.append(Departure(manual, None))
    if pc.object_id is not None and pc.follow_myweblog and bookings is not None:
        deps.extend(Departure(b.start_at, b.id) for b in bookings
                    if b.object_id == pc.object_id and b.start_at + TAIL > now)
    return sorted(deps, key=lambda d: (d.at, d.booking_id is not None))


def next_departure(deps: Sequence[Departure]) -> Departure | None:
    return deps[0] if deps else None


def blocks(windows: Iterable[Window]) -> list[Window]:
    """Windows that overlap or touch merged into one, sorted."""
    merged: list[Window] = []
    for w in sorted(windows, key=lambda w: (w.start, w.end)):
        if merged and w.start <= merged[-1].end:
            if w.end > merged[-1].end:
                merged[-1] = Window(merged[-1].start, w.end)
        else:
            merged.append(w)
    return merged


def running_block(deps: Sequence[Departure], now: datetime) -> Window | None:
    return next((b for b in blocks(window(d.at) for d in deps) if running(b, now)), None)


def desired_jobs(deps: Sequence[Departure], now: datetime) -> tuple[Job, ...]:
    """The jobs the plug must hold: the manual start, then MyWeblog starts within the horizon."""
    floor = now - GUARD_DELAY
    starts = {s for d in deps if d.booking_id is None and (s := window(d.at).start) > floor}
    for d in deps:  # soonest first
        s = window(d.at).start
        if len(starts) >= MAX_JOBS:
            break
        if d.booking_id is not None and floor < s <= now + MYWEBLOG_HORIZON:
            starts.add(s)
    return tuple(Job(s, timespec(s), WINDOW_SECONDS) for s in sorted(starts))


def is_core_job(job: dict) -> bool:
    """Whether `core` owns the job: a 7-field timespec and a single `Switch.Set`."""
    calls = job.get("calls")
    return (len(str(job.get("timespec", "")).split(" ")) == 7
            and isinstance(calls, list) and len(calls) == 1
            and calls[0].get("method") == "Switch.Set")


def _is_desired(job: dict, desired: Job) -> bool:
    """Whether the job would heat as wanted: enabled, `Switch.Set` on switch 0 with `on: true`."""
    params = job["calls"][0].get("params", {})
    return (job["timespec"] == desired.timespec and job.get("enable") is True
            and params.get("id") == 0 and params.get("on") is True
            and params.get("toggle_after") == desired.toggle_after)


def _passed(job: dict, now: datetime) -> bool:
    """Whether a core job's start is behind the guard delay, so the job cannot fire again."""
    try:
        second, minute, hour, day, month, _, year = (
            int(f) if f != "*" else 0 for f in job["timespec"].split(" "))
        # `fold=1` reads an ambiguous autumn hour as its later occurrence: never passed too soon.
        start = datetime(year, month, day, hour, minute, second, tzinfo=TZ, fold=1)
    except ValueError:
        return False
    return start <= now - GUARD_DELAY


def sync_calls(desired: Sequence[Job], listed: dict, now: datetime,
               create_only: bool = False) -> list[RpcCall]:
    """Calls that turn the core jobs in a `Schedule.List` result into `desired`.

    With `create_only`, a job that is not desired is deleted only when its start has passed.
    """
    unmatched = list(desired)
    deletes: list[RpcCall] = []
    for job in listed.get("jobs", []):
        if not is_core_job(job):
            continue
        match = next((d for d in unmatched if _is_desired(job, d)), None)
        if match is not None:
            unmatched.remove(match)
        elif not create_only or _passed(job, now):
            deletes.append(RpcCall("Schedule.Delete", {"id": job["id"]}))
    creates = [RpcCall("Schedule.Create", {
        "enable": True, "timespec": d.timespec, "calls": [
            {"method": "Switch.Set",
             "params": {"id": 0, "on": True, "toggle_after": d.toggle_after}}]})
        for d in unmatched if d.start > now]
    return deletes + creates


@dataclass(frozen=True)
class Change:
    params: dict | None  # a `Switch.Set` to send, or `None`
    confirm: frozenset[datetime]  # window starts whose start the change confirms


NOTHING = Change(None, frozenset())


def change(old: Sequence[Departure], new: Sequence[Departure], now: datetime, cap: float,
           margin: timedelta = timedelta(0)) -> Change:
    """What a change of the departures means for the output right now."""
    new_windows = {window(d.at) for d in new}
    added = sorted(new_windows - {window(d.at) for d in old}, key=lambda w: w.start)
    started = [w for w in added if w.start <= now + margin and now < w.end]
    old_blk = running_block(old, now)
    if started:
        blk = next(b for b in blocks(new_windows) if b.start <= started[0].start < b.end)
        confirm = frozenset(w.start for w in new_windows
                            if w.start <= now + margin and now < w.end)
        if old_blk is None or blk.end > old_blk.end:
            return Change({"id": 0, "on": True,
                           "toggle_after": remaining_seconds(blk, now, cap)}, confirm)
        return NOTHING
    if old_blk is not None and running_block(new, now) is None:
        return Change({"id": 0, "on": False}, frozenset())
    return NOTHING
