from datetime import timedelta

from helpers import FakeClock
from motorvarmare.booking import Departure
from motorvarmare.contracts import LowPower, PlugConfig
from motorvarmare.core.plugs import Contact, Plug
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus, SwitchConfig, SwitchStatus

LP = LowPower(20, 60)


def make(clock=None):
    clock = clock or FakeClock()
    contact = Contact(clock, silence=60, reply=30)
    plug = Plug(PlugConfig("p1", "shellyflyg1-aa", "shellyoutdoorsg3-aa", "SE-ABC"), clock, contact)
    return clock, contact, plug


def sw(output, apower=None, started=None, duration=None):
    return SwitchStatus(output, apower, started, duration)


def gs(switch, unixtime=None, rssi=None):
    return DeviceStatus(switch, rssi, unixtime)


# --- Contact -----------------------------------------------------------------

def test_contact_poll_after_silence_then_unreachable():
    clock = FakeClock()
    c = Contact(clock, silence=60, reply=30)
    assert not c.reachable
    c.heard()
    assert c.reachable
    clock.advance(59)
    assert not c.needs_poll()
    clock.advance(1)
    assert c.needs_poll()
    c.polled()
    assert not c.needs_poll()
    clock.advance(29)
    assert not c.timed_out()
    assert c.reachable
    clock.advance(1)
    assert c.timed_out()
    assert not c.reachable


def test_contact_heard_clears_poll():
    clock = FakeClock()
    c = Contact(clock, silence=60, reply=30)
    c.heard()
    clock.advance(60)
    c.polled()
    clock.advance(20)
    c.heard()
    clock.advance(40)
    assert not c.timed_out()
    assert not c.needs_poll()
    clock.advance(20)
    assert c.needs_poll()


def test_online_false_unreachable_immediately():
    _, contact, plug = make()
    assert plug.on_online(True)
    assert contact.reachable
    assert plug.on_online(False)
    assert not contact.reachable
    assert not plug.snapshot(LP).reachable


def test_snapshot_nulls_fields_when_unreachable():
    clock, contact, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_device_info(DeviceInfo("d", "S3PL", "2.2.0"))
    plug.on_get_status(gs(sw(True, 500, 900, 28800), unixtime=1000, rssi=-60))
    assert plug.snapshot(LP).auto_off_at is not None
    seen = clock.now()
    plug.on_online(False)
    s = plug.snapshot(LP)
    assert not s.reachable
    assert (s.output, s.apower, s.auto_off_at, s.auto_off_ok, s.rssi) == (None,) * 5
    assert s.next_on_at is None
    assert not s.low_power
    assert s.last_seen == seen
    assert s.fw == "2.2.0"
    assert s.auto_off_delay == 28800


# --- low_power ---------------------------------------------------------------

def test_low_power_needs_duration():
    clock, _, plug = make()
    plug.on_switch_status(sw(True, 10))
    clock.advance(59)
    assert not plug.snapshot(LP).low_power
    clock.advance(1)
    assert plug.snapshot(LP).low_power


def test_low_power_false_at_25_watts():
    clock, _, plug = make()
    plug.on_switch_status(sw(True, 25))
    clock.advance(300)
    assert not plug.snapshot(LP).low_power


def test_low_power_resets_when_power_rises():
    clock, _, plug = make()
    plug.on_switch_status(sw(True, 10))
    clock.advance(50)
    plug.on_switch_status(sw(True, 400))
    clock.advance(10)
    plug.on_switch_status(sw(True, 10))
    clock.advance(59)
    assert not plug.snapshot(LP).low_power
    clock.advance(1)
    assert plug.snapshot(LP).low_power


def test_low_power_false_when_off():
    clock, _, plug = make()
    plug.on_switch_status(sw(False, 0))
    clock.advance(300)
    assert not plug.snapshot(LP).low_power


# --- auto_off_at -------------------------------------------------------------

def test_auto_off_at_synced_plug_clock():
    clock, _, plug = make()
    plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1000))
    assert plug.snapshot(LP).auto_off_at == clock.now() + timedelta(seconds=28700)


def test_auto_off_at_independent_of_pi_clock_error():
    # The wall clock on the Pi is hours off, but the remaining time is counted from the plug's clock.
    clock = FakeClock()
    clock.jump_wall(5 * 3600)
    _, _, plug = make(clock)
    plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1000))
    clock.advance(100)
    assert plug.snapshot(LP).auto_off_at == clock.now() + timedelta(seconds=28600)


def test_auto_off_at_unsynced_with_observed_on():
    clock, _, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_switch_status(sw(False))
    on_at = clock.now()
    plug.on_switch_status(sw(True, 500))
    clock.advance(120)
    plug.on_get_status(gs(sw(True, 500)))  # no unixtime, no timer fields
    assert plug.snapshot(LP).auto_off_at == on_at + timedelta(seconds=28800)


def test_auto_off_at_unsynced_without_observed_on_is_none():
    _, _, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_get_status(gs(sw(True, 500)))  # already on when core started
    assert plug.snapshot(LP).auto_off_at is None


def test_auto_off_at_unsynced_none_when_auto_off_disabled():
    _, _, plug = make()
    plug.on_config(SwitchConfig(False, 28800))
    plug.on_switch_status(sw(False))
    plug.on_switch_status(sw(True, 500))
    assert plug.snapshot(LP).auto_off_at is None


def test_auto_off_at_none_after_timer_expiry():
    clock, _, plug = make()
    plug.on_get_status(gs(sw(True, 500, 900.0, 60.0), unixtime=950))
    assert plug.snapshot(LP).auto_off_at is not None
    clock.advance(11)
    assert plug.snapshot(LP).auto_off_at is None
    plug.on_switch_status(sw(False))
    assert plug.snapshot(LP).auto_off_at is None


def test_auto_off_at_none_when_remaining_not_positive():
    _, _, plug = make()
    plug.on_get_status(gs(sw(True, 500, 900.0, 60.0), unixtime=960))
    assert plug.snapshot(LP).auto_off_at is None


def test_auto_off_at_none_when_off():
    _, _, plug = make()
    plug.on_get_status(gs(sw(False), unixtime=1000))
    assert plug.snapshot(LP).auto_off_at is None


def test_timer_restart_while_on_is_recomputed():
    clock, _, plug = make()
    plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1000))
    clock.advance(30)
    plug.on_switch_status(sw(True, 500, 930.0, 28800.0))
    assert plug.snapshot(LP).auto_off_at is None
    assert plug.wants_status_refresh()
    plug.on_get_status(gs(sw(True, 500, 930.0, 28800.0), unixtime=1030))
    assert plug.snapshot(LP).auto_off_at == clock.now() + timedelta(seconds=28700)


# --- apply_output and update --------------------------------------------

def test_apply_output_updates_snapshot():
    _, _, plug = make()
    plug.on_get_status(gs(sw(False, 0), unixtime=1000))
    assert plug.apply_output(True)
    assert plug.snapshot(LP).output is True
    assert not plug.apply_output(True)
    assert plug.apply_output(False)
    s = plug.snapshot(LP)
    assert s.output is False
    assert s.auto_off_at is None


def test_apply_output_on_gives_estimate_when_auto_off_known():
    clock, _, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_get_status(gs(sw(False), unixtime=1000))
    plug.apply_output(True)
    assert plug.snapshot(LP).auto_off_at == clock.now() + timedelta(seconds=28800)


def test_wants_status_refresh_on_turn_on():
    _, _, plug = make()
    plug.on_switch_status(sw(False))
    assert not plug.wants_status_refresh()
    plug.on_switch_status(sw(True, 500, 900.0, 28800.0))
    assert plug.wants_status_refresh()
    plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1000))
    assert not plug.wants_status_refresh()
    plug.on_switch_status(sw(True, 510, 900.0, 28800.0))
    assert not plug.wants_status_refresh()
    plug.on_switch_status(sw(True, 510, 950.0, 28800.0))
    assert plug.wants_status_refresh()


def test_wants_status_refresh_after_apply_output_on():
    _, _, plug = make()
    plug.apply_output(True)
    assert plug.wants_status_refresh()


def test_auto_off_ok_true_false_unknown():
    _, _, plug = make()
    plug.on_online(True)
    assert plug.snapshot(LP).auto_off_ok is None
    assert plug.on_config(SwitchConfig(True, 28800))
    s = plug.snapshot(LP)
    assert s.auto_off_ok is True and s.auto_off_delay == 28800
    assert plug.on_config(SwitchConfig(False, 28800))
    assert plug.snapshot(LP).auto_off_ok is False
    assert not plug.on_config(SwitchConfig(False, 28800))


def test_methods_report_changes():
    _, _, plug = make()
    assert plug.on_online(True)
    assert not plug.on_online(True)
    assert plug.on_switch_status(sw(True, 10))
    assert not plug.on_switch_status(sw(True, 10))
    assert plug.on_switch_status(sw(True, 11))
    assert plug.on_device_info(DeviceInfo("d", "m", "1.0"))
    assert not plug.on_device_info(DeviceInfo("d", "m", "1.0"))
    assert plug.on_get_status(gs(None, rssi=-50))
    assert not plug.on_get_status(gs(None, rssi=-50))


def test_snapshot_fields_when_reachable():
    clock, _, plug = make()
    plug.on_device_info(DeviceInfo("d", "m", "2.2.0"))
    plug.on_get_status(gs(sw(True, 512.3), rssi=-61))
    s = plug.snapshot(LP)
    assert (s.id, s.name, s.reachable, s.output, s.apower) == ("p1", "SE-ABC", True, True, 512.3)
    assert (s.rssi, s.fw, s.last_seen, s.next_on_at) == (-61, "2.2.0", clock.now(), None)


# --- fix round 1 --------------------------------------------------------------

def test_online_false_sticks_until_online_true():
    _, _, plug = make()
    plug.on_online(True)
    plug.on_online(False)
    plug.on_switch_status(sw(True, 100))
    assert not plug.snapshot(LP).reachable
    plug.on_online(True)
    assert plug.snapshot(LP).reachable


def test_contact_polled_again_after_timeout():
    clock = FakeClock()
    c = Contact(clock, silence=60, reply=30)
    c.heard()
    clock.advance(60)
    c.polled()
    clock.advance(30)
    assert c.timed_out()
    assert not c.needs_poll()
    clock.advance(30)
    assert c.needs_poll()


def test_on_get_status_unchanged_when_clock_moves():
    clock, _, plug = make()
    status = gs(sw(True, 500, 900.0, 28800.0), unixtime=1000)
    assert plug.on_get_status(status)
    clock.advance(10)
    assert not plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1010))
    clock.advance(10)
    assert not plug.on_get_status(gs(sw(True, 500, 900.0, 28800.0), unixtime=1021))


def test_apply_output_then_status_with_timer_keeps_estimate():
    clock, _, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_switch_status(sw(False))
    on_at = clock.now()
    plug.apply_output(True)
    clock.advance(1)
    plug.on_switch_status(sw(True, 500, 1000.0, 28800.0))
    plug.on_get_status(gs(sw(True, 500, 1000.0, 28800.0)))  # unsynced clock
    assert plug.snapshot(LP).auto_off_at == on_at + timedelta(seconds=28800)


def test_turn_on_during_outage_is_not_observed():
    clock, _, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_switch_status(sw(False))
    plug.on_online(False)
    plug.on_online(True)
    plug.on_switch_status(sw(True, 500))
    assert plug.snapshot(LP).auto_off_at is None


def test_turn_on_during_timeout_is_not_observed():
    clock, contact, plug = make()
    plug.on_config(SwitchConfig(True, 28800))
    plug.on_switch_status(sw(False))
    clock.advance(60)
    contact.polled()
    clock.advance(30)
    assert contact.timed_out()
    assert not plug.snapshot(LP).reachable
    plug.on_switch_status(sw(True, 500))
    assert plug.snapshot(LP).auto_off_at is None


# --- schedule state ----------------------------------------------------------

def test_snapshot_carries_schedule_fields_reachable_and_unreachable():
    clock, _, plug = make()
    plug.on_online(True)
    plug.schedule_synced = True
    plug.guard_at = clock.now() + timedelta(seconds=90)
    plug.next_on_at = clock.now() + timedelta(hours=1)
    for _ in range(2):
        s = plug.snapshot(LP)
        assert s.schedule_synced is True
        assert s.guard_at == clock.now() + timedelta(seconds=90)
        assert s.next_on_at == clock.now() + timedelta(hours=1)
        plug.on_online(False)


def test_snapshot_next_on_at_hidden_once_passed():
    clock, _, plug = make()
    plug.on_online(True)
    plug.next_on_at = clock.now() + timedelta(seconds=10)
    assert plug.snapshot(LP).next_on_at == plug.next_on_at
    clock.advance(11)
    assert plug.snapshot(LP).next_on_at is None


def test_forget_output_makes_output_unknown_until_next_status():
    _, _, plug = make()
    plug.on_get_status(gs(sw(True, 500, 900, 28800), unixtime=1000))
    assert plug.output is True
    plug.forget_output()
    assert plug.reachable
    assert plug.output is None
    assert plug.snapshot(LP).output is None
    plug.on_switch_status(sw(False))
    assert plug.output is False


def test_confirmations_survive_loss_of_contact():
    clock, _, plug = make()
    plug.on_online(True)
    assert plug.confirmed == set()
    plug.confirmed.add(clock.now())
    plug.on_online(False)
    plug.snapshot(LP)
    assert plug.confirmed == {clock.now()}


def test_snapshot_carries_next_departure():
    clock, _, plug = make()
    plug.on_online(True)
    at = clock.now() + timedelta(hours=8)
    s = plug.snapshot(LP, Departure(at, 5))
    assert (s.next_departure_at, s.next_booking_id) == (at, 5)
    plug.on_online(False)
    s = plug.snapshot(LP, Departure(at, None))
    assert (s.next_departure_at, s.next_booking_id) == (at, None)
    s = plug.snapshot(LP, None)
    assert (s.next_departure_at, s.next_booking_id) == (None, None)
