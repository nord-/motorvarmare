from datetime import datetime, timedelta, timezone

from motorvarmare.booking import (
    Change, Departure, Job, Window, active, blocks, change, departures, desired_jobs,
    is_core_job, next_departure, remaining_seconds, running, sync_calls, timespec,
    validate_departure, window,
)
from motorvarmare.contracts import MwBooking, PlugConfig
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


def test_is_core_job():
    assert not is_core_job(FACTORY)
    assert is_core_job(_core(2, "0 0 4 2 12 * 2026"))
    two = _core(3, "0 0 4 2 12 * 2026")
    two["calls"].append(two["calls"][0])
    assert not is_core_job(two)


NOW = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)


def _job(start: datetime) -> Job:
    return Job(start, timespec(start), 21600)


def _dep(hours: float, booking_id: int | None = None) -> Departure:
    return Departure(NOW + timedelta(hours=hours), booking_id)


def _mw(booking_id: int, hours: float, object_id: int = 7) -> MwBooking:
    return MwBooking(booking_id, object_id, NOW + timedelta(hours=hours), "Test Pilot", None)


def _pc(departure_hours: float | None = None, object_id: int | None = None,
        follow: bool = True) -> PlugConfig:
    dep = None if departure_hours is None else NOW + timedelta(hours=departure_hours)
    return PlugConfig("a", "p", "d", "SE-XAA", dep, object_id, follow)


def _create(j: Job) -> RpcCall:
    return RpcCall("Schedule.Create", {"enable": True, "timespec": j.timespec, "calls": [
        {"method": "Switch.Set", "params": {"id": 0, "on": True, "toggle_after": 21600}}]})


def test_departures_manual_only_when_unlinked():
    assert departures(_pc(6), [_mw(1, 8)], NOW) == [_dep(6)]
    assert departures(_pc(-2), None, NOW) == []


def test_departures_linked_following():
    bookings = [_mw(1, 8), _mw(2, 10, object_id=8), _mw(3, -2), _mw(4, -0.5)]
    assert departures(_pc(6, 7), bookings, NOW) == [_dep(-0.5, 4), _dep(6), _dep(8, 1)]


def test_departures_linked_not_following():
    assert departures(_pc(6, 7, follow=False), [_mw(1, 8)], NOW) == [_dep(6)]


def test_departures_unknown_bookings_gives_manual_only():
    assert departures(_pc(6, 7), None, NOW) == [_dep(6)]


def test_next_departure_tie_goes_to_manual():
    deps = departures(_pc(6, 7), [_mw(1, 6)], NOW)
    assert next_departure(deps) == _dep(6)
    assert next_departure([]) is None


def test_blocks_overlap_touch_gap():
    a = Window(NOW, NOW + timedelta(hours=6))
    touching = Window(a.end, a.end + timedelta(hours=6))
    gap = Window(touching.end + timedelta(minutes=1), touching.end + timedelta(hours=6))
    assert blocks([touching, a]) == [Window(a.start, touching.end)]
    assert blocks([gap, touching, a]) == [Window(a.start, touching.end), gap]
    assert blocks([]) == []


def test_desired_jobs_48h_horizon_for_myweblog_only():
    deps = [_dep(6 * 24, None), _dep(49 + 5, 1), _dep(47 + 5, 2)]
    jobs = desired_jobs(sorted(deps, key=lambda d: d.at), NOW)
    assert [j.start for j in jobs] == [NOW + timedelta(hours=47), NOW + timedelta(hours=6 * 24 - 5)]
    assert all(j.toggle_after == 21600 for j in jobs)


def test_desired_jobs_cap_10_includes_manual():
    mw = [_dep(10 + i, i) for i in range(12)]
    manual = _dep(60, None)
    jobs = desired_jobs(sorted(mw + [manual], key=lambda d: d.at), NOW)
    assert len(jobs) == 10
    assert window(manual.at).start in {j.start for j in jobs}
    assert [j.start for j in jobs[:9]] == [window(d.at).start for d in mw[:9]]


def test_desired_jobs_passed_starts_take_no_cap_slot():
    future = [_dep(10 + i, i + 1) for i in range(10)]
    running_mw = _dep(3, 99)  # window started 2 h ago
    passed_manual = _dep(2, None)  # window started 3 h ago
    jobs = desired_jobs(sorted(future + [running_mw, passed_manual], key=lambda d: d.at), NOW)
    assert [j.start for j in jobs] == [window(d.at).start for d in future]


def test_desired_jobs_distinct_starts():
    jobs = desired_jobs([_dep(8, None), _dep(8, 1)], NOW)
    assert [j.start for j in jobs] == [NOW + timedelta(hours=3)]


def test_desired_jobs_kept_60s_after_start():
    dep = _dep(5)  # start == now
    assert len(desired_jobs([dep], NOW + timedelta(seconds=59))) == 1
    assert desired_jobs([dep], NOW + timedelta(seconds=60)) == ()


def test_desired_jobs_timespec_winter_and_summer():
    winter = Departure(datetime(2027, 1, 15, 10, 0, tzinfo=PLUS1), None)
    summer = Departure(datetime(2027, 7, 15, 10, 0, tzinfo=timezone(timedelta(hours=2))), None)
    assert desired_jobs([winter], datetime(2027, 1, 14, tzinfo=UTC))[0].timespec == "0 0 5 15 1 * 2027"
    assert desired_jobs([summer], datetime(2027, 7, 14, tzinfo=UTC))[0].timespec == "0 0 5 15 7 * 2027"


def test_sync_calls_keeps_equal_deletes_other_creates_missing():
    keep, new = _job(NOW + timedelta(hours=3)), _job(NOW + timedelta(hours=9))
    listed = {"jobs": [_core(2, keep.timespec), _core(3, "0 0 4 1 12 * 2026")]}
    assert sync_calls([keep, new], listed, NOW) == [
        RpcCall("Schedule.Delete", {"id": 3}), _create(new)]


def test_sync_calls_deletes_before_creates():
    new = _job(NOW + timedelta(hours=3))
    calls = sync_calls([new], {"jobs": [_core(2, "0 0 4 1 12 * 2026")]}, NOW)
    assert [c.method for c in calls] == ["Schedule.Delete", "Schedule.Create"]


def test_sync_calls_deletes_duplicate_core_job():
    job = _job(NOW + timedelta(hours=3))
    listed = {"jobs": [_core(2, job.timespec), _core(3, job.timespec)]}
    assert sync_calls([job], listed, NOW) == [RpcCall("Schedule.Delete", {"id": 3})]


def test_sync_calls_leaves_shelly_jobs():
    assert sync_calls([], {"jobs": [FACTORY]}, NOW) == []


def test_sync_calls_create_only_keeps_upcoming_jobs():
    new = _job(NOW + timedelta(hours=3))
    listed = {"jobs": [_core(2, timespec(NOW + timedelta(hours=8)))]}
    assert sync_calls([new], listed, NOW, create_only=True) == [_create(new)]


def test_sync_calls_create_only_deletes_passed_jobs():
    new = _job(NOW + timedelta(hours=3))
    listed = {"jobs": [_core(2, timespec(NOW - timedelta(hours=2))),
                       _core(3, timespec(NOW + timedelta(hours=8)))]}
    assert sync_calls([new], listed, NOW, create_only=True) == [
        RpcCall("Schedule.Delete", {"id": 2}), _create(new)]


def test_sync_calls_create_only_keeps_a_job_inside_the_guard_delay():
    # The plug may be about to fire it: the two clocks can differ by a second.
    listed = {"jobs": [_core(2, timespec(NOW - timedelta(seconds=30)))]}
    assert sync_calls([], listed, NOW, create_only=True) == []


def test_sync_calls_create_only_keeps_a_job_it_cannot_date():
    listed = {"jobs": [_core(2, "0 0 4 31 2 * 2026")]}
    assert sync_calls([], listed, NOW, create_only=True) == []


def test_sync_calls_never_creates_a_passed_job():
    job = _job(NOW)
    later = NOW + timedelta(seconds=30)
    assert sync_calls([job], {"jobs": []}, later) == []
    assert sync_calls([job], {"jobs": [_core(2, job.timespec)]}, later) == []


def _on(seconds: int) -> dict:
    return {"id": 0, "on": True, "toggle_after": seconds}


NO_CHANGE = Change(None, frozenset())


def test_change_added_running_window_switches_on_to_block_end():
    now = NOW + timedelta(hours=3)
    r = change([], [_dep(6)], now, 21600)
    assert r == Change(_on(14400), frozenset({NOW + timedelta(hours=1)}))


def test_change_book_margin_counts_as_started():
    r = change([], [_dep(5, 1)], NOW - timedelta(minutes=1), 30000, timedelta(minutes=2))
    assert r.params == _on(21660)
    assert r.confirm == frozenset({NOW})
    assert change([], [_dep(5, 1)], NOW - timedelta(minutes=3), 21600,
                  timedelta(minutes=2)) == NO_CHANGE


def test_change_extends_only_when_end_is_later():
    now = NOW + timedelta(hours=3)
    old = [_dep(6)]  # block ends 7 h
    assert change(old, old + [_dep(7, 1)], now, 21600).params == _on(18000)
    inside = Departure(NOW + timedelta(hours=5, minutes=30), 2)  # window 0:30..6:30
    assert change(old, old + [inside], now, 21600) == NO_CHANGE


def test_change_cancel_current_window_switches_off():
    now = NOW + timedelta(hours=3)
    assert change([_dep(6)], [], now, 21600) == Change({"id": 0, "on": False}, frozenset())


def test_change_cancel_with_other_window_covering_sends_nothing():
    now = NOW + timedelta(hours=3)
    assert change([_dep(6), _dep(7, 1)], [_dep(7, 1)], now, 21600) == NO_CHANGE


def test_change_shrinking_block_sends_nothing():
    now = NOW + timedelta(hours=3)
    assert change([_dep(6), _dep(8, 1)], [_dep(6)], now, 21600) == NO_CHANGE


def test_change_future_booking_sends_nothing():
    assert change([], [_dep(20, 1)], NOW, 21600) == NO_CHANGE


def test_change_move_running_window_later_switches_on_to_new_end():
    now = NOW + timedelta(hours=3)
    r = change([_dep(6, 1)], [_dep(7, 1)], now, 21600)
    assert r.params == _on(18000)


def test_change_move_running_window_earlier_sends_nothing():
    now = NOW + timedelta(hours=3)
    assert change([_dep(7, 1)], [_dep(6, 1)], now, 21600) == NO_CHANGE
