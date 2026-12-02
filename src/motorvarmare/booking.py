"""Booking rules and schedule jobs.

Pure logic without I/O, shared by `core` and `web` (so it must not import
`motorvarmare.core`): the heating window around a departure, validation of an
entered departure, and the diff between the schedule job a plug should have
and the jobs it reports from `Schedule.List`.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
LEAD = timedelta(hours=5)
TAIL = timedelta(hours=1)
WINDOW_SECONDS = 21600
BOOK_MARGIN = timedelta(minutes=2)
GUARD_DELAY = timedelta(seconds=60)
HORIZON_DAYS = 7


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


def desired_job(departure: datetime | None, now: datetime) -> Job | None:
    """The job that must exist on the plug: only while the window is still ahead."""
    booked = active(departure, now)
    if booked is None:
        return None
    start = window(booked).start
    return Job(timespec(start), WINDOW_SECONDS) if start > now else None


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


def sync_calls(desired: Job | None, listed: dict) -> list[RpcCall]:
    """Calls that turn the core jobs in a `Schedule.List` result into `desired`."""
    calls: list[RpcCall] = []
    present = False
    for job in listed.get("jobs", []):
        if not is_core_job(job):
            continue
        if desired is not None and not present and _is_desired(job, desired):
            present = True
        else:
            calls.append(RpcCall("Schedule.Delete", {"id": job["id"]}))
    if desired is not None and not present:
        calls.append(RpcCall("Schedule.Create", {
            "enable": True, "timespec": desired.timespec, "calls": [
                {"method": "Switch.Set",
                 "params": {"id": 0, "on": True, "toggle_after": desired.toggle_after}}]}))
    return calls
