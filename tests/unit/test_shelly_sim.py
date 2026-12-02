"""Schedule and `toggle_after` support in the Shelly simulator (no broker)."""

import importlib.util
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("shelly_sim", ROOT / "tools" / "shelly_sim.py")
shelly_sim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shelly_sim)

# 2026-12-10 08:00:00 in Europe/Stockholm (UTC+1) is 07:00:00 UTC.
TIMESPEC = "0 0 8 10 12 * 2026"
FIRE_AT = datetime(2026, 12, 10, 7, 0, 0, tzinfo=timezone.utc)
JOB = {"enable": True, "timespec": TIMESPEC,
       "calls": [{"method": "Switch.Set", "params": {"id": 0, "on": True, "toggle_after": 600}}]}


def make_plug():
    return shelly_sim.SimPlug(1, "sim", "localhost", 1883, "pw", None, threading.RLock())


def test_initial_config_is_unconfigured():
    plug = make_plug()
    assert plug.config["switch:0"]["initial_state"] == "off"
    assert plug.config["sys"]["location"] == {"tz": None}


def test_schedule_list_has_factory_job():
    result = make_plug()._rpc("Schedule.List", {})
    assert result["jobs"] == [{"id": 1, "enable": True, "timespec": "0 0 0 * * 0,1,2,3,4,5,6",
                               "calls": [{"method": "Shelly.Update",
                                          "params": {"stage": "stable"},
                                          "origin": "shelly_service"}]}]
    assert "rev" in result


def test_create_and_delete_job():
    plug = make_plug()
    created = plug._rpc("Schedule.Create", JOB)
    assert created["id"] == 2
    assert [j["id"] for j in plug._rpc("Schedule.List", {})["jobs"]] == [1, 2]
    plug._rpc("Schedule.Delete", {"id": 2})
    assert [j["id"] for j in plug._rpc("Schedule.List", {})["jobs"]] == [1]
    assert plug.info()["jobs"] == plug._rpc("Schedule.List", {})["jobs"]


def test_job_fires_once_with_loopback_and_toggle_after():
    plug = make_plug()
    plug.fire_due_jobs(FIRE_AT - timedelta(hours=1))
    plug._rpc("Schedule.Create", JOB)
    plug.fire_due_jobs(FIRE_AT - timedelta(seconds=1))
    assert plug.output is False
    plug.fire_due_jobs(FIRE_AT + timedelta(seconds=1))
    assert plug.output is True
    assert plug.source == "loopback"
    assert plug.timer_type == "toggle_after" and plug.timer_duration == 600
    plug._set_output(False, "MQTT")
    plug.fire_due_jobs(FIRE_AT + timedelta(minutes=1))
    assert plug.output is False
    assert len(plug._rpc("Schedule.List", {})["jobs"]) == 2


def test_job_created_after_its_time_never_fires():
    plug = make_plug()
    plug.fire_due_jobs(FIRE_AT + timedelta(minutes=5))
    plug._rpc("Schedule.Create", JOB)
    plug.fire_due_jobs(FIRE_AT + timedelta(minutes=10))
    assert plug.output is False


def test_toggle_after_replaces_timer():
    plug = make_plug()
    plug._rpc("Switch.Set", {"id": 0, "on": True})
    assert plug.timer_type == "auto_off" and plug.timer_duration == 3600.0
    plug._rpc("Switch.Set", {"id": 0, "on": True, "toggle_after": 120})
    status = plug.switch_status()
    assert status["timer_type"] == "toggle_after" and status["timer_duration"] == 120
