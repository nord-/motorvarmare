"""Limiter for password attempts (widget and admin login). Pure logic, no I/O."""

import ipaddress

from motorvarmare.clock import Clock


def client_key(host: str) -> str:
    """IPv4 as is, IPv6 as its /64 network. Anything else is returned unchanged."""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


class RateLimiter:
    def __init__(self, clock: Clock, per_key: int = 5, window: float = 60.0,
                 global_limit: int = 30, global_delay: float = 2.0):
        self._clock = clock
        self._per_key = per_key
        self._window = window
        self._global_limit = global_limit
        self._global_delay = global_delay
        self._failures: dict[str, list[float]] = {}   # shared by all buckets
        self._global: dict[str, list[float]] = {}     # separate per bucket
        self._in_flight: set[str] = set()
        self._last_log: dict[str, float] = {}

    def _recent(self, stamps: list[float], now: float) -> list[float]:
        cutoff = now - self._window
        return [t for t in stamps if t > cutoff]

    def _prune(self, now: float) -> None:
        for store in (self._failures, self._global):
            for name in list(store):
                recent = self._recent(store[name], now)
                if recent:
                    store[name] = recent
                else:
                    del store[name]
        for key, last in list(self._last_log.items()):
            if now - last >= self._window:
                del self._last_log[key]

    def begin(self, bucket: str, key: str) -> float | None:
        """None means 429. Otherwise the delay in seconds (0 or global_delay)."""
        now = self._clock.monotonic()
        self._prune(now)
        if key in self._in_flight or len(self._failures.get(key, ())) >= self._per_key:
            return None
        self._in_flight.add(key)
        if len(self._global.get(bucket, ())) > self._global_limit:
            return self._global_delay
        return 0

    def end(self, bucket: str, key: str, failed: bool) -> None:
        self._in_flight.discard(key)
        if failed:
            now = self._clock.monotonic()
            self._failures.setdefault(key, []).append(now)
            self._global.setdefault(bucket, []).append(now)

    def should_log(self, key: str) -> bool:
        """At most one log line per key and window."""
        now = self._clock.monotonic()
        self._prune(now)
        if key in self._last_log:
            return False
        self._last_log[key] = now
        return True
