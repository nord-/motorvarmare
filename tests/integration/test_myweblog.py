"""MyWeblog bookings end to end: the fake API, `myweblog`, `core` and the Shelly simulator."""

from datetime import UTC, datetime, timedelta

import pytest

from integration.broker import Collector, connect, dev_passwords, unique_id, wait_until
from integration.test_core import _core_jobs, app  # noqa: F401 - `app` is a fixture
from motorvarmare.booking import WINDOW_SECONDS, timespec, window
from motorvarmare.contracts import TOPIC_MYWEBLOG_DATA, decode_myweblog_data

pytestmark = pytest.mark.integration

OBJECTS = [{"id": 1, "registration": "SE-XAA", "type_designator": "C172", "active": True}]


def _booking(departure: datetime, booking_id: int = 100) -> dict:
    return {"id": booking_id, "start_at": departure.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "object": {"id": 1}, "user": {"name": "Test Pilot"},
            "booking_type": {"name": "Flight"}, "is_primary": True}


def _departure(hours: float) -> datetime:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(microsecond=0)


def _linked_plug(app, sim):  # noqa: F811
    prefix = sim.prefixes[0]
    plug_id = app.adopt(sim, prefix, "SE-XAA")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None and p.reachable)
    reply = app.command("link", plug=plug_id, object_id=1, follow=True)
    assert reply.ok, reply
    return prefix, plug_id


def test_booking_gives_job_and_cancel_removes_it(core_proc, sim, app, myweblog_fake,  # noqa: F811
                                                 myweblog_proc):
    prefix, plug_id = _linked_plug(app, sim)
    departure = _departure(10)
    myweblog_fake.set(OBJECTS, [_booking(departure)])
    myweblog_proc.restart()

    assert wait_until(lambda: len(_core_jobs(sim, prefix)) == 1, 10), (
        sim.get(prefix)["jobs"], core_proc.log(), myweblog_proc.log())
    (job,) = _core_jobs(sim, prefix)
    assert job["timespec"] == timespec(window(departure).start)
    assert job["calls"][0]["params"]["toggle_after"] == WINDOW_SECONDS
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                   and p.next_departure_at == departure and p.schedule_synced is True)

    myweblog_fake.set(OBJECTS, [])
    myweblog_proc.restart()

    assert wait_until(lambda: not _core_jobs(sim, prefix), 10), (
        sim.get(prefix)["jobs"], core_proc.log(), myweblog_proc.log())
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                   and p.next_departure_at is None and p.schedule_synced is True)


def test_cancel_while_window_runs_switches_off(core_proc, sim, app, myweblog_fake,  # noqa: F811
                                               myweblog_proc):
    prefix, plug_id = _linked_plug(app, sim)
    myweblog_fake.set(OBJECTS, [_booking(_departure(2))])
    myweblog_proc.restart()
    assert wait_until(lambda: sim.get(prefix)["output"] is True, 15), (
        core_proc.log(), myweblog_proc.log())

    myweblog_fake.set(OBJECTS, [])
    myweblog_proc.restart()
    assert wait_until(lambda: sim.get(prefix)["output"] is False, 15), (
        core_proc.log(), myweblog_proc.log())
    app.wait_state(lambda s: app.plug(plug_id, s).output is False)


def test_myweblog_restart_while_fake_fails_keeps_jobs(broker, core_proc, sim, app,  # noqa: F811
                                                      myweblog_fake, myweblog_proc):
    prefix, plug_id = _linked_plug(app, sim)
    myweblog_fake.set(OBJECTS, [_booking(_departure(10))])
    myweblog_proc.restart()
    assert wait_until(lambda: len(_core_jobs(sim, prefix)) == 1, 10), core_proc.log()

    myweblog_fake.set(OBJECTS, [], fail=503)
    client = connect(broker, "web", dev_passwords()["web"], unique_id("mw-watch"))
    data = Collector(client, TOPIC_MYWEBLOG_DATA)
    myweblog_proc.restart()
    assert wait_until(lambda: any(decode_myweblog_data(p).error == "unavailable"
                                  for p in data.payloads() if p), 10), myweblog_proc.log()

    # Give `core` time to react to the error message, then check nothing was removed.
    wait_until(lambda: False, 2)
    assert len(_core_jobs(sim, prefix)) == 1, core_proc.log()
    assert app.plug(plug_id).schedule_synced is True
