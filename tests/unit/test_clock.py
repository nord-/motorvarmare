from datetime import timedelta

from helpers import FakeClock


def test_fake_clock_advance_moves_both(clock):
    mono, wall = clock.monotonic(), clock.now()
    clock.advance(5)
    assert clock.monotonic() == mono + 5
    assert clock.now() == wall + timedelta(seconds=5)


def test_jump_wall_moves_only_wall():
    clock = FakeClock()
    mono, wall = clock.monotonic(), clock.now()
    clock.jump_wall(3600)
    assert clock.monotonic() == mono
    assert clock.now() == wall + timedelta(hours=1)
