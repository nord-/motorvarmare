import logging

from helpers import FakeClock
from motorvarmare.core.discovery import Discovery
from motorvarmare.core.plugs import Contact
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus, SwitchStatus

INFO = DeviceInfo("shellyoutdoorsg3-aa", "S3PL-20112EU", "2.2.0")
STATUS = DeviceStatus(SwitchStatus(False, None, None, None), -60, 1000)


def make(clock=None, **kw):
    clock = clock or FakeClock()
    return clock, Discovery(clock, lambda: Contact(clock, silence=60, reply=30), **kw)


def test_discovery_probe_success_adds_entry(caplog):
    clock, d = make()
    caplog.set_level(logging.INFO)
    assert d.observe("pfx-a")
    assert not d.observe("pfx-a")  # probe in progress
    assert d.probe_result("pfx-a", INFO, STATUS)
    assert not d.observe("pfx-a")
    info, disc = d.get("pfx-a")
    assert info == INFO
    assert (disc.prefix, disc.model, disc.first_seen) == ("pfx-a", "S3PL-20112EU", clock.now())
    assert d.entries() == (disc,)
    assert "Discovered plug pfx-a (S3PL-20112EU)" in caplog.messages


def test_discovery_backoff_five_minutes():
    clock, d = make()
    assert d.observe("pfx-a")
    assert not d.probe_result("pfx-a", None, STATUS)
    assert not d.observe("pfx-a")
    clock.advance(299)
    assert not d.observe("pfx-a")
    clock.advance(1)
    assert d.observe("pfx-a")


def test_discovery_requires_switch0():
    _, d = make()
    d.observe("pfx-a")
    assert not d.probe_result("pfx-a", INFO, DeviceStatus(None, None, None))
    assert d.entries() == ()
    assert not d.observe("pfx-a")  # backoff


def test_discovery_cap_20_logs_once(caplog):
    clock, d = make()
    for i in range(20):
        d.observe(f"p{i}")
        assert d.probe_result(f"p{i}", INFO, STATUS)
    for _ in range(3):
        assert d.observe("extra")
        assert not d.probe_result("extra", INFO, STATUS)
        clock.advance(300)
    assert len(d.entries()) == 20
    assert [m for m in caplog.messages if "More than 20" in m] == [
        "More than 20 discovered plugs; ignoring extra"]


def test_discovery_entry_expires_on_lost_contact():
    clock, d = make()
    d.observe("pfx-a")
    d.probe_result("pfx-a", INFO, STATUS)
    clock.advance(59)
    assert d.polls_due() == []
    clock.advance(1)
    assert d.polls_due() == ["pfx-a"]
    assert d.polls_due() == []  # polled() was called
    clock.advance(29)
    assert d.expire() == []
    clock.advance(1)
    assert d.expire() == ["pfx-a"]
    assert d.get("pfx-a") is None
    assert d.entries() == ()


def test_discovery_heard_keeps_entry_alive():
    clock, d = make()
    d.observe("pfx-a")
    d.probe_result("pfx-a", INFO, STATUS)
    clock.advance(60)
    assert d.polls_due() == ["pfx-a"]
    clock.advance(20)
    assert not d.observe("pfx-a")  # heard()
    clock.advance(20)
    assert d.expire() == []


def test_discovery_order_oldest_first():
    clock, d = make()
    for p in ("b", "a", "c"):
        d.observe(p)
        d.probe_result(p, INFO, STATUS)
        clock.advance(1)
    assert [e.prefix for e in d.entries()] == ["b", "a", "c"]


def test_discovery_add_direct_drop_and_offline():
    _, d = make()
    d.add_direct("pfx-a", INFO)
    d.add_direct("pfx-b", INFO)
    assert [e.prefix for e in d.entries()] == ["pfx-a", "pfx-b"]
    d.drop("pfx-a")
    d.offline("pfx-b")
    assert d.entries() == ()
    assert d.observe("pfx-a")  # can be discovered again


def test_discovery_prunes_backoff_and_ignored():
    clock, d = make(max_entries=1)
    d.observe("a")
    d.probe_result("a", INFO, STATUS)
    d.observe("x")
    d.probe_result("x", None, None)
    d.observe("y")
    d.probe_result("y", INFO, STATUS)  # over the cap
    assert len(d._backoff) == 2 and len(d._ignored) == 1
    clock.advance(3601)
    d.observe("z")
    assert len(d._backoff) == 0 and len(d._ignored) == 0
