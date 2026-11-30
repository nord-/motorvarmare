from helpers import FakeClock
from motorvarmare.web.ratelimit import RateLimiter, client_key


def attempt(rl, bucket, key, failed=True):
    delay = rl.begin(bucket, key)
    if delay is not None:
        rl.end(bucket, key, failed)
    return delay


def test_ipv6_grouped_by_64():
    assert client_key("1.2.3.4") == "1.2.3.4"
    assert client_key("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == "2001:db8:1:2::/64"
    assert client_key("2001:db8:1:2::1") == client_key("2001:db8:1:2:ffff::2")
    assert client_key("2001:db8:1:3::1") != client_key("2001:db8:1:2::1")
    assert client_key("::ffff:1.2.3.4") == "1.2.3.4"
    assert client_key("testclient") == "testclient"


def test_five_failures_blocks_sixth(clock):
    rl = RateLimiter(clock)
    for _ in range(5):
        assert attempt(rl, "widget", "1.2.3.4") == 0
    assert rl.begin("widget", "1.2.3.4") is None
    assert rl.begin("login", "1.2.3.4") is None  # the counter is shared by the buckets


def test_window_slides(clock):
    rl = RateLimiter(clock)
    for _ in range(4):
        attempt(rl, "widget", "k")
        clock.advance(10)
    attempt(rl, "widget", "k")  # 5th at t=40
    assert rl.begin("widget", "k") is None
    clock.advance(20.5)  # t=60.5: the first (t=0) has left the window
    assert rl.begin("widget", "k") == 0
    rl.end("widget", "k", False)


def test_one_in_flight_per_key(clock):
    rl = RateLimiter(clock)
    assert rl.begin("widget", "k") == 0
    assert rl.begin("widget", "k") is None
    assert rl.begin("login", "k") is None


def test_end_releases_in_flight(clock):
    rl = RateLimiter(clock)
    assert rl.begin("widget", "k") == 0
    rl.end("widget", "k", False)
    assert rl.begin("widget", "k") == 0
    rl.end("widget", "k", False)
    assert rl._failures == {}  # successful attempts are not counted


def test_other_key_unaffected(clock):
    rl = RateLimiter(clock)
    for _ in range(5):
        attempt(rl, "widget", "a")
    assert rl.begin("widget", "a") is None
    assert rl.begin("widget", "b") == 0


def test_global_widget_delay_not_block(clock):
    rl = RateLimiter(clock)
    for i in range(30):
        attempt(rl, "widget", f"k{i}")
    assert attempt(rl, "widget", "fresh", failed=False) == 0  # exactly 30: no delay
    attempt(rl, "widget", "k30")  # the 31st failure
    assert rl.begin("widget", "fresh2") == 2.0
    rl.end("widget", "fresh2", False)
    clock.advance(61)
    assert rl.begin("widget", "fresh3") == 0


def test_global_buckets_separate(clock):
    rl = RateLimiter(clock)
    for i in range(31):
        attempt(rl, "widget", f"k{i}")
    assert rl.begin("login", "admin-ip") == 0
    rl.end("login", "admin-ip", False)
    assert rl.begin("widget", "other") == 2.0


def test_log_throttled_per_key(clock):
    rl = RateLimiter(clock)
    assert rl.should_log("a") is True
    assert rl.should_log("a") is False
    assert rl.should_log("b") is True
    clock.advance(59)
    assert rl.should_log("a") is False
    clock.advance(1.5)
    assert rl.should_log("a") is True


def test_state_is_pruned(clock):
    rl = RateLimiter(clock)
    for i in range(10):
        attempt(rl, "widget", f"k{i}")
        rl.should_log(f"k{i}")
    clock.advance(120)
    rl.begin("widget", "x")
    rl.end("widget", "x", False)
    rl.should_log("y")
    assert rl._failures == {}
    assert rl._global == {}
    assert set(rl._last_log) == {"y"}
