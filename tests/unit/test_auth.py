import asyncio
import hashlib
import hmac
import subprocess
import sys
import threading
import time

import argon2
import pytest

from motorvarmare.web import auth


def test_hash_uses_params():
    h = auth.hash_password("pw")
    assert h.startswith("$argon2id$v=19$m=19456,t=2,p=1$")


def test_verify_true_false():
    checker = auth.PasswordChecker(auth.hash_password("rätt"))
    assert asyncio.run(checker.verify("rätt")) is True
    assert asyncio.run(checker.verify("fel")) is False


def test_verify_serialized(monkeypatch):
    checker = auth.PasswordChecker(auth.hash_password("pw"))
    state = {"now": 0, "max": 0}
    guard = threading.Lock()

    class SlowHasher:
        def verify(self, hash, pw):
            with guard:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.05)
            with guard:
                state["now"] -= 1
            return True

    monkeypatch.setattr(checker, "_hasher", SlowHasher())

    async def run():
        return await asyncio.gather(*(checker.verify("pw") for _ in range(6)))

    assert asyncio.run(run()) == [True] * 6
    assert state["max"] == 1


def test_verify_parallel_without_lock_would_overlap(monkeypatch):
    """Checks that the instrumentation in test_verify_serialized can fail."""
    state = {"now": 0, "max": 0}
    guard = threading.Lock()

    def unlocked():
        with guard:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with guard:
            state["now"] -= 1

    async def run():
        await asyncio.gather(*(asyncio.to_thread(unlocked) for _ in range(6)))

    asyncio.run(run())
    assert state["max"] > 1


@pytest.mark.parametrize(
    "bad",
    ["", "inte-en-hash", "$argon2i$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$aGFzaA", "$2b$12$abc"],
)
def test_invalid_hash_rejected_at_construction(bad):
    with pytest.raises(ValueError):
        auth.PasswordChecker(bad)


def test_fingerprint_is_16_hex_and_not_hash():
    h = auth.hash_password("admin")
    fp = auth.session_fingerprint(h, "secret")
    assert len(fp) == 16
    int(fp, 16)
    assert fp == hmac.new(b"secret", h.encode(), hashlib.sha256).hexdigest()[:16]
    assert fp not in h and h not in fp


def test_fingerprint_changes_with_hash():
    a = auth.session_fingerprint(auth.hash_password("a"), "secret")
    b = auth.session_fingerprint(auth.hash_password("b"), "secret")
    assert a != b


def test_origin_ok_matches_host():
    assert auth.origin_ok({"origin": "https://x.ts.net", "host": "x.ts.net"})
    assert auth.origin_ok({"origin": "http://localhost:8080", "host": "localhost:8080"})
    assert not auth.origin_ok({"origin": "https://evil.example", "host": "x.ts.net"})
    assert not auth.origin_ok({"origin": "https://X.ts.net", "host": "x.ts.net"})
    assert not auth.origin_ok({"origin": "null", "host": "x.ts.net"})


def test_origin_missing_false():
    assert not auth.origin_ok({"host": "x.ts.net"})
    assert not auth.origin_ok({"origin": "https://x.ts.net"})
    assert not auth.origin_ok({})


def _run_cli(data: str) -> str:
    r = subprocess.run(
        [sys.executable, "-m", "motorvarmare.web.auth", "hash"],
        input=data, capture_output=True, text=True, check=True,
    )
    return r.stdout


def test_cli_hash_from_stdin():
    out = _run_cli("pw\n")
    assert out.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert out.endswith("\n") and out.count("\n") == 1
    argon2.PasswordHasher().verify(out.strip(), "pw")


def test_cli_strips_crlf():
    out = _run_cli("pw\r\n")
    argon2.PasswordHasher().verify(out.strip(), "pw")
