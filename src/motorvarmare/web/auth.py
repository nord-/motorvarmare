"""Password check (argon2), session fingerprint and Origin check."""

import asyncio
import getpass
import hashlib
import hmac
import sys
import threading
from collections.abc import Mapping
from urllib.parse import urlsplit

import argon2
from argon2.exceptions import VerifyMismatchError

HASH_PARAMS = {"time_cost": 2, "memory_cost": 19456, "parallelism": 1}

# Module-wide: at most one argon2 check runs in the process, regardless of loop.
# Each check takes 19 MiB, and memory is scarce on the Pi.
_VERIFY_LOCK = threading.Lock()


def hash_password(pw: str) -> str:
    return argon2.PasswordHasher(**HASH_PARAMS).hash(pw)


class PasswordChecker:
    def __init__(self, hash: str):
        try:
            params = argon2.extract_parameters(hash)
        except argon2.exceptions.InvalidHash as e:
            raise ValueError(f"Invalid password hash: {e}") from e
        if params.type != argon2.Type.ID:
            raise ValueError("The password hash must be argon2id")
        self._hash = hash
        self._hasher = argon2.PasswordHasher(**HASH_PARAMS)

    def _verify_blocking(self, pw: str) -> bool:
        with _VERIFY_LOCK:
            try:
                return bool(self._hasher.verify(self._hash, pw))
            except VerifyMismatchError:
                return False

    async def verify(self, pw: str) -> bool:
        return await asyncio.to_thread(self._verify_blocking, pw)


def session_fingerprint(admin_hash: str, secret: str) -> str:
    mac = hmac.new(secret.encode(), admin_hash.encode(), hashlib.sha256)
    return mac.hexdigest()[:16]


def origin_ok(headers: Mapping[str, str]) -> bool:
    origin = headers.get("origin")
    host = headers.get("host")
    if not origin or not host:
        return False
    return urlsplit(origin).netloc == host


def _read_password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        if getpass.getpass("Repeat the password: ") != first:
            raise SystemExit("The passwords do not match")
        return first
    return sys.stdin.read().removesuffix("\n").removesuffix("\r")


def main(argv: list[str]) -> int:
    if argv != ["hash"]:
        print("Usage: python3 -m motorvarmare.web.auth hash", file=sys.stderr)
        return 2
    print(hash_password(_read_password()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
