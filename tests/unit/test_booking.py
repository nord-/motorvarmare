from datetime import datetime, timedelta, timezone

from motorvarmare.booking import (
    Job, Window, active, desired_job, is_core_job, remaining_seconds, running,
    sync_calls, timespec, validate_departure, window,
)
from motorvarmare.core.plug_setup import RpcCall

UTC = timezone.utc
PLUS1 = timezone(timedelta(hours=1))


def _core(job_id: int, spec: str, n: int = 21600) -> dict:
    return {"id": job_id, "enable": True, "timespec": spec, "calls": [
        {"method": "Switch.Set", "params": {"id": 0, "on": True, "toggle_after": n}}]}


FACTORY = {"id": 1, "timespec": "0 0 0 * * 0,1,2,3,4,5,6",
           "calls": [{"method": "Shelly.Update", "params": {}}]}


def test_window_is_minus_5_plus_1():
    dep = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    assert window(dep) == Window(dep - timedelta(hours=5), dep + timedelta(hours=1))


def test_active_until_departure_plus_one_hour():
    dep = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    assert active(dep, datetime(2026, 12, 2, 9, 59, 59, tzinfo=UTC)) == dep
    assert active(dep, datetime(2026, 12, 2, 10, 0, tzinfo=UTC)) is None
    assert active(None, dep) is None


def test_running():
    w = window(datetime(2026, 12, 2, 9, 0, tzinfo=UTC))
    assert running(w, w.start)
    assert not running(w, w.end)
    assert not running(w, w.start - timedelta(seconds=1))


def test_validate_passed_and_horizon():
    now = datetime(2026, 12, 1, 10, 41, tzinfo=PLUS1)
    ok = datetime(2026, 12, 8, 23, 0, tzinfo=PLUS1)
    far = datetime(2026, 12, 9, 0, 30, tzinfo=PLUS1)
    assert validate_departure(ok, now) is None
    assert validate_departure(far, now) == "Pick a departure within 7 days"
    assert validate_departure(now - timedelta(seconds=1), now) == "The departure has passed"
    assert validate_departure(now, now) == "The departure has passed"


def test_remaining_seconds_capped():
    now = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    w = Window(now - timedelta(minutes=10), now + timedelta(hours=6, minutes=1))
    assert remaining_seconds(w, now, 21600) == 21600
    assert remaining_seconds(w, now, 30000) == 21660
    w2 = Window(now - timedelta(hours=1), now + timedelta(seconds=0.2))
    assert remaining_seconds(w2, now, 21600) == 1


def test_timespec_winter_and_summer():
    assert timespec(datetime(2026, 12, 2, 3, 0, tzinfo=UTC)) == "0 0 4 2 12 * 2026"
    assert timespec(datetime(2027, 6, 15, 2, 30, tzinfo=UTC)) == "0 30 4 15 6 * 2027"


def test_desired_job_only_before_window():
    now = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    dep = now + timedelta(hours=6)
    assert desired_job(dep, now) == Job(timespec(dep - timedelta(hours=5)), 21600)
    assert desired_job(dep - timedelta(hours=1), now) is None  # start == now
    assert desired_job(now - timedelta(hours=2), now) is None
    assert desired_job(None, now) is None


def test_is_core_job():
    assert not is_core_job(FACTORY)
    assert is_core_job(_core(2, "0 0 4 2 12 * 2026"))
    two = _core(3, "0 0 4 2 12 * 2026")
    two["calls"].append(two["calls"][0])
    assert not is_core_job(two)


def test_sync_calls_creates_missing():
    job = Job("0 0 4 2 12 * 2026", 21600)
    assert sync_calls(job, {"jobs": [FACTORY]}) == [RpcCall("Schedule.Create", {
        "enable": True, "timespec": job.timespec, "calls": [
            {"method": "Switch.Set", "params": {"id": 0, "on": True, "toggle_after": 21600}}]})]


def test_sync_calls_keeps_equal_job():
    job = Job("0 0 4 2 12 * 2026", 21600)
    assert sync_calls(job, {"jobs": [_core(3, job.timespec)]}) == []


def test_sync_calls_replaces_a_job_that_would_not_heat():
    job = Job("0 0 4 2 12 * 2026", 21600)
    disabled = {**_core(3, job.timespec), "enable": False}
    off = _core(3, job.timespec)
    off["calls"][0]["params"]["on"] = False
    other_switch = _core(3, job.timespec)
    other_switch["calls"][0]["params"]["id"] = 1
    for broken in (disabled, off, other_switch):
        calls = sync_calls(job, {"jobs": [broken]})
        assert [c.method for c in calls] == ["Schedule.Delete", "Schedule.Create"]


def test_sync_calls_deletes_fired_and_stale_core_jobs_never_factory():
    job = Job("0 0 4 2 12 * 2026", 21600)
    listed = {"jobs": [FACTORY, _core(2, "0 0 4 1 12 * 2026"), _core(3, job.timespec)]}
    assert sync_calls(job, listed) == [RpcCall("Schedule.Delete", {"id": 2})]


def test_sync_calls_replaces_changed_job_delete_before_create():
    job = Job("0 0 5 2 12 * 2026", 21600)
    calls = sync_calls(job, {"jobs": [_core(2, "0 0 4 2 12 * 2026")]})
    assert [c.method for c in calls] == ["Schedule.Delete", "Schedule.Create"]


def test_sync_calls_none_deletes_all_core_jobs():
    listed = {"jobs": [FACTORY, _core(2, "0 0 4 1 12 * 2026"), _core(3, "0 0 4 2 12 * 2026")]}
    assert sync_calls(None, listed) == [
        RpcCall("Schedule.Delete", {"id": 2}), RpcCall("Schedule.Delete", {"id": 3})]
