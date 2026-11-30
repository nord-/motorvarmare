"""Entry point for motorvarmare-web: reads settings and runs uvicorn."""

import logging
import os
import sys

import uvicorn

from motorvarmare.clock import SystemClock
from motorvarmare.settings import SettingsError, WebSettings
from motorvarmare.web.app import create_app
from motorvarmare.web.auth import PasswordChecker
from motorvarmare.web.bus import WebBus
from motorvarmare.web.ratelimit import RateLimiter


def _checker(credential: str, hash: str) -> PasswordChecker:
    try:
        return PasswordChecker(hash)
    except ValueError as e:
        raise SettingsError(f"Credential {credential}: {e}") from e


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = WebSettings.from_env(os.environ)
        widget_checker = _checker("widget-password-hash", settings.widget_password_hash)
        admin_checker = _checker("admin-password-hash", settings.admin_password_hash)
    except SettingsError as e:
        print(f"motorvarmare-web: {e}", file=sys.stderr)
        return 1
    clock = SystemClock()
    app = create_app(settings, WebBus(settings, clock), RateLimiter(clock),
                     widget_checker, admin_checker, clock)
    uvicorn.run(app, host=settings.host, port=settings.port, proxy_headers=True,
                access_log=False, limit_concurrency=50)
    return 0


if __name__ == "__main__":
    sys.exit(main())
