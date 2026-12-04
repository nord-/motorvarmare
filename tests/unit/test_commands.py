import asyncio
from datetime import timedelta

import pytest

from motorvarmare.contracts import Command, Reply
from motorvarmare.core.commands import CommandHandler, RpcFailed, RpcTimeout
from motorvarmare.core.config_store import ConfigStore
from motorvarmare.core.discovery import Discovery
from motorvarmare.core.plugs import Contact
from motorvarmare.core.registry import Registry
from motorvarmare.core.shelly import DeviceInfo, DeviceStatus, SwitchStatus


class FakeRpc:
    def __init__(self):
        self.calls = []
        self.error = None
        self.gate = None  # asyncio.Event that holds the reply

    async def call(self, prefix, method, params, expected_src):
        self.calls.append((prefix, method, params, expected_src))
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return {"was_on": False}


class Env:
    def __init__(self, clock, tmp_path):
        def factory():
            return Contact(clock, silence=60, reply=30)

        self.clock = clock
        self.discovery = Discovery(clock, factory)
        self.registry = Registry(ConfigStore(tmp_path / "config.json"), clock, factory,
                                 self.discovery)
        self.rpc = FakeRpc()
        self.published = []
        self.events = []

        async def publish(config_changed):
            self.published.append(config_changed)
            self.events.append("publish")

        self.publish = publish
        self.handler = CommandHandler(self.registry, self.rpc, clock, publish, rpc_timeout=0.05)

    def discover(self, n):
        prefix = f"pfx-{n}"
        self.discovery.observe(prefix)
        self.discovery.probe_result(
            prefix, DeviceInfo(f"shelly-{n}", "S3PL-20112EU", "2.2.0"),
            DeviceStatus(SwitchStatus(False, None, None, None), -60, 1000))
        return prefix

    def adopt(self, n, name=None):
        return self.registry.adopt(self.discover(n), name or f"Plugg {n}").id

    def cmd(self, action, id_="c1", age=0, **kw):
        return Command(id_, self.clock.now() - timedelta(seconds=age), action, **kw)

    def status(self, pid):
        return self.registry.plugs[pid].snapshot(self.registry.config.low_power)


@pytest.fixture
def env(clock, tmp_path):
    return Env(clock, tmp_path)


def run(coro):
    return asyncio.run(coro)


def test_on_sends_switch_set_without_toggle_after(env):
    pid = env.adopt("a")
    reply = run(env.handler.handle(env.cmd("on", plug=pid)))
    assert reply == Reply(ok=True)
    assert env.rpc.calls == [("pfx-a", "Switch.Set", {"id": 0, "on": True}, "shelly-a")]
    assert env.status(pid).output is True


def test_off(env):
    pid = env.adopt("a")
    assert run(env.handler.handle(env.cmd("off", plug=pid))).ok
    assert env.rpc.calls[0][2] == {"id": 0, "on": False}
    assert env.status(pid).output is False


def test_on_unknown_plug(env):
    reply = run(env.handler.handle(env.cmd("on", plug="nope")))
    assert reply == Reply.error_of("unknown_plug")
    assert env.rpc.calls == []


def test_on_unreachable(env):
    pid = env.adopt("a")
    env.registry.plugs[pid].on_online(False)
    reply = run(env.handler.handle(env.cmd("on", plug=pid)))
    assert reply == Reply.error_of("unreachable")
    assert env.rpc.calls == []


def test_on_timeout(env):
    pid = env.adopt("a")
    env.rpc.error = RpcTimeout()
    assert run(env.handler.handle(env.cmd("on", plug=pid))) == Reply.error_of("timeout")
    env.rpc.error = None

    async def hang():
        env.rpc.gate = asyncio.Event()  # never opened: the handler gives up on its own
        return await env.handler.handle(env.cmd("on", id_="c2", plug=pid))

    assert run(hang()) == Reply.error_of("timeout")
    assert env.published == []


def test_on_rpc_error_frame_gives_internal(env):
    pid = env.adopt("a")
    env.rpc.error = RpcFailed("Argument 'id', value 5 not found!")
    reply = run(env.handler.handle(env.cmd("on", plug=pid)))
    assert reply == Reply.error_of("internal", "Argument 'id', value 5 not found!")
    assert env.published == []


def test_state_published_before_reply(env):
    pid = env.adopt("a")

    async def go():
        reply = await env.handler.handle(env.cmd("on", plug=pid))
        env.events.append("reply")
        return reply

    run(go())
    assert env.events == ["publish", "reply"]
    assert env.published == [False]


def test_stale_command_not_executed(env):
    pid = env.adopt("a")
    assert run(env.handler.handle(env.cmd("on", plug=pid, age=10.5))) == Reply.error_of("stale")
    assert env.rpc.calls == []
    assert run(env.handler.handle(env.cmd("on", id_="c2", plug=pid, age=10))).ok


def test_duplicate_id_same_reply_no_second_rpc(env):
    pid = env.adopt("a")
    first = run(env.handler.handle(env.cmd("on", plug=pid)))
    second = run(env.handler.handle(env.cmd("on", plug=pid)))
    assert first == second == Reply(ok=True)
    assert len(env.rpc.calls) == 1


def test_concurrent_duplicate_waits_for_original(env):
    pid = env.adopt("a")
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=5)

    async def go():
        env.rpc.gate = asyncio.Event()
        a = asyncio.create_task(handler.handle(env.cmd("on", plug=pid)))
        await asyncio.sleep(0)
        b = asyncio.create_task(handler.handle(env.cmd("on", plug=pid)))
        await asyncio.sleep(0.01)
        assert not a.done() and not b.done()
        env.rpc.gate.set()
        return await a, await b

    a, b = run(go())
    assert a == b == Reply(ok=True)
    assert len(env.rpc.calls) == 1


def test_duplicate_forgotten_after_60s(env):
    pid = env.adopt("a")
    run(env.handler.handle(env.cmd("on", plug=pid)))
    env.clock.advance(61)
    run(env.handler.handle(env.cmd("on", plug=pid)))
    assert len(env.rpc.calls) == 2
    assert len(env.handler._seen) == 1  # the old one was forgotten, the cache does not grow


def test_rename_trim_and_length(env):
    pid = env.adopt("a")
    assert run(env.handler.handle(env.cmd("rename", "r1", plug=pid, name="  Ny  "))).ok
    assert env.registry.plugs[pid].config.name == "Ny"
    for i, bad in enumerate(("", "   ", "x" * 21)):
        reply = run(env.handler.handle(env.cmd("rename", f"b{i}", plug=pid, name=bad)))
        assert reply == Reply.error_of("invalid")
    assert env.registry.plugs[pid].config.name == "Ny"
    reply = run(env.handler.handle(env.cmd("rename", "r2", plug="nope", name="X")))
    assert reply == Reply.error_of("unknown_plug")


def test_reorder_must_be_permutation(env):
    a, b = env.adopt("a"), env.adopt("b")
    assert run(env.handler.handle(env.cmd("reorder", "o1", order=(b, a)))).ok
    assert [p.id for p in env.registry.config.plugs] == [b, a]
    for i, bad in enumerate(((a,), (a, a), (a, b, "x"), (a, "x"))):
        assert run(env.handler.handle(env.cmd("reorder", f"o{i + 2}", order=bad))) \
            == Reply.error_of("invalid")


def test_adopt_unknown_prefix_invalid(env):
    reply = run(env.handler.handle(env.cmd("adopt", prefix="pfx-x", name="X")))
    assert reply == Reply.error_of("invalid")
    assert env.published == []


def test_adopt_twice_invalid(env):
    prefix = env.discover("a")
    assert run(env.handler.handle(env.cmd("adopt", "d1", prefix=prefix, name="A"))).ok
    reply = run(env.handler.handle(env.cmd("adopt", "d2", prefix=prefix, name="A2")))
    assert reply == Reply.error_of("invalid")
    assert len(env.registry.config.plugs) == 1


def test_remove_plug_that_is_on_sends_no_rpc(env):
    pid = env.adopt("a")
    plug = env.registry.plugs[pid]
    plug.apply_output(True)
    assert run(env.handler.handle(env.cmd("remove", plug=pid))).ok
    assert env.rpc.calls == []
    assert pid not in env.registry.plugs
    assert plug.snapshot(env.registry.config.low_power).output is True
    assert run(env.handler.handle(env.cmd("remove", "r2", plug=pid))) \
        == Reply.error_of("unknown_plug")


def test_config_change_publishes_config(env):
    pid = env.adopt("a")
    other = env.adopt("b")
    run(env.handler.handle(env.cmd("rename", "1", plug=pid, name="N")))
    run(env.handler.handle(env.cmd("reorder", "2", order=(other, pid))))
    run(env.handler.handle(env.cmd("remove", "3", plug=pid)))
    run(env.handler.handle(env.cmd("adopt", "4", prefix=env.discover("c"), name="C")))
    run(env.handler.handle(env.cmd("rename", "5", plug="nope", name="N")))  # fails
    assert env.published == [True, True, True, True]


def test_unexpected_exception_gives_internal(env):
    pid = env.adopt("a")
    env.rpc.error = RuntimeError("boom")
    assert run(env.handler.handle(env.cmd("on", plug=pid))) == Reply.error_of("internal")


def test_cancelled_original_does_not_poison_id(env):
    pid = env.adopt("a")
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=5)

    async def go():
        env.rpc.gate = asyncio.Event()
        a = asyncio.create_task(handler.handle(env.cmd("on", plug=pid)))
        await asyncio.sleep(0)
        b = asyncio.create_task(handler.handle(env.cmd("on", plug=pid)))
        await asyncio.sleep(0)
        a.cancel()
        await asyncio.sleep(0.01)
        env.rpc.gate.set()
        reply_b = await b
        reply_c = await handler.handle(env.cmd("on", plug=pid))
        return reply_b, reply_c

    b, c = run(go())
    assert b == c == Reply(ok=True)
    assert len(env.rpc.calls) == 2  # the original was cancelled, the duplicate was executed


def test_cancelled_original_then_later_retry_executes(env):
    pid = env.adopt("a")
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=5)

    async def go():
        env.rpc.gate = asyncio.Event()
        a = asyncio.create_task(handler.handle(env.cmd("on", plug=pid)))
        await asyncio.sleep(0)
        a.cancel()
        await asyncio.sleep(0)
        env.rpc.gate.set()
        return await handler.handle(env.cmd("on", plug=pid))

    assert run(go()) == Reply(ok=True)


def test_publish_failure_still_ok_for_on_and_config_change(env):
    pid = env.adopt("a")

    async def boom(config_changed):
        raise RuntimeError("mqtt down")

    handler = CommandHandler(env.registry, env.rpc, env.clock, boom, rpc_timeout=5)
    assert run(handler.handle(env.cmd("on", "p1", plug=pid))) == Reply(ok=True)
    assert env.status(pid).output is True
    assert run(handler.handle(env.cmd("rename", "p2", plug=pid, name="Ny"))) == Reply(ok=True)
    assert env.registry.plugs[pid].config.name == "Ny"


# --- book ---

def dep(env, **delta):
    return env.clock.now() + timedelta(**delta)


def book(env, pid, departure, id_="b1"):
    return run(env.handler.handle(env.cmd("book", id_, plug=pid, departure_at=departure)))


def test_book_before_window_saves_without_rpc(env):
    pid = env.adopt("a")
    d = dep(env, hours=8)
    assert book(env, pid, d) == Reply(ok=True)
    assert env.rpc.calls == []
    plug = env.registry.plugs[pid]
    assert plug.config.departure_at == d
    assert plug.confirmed == set()
    assert env.published == [True]


def test_book_inside_margin_switches_on(env):
    pid = env.adopt("a")
    d = dep(env, hours=5, minutes=1)
    assert book(env, pid, d).ok
    assert env.rpc.calls == [("pfx-a", "Switch.Set",
                              {"id": 0, "on": True, "toggle_after": 21660}, "shelly-a")]
    assert env.registry.plugs[pid].confirmed == {d - timedelta(hours=5)}
    assert env.status(pid).output is True


def test_book_toggle_after_capped_at_auto_off(env):
    pid = env.adopt("a")
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=0.05,
                             auto_off_seconds=21600)
    run(handler.handle(env.cmd("book", plug=pid, departure_at=dep(env, hours=5, minutes=1))))
    assert env.rpc.calls[0][2]["toggle_after"] == 21600


def test_book_inside_window_toggle_after_is_time_left(env):
    pid = env.adopt("a")
    assert book(env, pid, dep(env, hours=2)).ok
    assert env.rpc.calls[0][2] == {"id": 0, "on": True, "toggle_after": 10800}


def test_book_past_and_beyond_horizon_invalid_with_message(env):
    pid = env.adopt("a")
    past = book(env, pid, dep(env, minutes=-1), "b1")
    assert past.error == "invalid" and past.message
    far = book(env, pid, dep(env, days=9), "b2")
    assert far == Reply.error_of("invalid", "Pick a departure within 7 days")
    assert env.rpc.calls == [] and env.registry.plugs[pid].config.departure_at is None


def test_book_unknown_plug(env):
    assert book(env, "nope", dep(env, hours=8)) == Reply.error_of("unknown_plug")


def test_book_unreachable_when_switch_needed_saves_nothing(env):
    pid = env.adopt("a")
    env.registry.plugs[pid].on_online(False)
    assert book(env, pid, dep(env, hours=2)) == Reply.error_of("unreachable")
    assert env.registry.plugs[pid].config.departure_at is None
    assert env.published == []


def test_book_timeout_and_rpc_failure_save_nothing(env):
    pid = env.adopt("a")
    env.rpc.error = RpcTimeout()
    assert book(env, pid, dep(env, hours=2), "b1") == Reply.error_of("timeout")
    env.rpc.error = RpcFailed("boom")
    assert book(env, pid, dep(env, hours=2), "b2") == Reply.error_of("internal", "boom")
    assert env.registry.plugs[pid].config.departure_at is None


def test_book_unreachable_when_no_switch_needed_saves(env):
    pid = env.adopt("a")
    env.registry.plugs[pid].on_online(False)
    d = dep(env, hours=8)
    assert book(env, pid, d) == Reply(ok=True)
    assert env.registry.plugs[pid].config.departure_at == d


def test_remove_inside_running_window_switches_off(env):
    pid = env.adopt("a")
    assert book(env, pid, dep(env, hours=2), "b1").ok
    env.rpc.calls.clear()
    assert book(env, pid, None, "b2").ok
    assert env.rpc.calls[0][2] == {"id": 0, "on": False}
    assert env.registry.plugs[pid].config.departure_at is None
    assert env.status(pid).output is False


def test_move_running_booking_into_its_own_window_sends_single_on(env):
    pid = env.adopt("a")
    assert book(env, pid, dep(env, hours=2), "b1").ok
    env.rpc.calls.clear()
    assert book(env, pid, dep(env, hours=3), "b2").ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": True, "toggle_after": 14400}]


def test_move_running_booking_to_later_switches_off(env):
    pid = env.adopt("a")
    assert book(env, pid, dep(env, hours=2), "b1").ok
    env.rpc.calls.clear()
    later = dep(env, hours=8)
    assert book(env, pid, later, "b2").ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": False}]
    assert later - timedelta(hours=5) not in env.registry.plugs[pid].confirmed


def test_book_clears_guard_at(env):
    pid = env.adopt("a")
    plug = env.registry.plugs[pid]
    mark = {dep(env, hours=-1)}
    plug.guard_at = dep(env, minutes=1)
    plug.confirmed = set(mark)
    plug.schedule_synced = True
    plug.next_on_at = dep(env, hours=1)
    assert book(env, pid, dep(env, hours=8)).ok
    assert plug.guard_at is None and plug.confirmed == mark
    assert plug.schedule_synced is None and plug.next_on_at is None


def test_book_calls_booked_hook(env):
    pid = env.adopt("a")
    seen = []

    async def publish(config_changed):
        seen.append("publish")

    handler = CommandHandler(env.registry, env.rpc, env.clock, publish, rpc_timeout=0.05,
                             booked=lambda p: seen.append(("booked", p.config.id)))
    run(handler.handle(env.cmd("book", plug=pid, departure_at=dep(env, hours=8))))
    assert seen == [("booked", pid), "publish"]


def test_book_commands_run_one_at_a_time(env):
    pid = env.adopt("a")
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=5)

    async def main():
        env.rpc.gate = asyncio.Event()
        a = asyncio.create_task(handler.handle(
            env.cmd("book", "b1", plug=pid, departure_at=dep(env, hours=2))))
        await asyncio.sleep(0.01)
        assert handler.booking_in_progress(pid)
        b = asyncio.create_task(handler.handle(
            env.cmd("book", "b2", plug=pid, departure_at=None)))
        await asyncio.sleep(0.01)
        assert len(env.rpc.calls) == 1 and not b.done()
        env.rpc.gate.set()
        await asyncio.gather(a, b)
        assert not handler.booking_in_progress(pid)

    run(main())
    # the second book saw the first as the old, running booking and switched off
    assert [c[2]["on"] for c in env.rpc.calls] == [True, False]
    assert env.registry.plugs[pid].config.departure_at is None


# --- link and blocks ---

def mw(env, booking_id, object_id, **delta):
    from motorvarmare.contracts import MwBooking
    return MwBooking(booking_id, object_id, dep(env, **delta), "Test Pilot", None)


def link(env, pid, object_id, follow=True, id_="l1"):
    return run(env.handler.handle(
        env.cmd("link", id_, plug=pid, object_id=object_id, follow=follow)))


def test_link_saves_and_publishes_config(env):
    pid = env.adopt("a")
    assert link(env, pid, 7) == Reply(ok=True)
    cfg = env.registry.plugs[pid].config
    assert (cfg.object_id, cfg.follow_myweblog) == (7, True)
    assert env.rpc.calls == [] and env.published == [True]


def test_link_unknown_plug(env):
    assert link(env, "nope", 7) == Reply.error_of("unknown_plug")


def test_link_into_running_myweblog_window_switches_on_and_confirms(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    assert link(env, pid, 7).ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": True, "toggle_after": 10800}]
    assert env.registry.plugs[pid].confirmed == {dep(env, hours=-3)}
    assert env.status(pid).output is True


def test_unlink_during_running_window_switches_off(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    assert link(env, pid, 7, id_="l1").ok
    env.rpc.calls.clear()
    assert link(env, pid, None, id_="l2").ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": False}]
    assert env.registry.plugs[pid].config.object_id is None


def test_follow_off_during_running_window_switches_off(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    assert link(env, pid, 7, id_="l1").ok
    env.rpc.calls.clear()
    assert link(env, pid, 7, follow=False, id_="l2").ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": False}]
    assert env.registry.plugs[pid].config.follow_myweblog is False


def test_link_needing_switch_on_unreachable_saves_nothing(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    env.registry.plugs[pid].on_online(False)
    assert link(env, pid, 7) == Reply.error_of("unreachable")
    assert env.registry.plugs[pid].config.object_id is None
    assert env.published == []


def test_book_inside_longer_block_sends_nothing(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=4),)
    assert link(env, pid, 7).ok
    env.rpc.calls.clear()
    assert book(env, pid, dep(env, hours=2)).ok
    assert env.rpc.calls == []
    assert env.registry.plugs[pid].config.departure_at is not None


def test_book_extending_block_switches_on_to_new_end(env):
    pid = env.adopt("a")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    assert link(env, pid, 7).ok
    env.rpc.calls.clear()
    assert book(env, pid, dep(env, hours=4)).ok
    assert [c[2] for c in env.rpc.calls] == [{"id": 0, "on": True, "toggle_after": 18000}]


# --- apply_bookings: a `data` message from myweblog ---

def apply(env, *bookings, handler=None):
    run((handler or env.handler).apply_bookings(tuple(bookings)))


def linked(env, n="a", object_id=7):
    pid = env.adopt(n)
    env.registry.link(pid, object_id, True)
    return pid


def sets(env):
    return [c[2] for c in env.rpc.calls]


def test_apply_bookings_strips_names_and_announces_first_known_without_change_rule(env):
    from motorvarmare.contracts import MwBooking
    seen = []
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=0.05,
                             bookings_known=lambda: seen.append("known"))
    pid = linked(env)
    running = MwBooking(5, 7, dep(env, hours=2), "Test Pilot", "Rental")
    apply(env, running, handler=handler)
    assert env.registry.bookings == (MwBooking(5, 7, running.start_at, None, None),)
    assert seen == ["known"]
    assert env.rpc.calls == []  # a window already running is the guard's business
    assert env.registry.plugs[pid].confirmed == set()
    apply(env, running, handler=handler)
    assert seen == ["known"]  # only the unknown to known step is announced


def test_data_cancel_running_window_switches_off(env):
    pid = linked(env)
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    apply(env)
    assert sets(env) == [{"id": 0, "on": False}]
    assert env.status(pid).output is False


def test_data_move_running_booking_later_extends(env):
    pid = linked(env)
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    apply(env, mw(env, 5, 7, hours=4))
    assert sets(env) == [{"id": 0, "on": True, "toggle_after": 5 * 3600}]
    assert env.registry.plugs[pid].confirmed == {dep(env, hours=-1)}


def test_data_move_running_booking_earlier_sends_nothing(env):
    linked(env)
    env.registry.bookings = (mw(env, 5, 7, hours=4),)
    apply(env, mw(env, 5, 7, hours=2))
    assert env.rpc.calls == []


def test_data_new_booking_less_than_5h_ahead_switches_on(env):
    pid = linked(env)
    env.registry.bookings = ()
    apply(env, mw(env, 5, 7, hours=3))
    assert sets(env) == [{"id": 0, "on": True, "toggle_after": 4 * 3600}]
    assert env.registry.plugs[pid].confirmed == {dep(env, hours=-2)}
    assert env.status(pid).output is True


def test_data_new_booking_timer_late_enough_sends_nothing(env):
    linked(env)
    env.registry.bookings = (mw(env, 5, 7, hours=4),)  # runs to +5 h
    apply(env, mw(env, 5, 7, hours=4), mw(env, 6, 7, hours=3))  # the new one ends at +4 h
    assert env.rpc.calls == []


def test_data_unchanged_departures_send_nothing(env):
    linked(env)
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    apply(env, mw(env, 5, 7, hours=2), mw(env, 6, 8, hours=2))  # another aircraft's booking
    assert env.rpc.calls == []


def test_booking_aging_out_is_not_a_cancellation(env):
    linked(env)
    env.registry.bookings = (mw(env, 5, 7, minutes=-59),)  # its window ends at +1 min
    env.clock.advance(120)  # the window is over; the data message no longer has the booking
    apply(env)
    assert env.rpc.calls == []


def test_data_change_marks_all_changed_plugs_before_rpc(env):
    a, b = linked(env, "a"), linked(env, "b")
    env.registry.bookings = (mw(env, 5, 7, hours=2),)
    seen = []

    async def main():
        env.rpc.gate = asyncio.Event()
        task = asyncio.create_task(env.handler.apply_bookings(()))
        await asyncio.sleep(0.01)
        seen.extend(env.handler.booking_in_progress(p) for p in (a, b))
        assert len(env.rpc.calls) == 2  # both plugs are switched at once, so one timeout bounds it
        env.rpc.gate.set()
        await task

    run(main())
    assert seen == [True, True]
    assert len(env.rpc.calls) == 2
    assert not env.handler.booking_in_progress(a) and not env.handler.booking_in_progress(b)


def test_data_change_sends_nothing_to_a_plug_removed_meanwhile(env):
    pid = linked(env)
    plug = env.registry.plugs.pop(pid)
    run(env.handler._apply_data_change(plug, []))
    assert env.rpc.calls == []


def test_data_change_unreachable_plug_sends_nothing_but_still_books(env):
    booked = []
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=0.05,
                             booked=lambda p: booked.append(p.config.id))
    pid = linked(env)
    env.registry.bookings = ()
    env.registry.plugs[pid].on_online(False)
    apply(env, mw(env, 5, 7, hours=2), handler=handler)
    assert env.rpc.calls == []
    assert env.registry.plugs[pid].confirmed == set()
    assert booked == [pid]


def test_data_change_failed_switch_confirms_nothing_and_clears_marks(env, caplog):
    pid = linked(env)
    env.registry.bookings = ()
    env.rpc.error = RpcFailed("boom")
    apply(env, mw(env, 5, 7, hours=2))
    assert env.registry.plugs[pid].confirmed == set()
    assert not env.handler.booking_in_progress(pid)
    assert "Test Pilot" not in caplog.text
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_data_change_waits_for_book(env):
    pid = linked(env)
    env.registry.bookings = ()
    handler = CommandHandler(env.registry, env.rpc, env.clock, env.publish, rpc_timeout=5)

    async def main():
        env.rpc.gate = asyncio.Event()
        b = asyncio.create_task(handler.handle(
            env.cmd("book", "b1", plug=pid, departure_at=dep(env, hours=2))))
        await asyncio.sleep(0.01)
        d = asyncio.create_task(handler.apply_bookings((mw(env, 5, 7, hours=2),)))
        await asyncio.sleep(0.01)
        assert len(env.rpc.calls) == 1 and not d.done()
        env.rpc.gate.set()
        await asyncio.gather(b, d)

    run(main())
    # `old` includes the new manual booking, so the equal MyWeblog window adds nothing
    assert len(env.rpc.calls) == 1
