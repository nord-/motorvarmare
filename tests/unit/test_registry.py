import pytest

from motorvarmare.contracts import Config
from motorvarmare.core.config_store import ConfigStore
from motorvarmare.core.discovery import Discovery
from motorvarmare.core.plugs import Contact
from motorvarmare.core.registry import Registry, RegistryError
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus, SwitchStatus

STATUS = DeviceStatus(SwitchStatus(False, None, None, None), -60, 1000)


def info(n):
    return DeviceInfo(f"shelly-{n}", "S3PL-20112EU", "2.2.0")


@pytest.fixture
def env(clock, tmp_path):
    def factory():
        return Contact(clock, silence=60, reply=30)

    discovery = Discovery(clock, factory)
    store = ConfigStore(tmp_path / "config.json")
    return clock, discovery, store, Registry(store, clock, factory, discovery), factory


def discover(discovery, *names):
    for n in names:
        discovery.observe(f"pfx-{n}")
        discovery.probe_result(f"pfx-{n}", info(n), STATUS)


def test_adopt_moves_from_discovered_and_saves(env):
    _, discovery, store, reg, _ = env
    discover(discovery, "a")
    pc = reg.adopt("pfx-a", "  Hangar 1 ")
    assert (pc.prefix, pc.device_id, pc.name) == ("pfx-a", "shelly-a", "Hangar 1")
    assert len(pc.id) == 8
    assert discovery.get("pfx-a") is None
    assert reg.by_prefix("pfx-a") is reg.plugs[pc.id]
    assert reg.plugs[pc.id].contact.reachable
    assert store.load().plugs == (pc,)


def test_adopt_unknown_or_twice_raises_invalid(env):
    _, discovery, store, reg, _ = env
    with pytest.raises(RegistryError) as e:
        reg.adopt("pfx-x", "X")
    assert e.value.code == "invalid"
    discover(discovery, "a")
    for bad in ("", "   ", "x" * 21):
        with pytest.raises(RegistryError) as e:
            reg.adopt("pfx-a", bad)
        assert e.value.code == "invalid"
    reg.adopt("pfx-a", "A")
    discovery.add_direct("pfx-a", info("a"))  # left in discovered by mistake
    with pytest.raises(RegistryError) as e:
        reg.adopt("pfx-a", "A2")
    assert e.value.code == "invalid"
    assert len(store.load().plugs) == 1


def test_adopt_ids_unique(env, monkeypatch):
    _, discovery, _, reg, _ = env
    discover(discovery, "a", "b")
    seq = iter(["aaaaaaaa", "aaaaaaaa", "bbbbbbbb"])
    monkeypatch.setattr("motorvarmare.core.registry.secrets.token_hex", lambda n: next(seq))
    a = reg.adopt("pfx-a", "A")
    b = reg.adopt("pfx-b", "B")
    assert (a.id, b.id) == ("aaaaaaaa", "bbbbbbbb")


def test_remove_reachable_goes_to_discovered(env):
    _, discovery, store, reg, _ = env
    discover(discovery, "a", "b")
    a = reg.adopt("pfx-a", "A")
    b = reg.adopt("pfx-b", "B")
    reg.plugs[b.id].contact.offline()  # b has no contact
    reg.remove(a.id)
    reg.remove(b.id)
    assert [d.prefix for d in discovery.entries()] == ["pfx-a"]
    assert discovery.get("pfx-a")[0] == info("a")
    assert reg.plugs == {} and store.load().plugs == ()
    with pytest.raises(RegistryError) as e:
        reg.remove(a.id)
    assert e.value.code == "unknown_plug"


def test_state_order_follows_config(env):
    clock, discovery, store, reg, factory = env
    discover(discovery, "a", "b", "c")
    ids = [reg.adopt(f"pfx-{n}", n.upper()).id for n in "ab"]
    discover(discovery, "d")
    assert [p.id for p in reg.state().plugs] == ids
    reg.reorder(list(reversed(ids)))
    st = reg.state()
    assert [p.name for p in st.plugs] == ["B", "A"]
    assert [d.prefix for d in st.discovered] == ["pfx-c", "pfx-d"]
    assert st.published_at == clock.now()
    # saved order survives restart
    again = Registry(store, clock, factory, discovery)
    assert [p.id for p in again.state().plugs] == list(reversed(ids))


def test_rename_and_reorder_validation(env):
    _, discovery, store, reg, _ = env
    discover(discovery, "a", "b")
    a = reg.adopt("pfx-a", "A").id
    b = reg.adopt("pfx-b", "B").id
    reg.rename(a, " Nytt namn ")
    assert reg.plugs[a].config.name == "Nytt namn"
    assert store.load().plugs[0].name == "Nytt namn"
    for bad in ("", "  ", "x" * 21):
        with pytest.raises(RegistryError) as e:
            reg.rename(a, bad)
        assert e.value.code == "invalid"
    with pytest.raises(RegistryError) as e:
        reg.rename("nope", "X")
    assert e.value.code == "unknown_plug"
    for bad in ([a], [a, a], [a, b, "x"], [a, "x"], []):
        with pytest.raises(RegistryError) as e:
            reg.reorder(bad)
        assert e.value.code == "invalid"
    assert [p.id for p in reg.config.plugs] == [a, b]


def test_failed_save_leaves_registry_unchanged(env, monkeypatch):
    _, discovery, store, reg, _ = env
    discover(discovery, "a")

    def boom(cfg):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", boom)
    with pytest.raises(OSError):
        reg.adopt("pfx-a", "A")
    assert reg.plugs == {} and reg.config == Config()
    assert discovery.get("pfx-a") is not None


def test_book_saves_departure_and_survives_reload(env, tmp_path, clock):
    from datetime import timedelta
    _, discovery, store, reg, factory = env
    discover(discovery, "a")
    pc = reg.adopt("pfx-a", "A")
    dep = clock.now() + timedelta(hours=8)
    reg.book(pc.id, dep)
    assert reg.plugs[pc.id].config.departure_at == dep
    assert reg.state().plugs[0].id == pc.id
    reloaded = Registry(ConfigStore(tmp_path / "config.json"), clock, factory, discovery)
    assert reloaded.plugs[pc.id].config.departure_at == dep
    reg.book(pc.id, None)
    assert reg.plugs[pc.id].config.departure_at is None
    assert store.load().plugs[0].departure_at is None


def _linked(env, object_id=7):
    from dataclasses import replace
    _, discovery, _, reg, _ = env
    discover(discovery, "a")
    plug = reg.plugs[reg.adopt("pfx-a", "A").id]
    plug.config = replace(plug.config, object_id=object_id)
    return reg, plug


def test_registry_departures_include_bookings_for_linked_following(env):
    from datetime import timedelta
    from motorvarmare.booking import Departure
    from motorvarmare.contracts import MwBooking
    clock = env[0]
    reg, plug = _linked(env)
    at = clock.now() + timedelta(hours=8)
    assert reg.bookings is None
    assert reg.departures(plug.config, clock.now()) == []
    reg.bookings = (MwBooking(5, 7, at, "Test Pilot", None),
                    MwBooking(6, 8, at, "Test Pilot", None))
    assert reg.departures(plug.config, clock.now()) == [Departure(at, 5)]


def test_state_carries_next_departure_and_booking_id(env):
    from datetime import timedelta
    from dataclasses import replace
    from motorvarmare.contracts import MwBooking
    clock = env[0]
    reg, plug = _linked(env)
    assert reg.state().plugs[0].next_departure_at is None
    at = clock.now() + timedelta(hours=8)
    reg.bookings = (MwBooking(5, 7, at, "Test Pilot", None),)
    s = reg.state().plugs[0]
    assert (s.next_departure_at, s.next_booking_id) == (at, 5)
    manual = at - timedelta(hours=1)
    plug.config = replace(plug.config, departure_at=manual)
    s = reg.state().plugs[0]
    assert (s.next_departure_at, s.next_booking_id) == (manual, None)


def test_book_unknown_plug(env):
    reg = env[3]
    with pytest.raises(RegistryError) as e:
        reg.book("nope", None)
    assert e.value.code == "unknown_plug"


def test_link_saves_object_id_and_follow(env):
    _, discovery, store, reg, _ = env
    discover(discovery, "a")
    pid = reg.adopt("pfx-a", "A").id
    reg.link(pid, 0, False)
    assert (reg.plugs[pid].config.object_id, reg.plugs[pid].config.follow_myweblog) == (0, False)
    assert store.load().plugs[0].object_id == 0
    reg.link(pid, None, True)
    assert reg.plugs[pid].config.object_id is None


def test_link_unknown_plug(env):
    with pytest.raises(RegistryError) as e:
        env[3].link("nope", 1, True)
    assert e.value.code == "unknown_plug"
