"""Entry point for motorvarmare-core: reads settings and runs the service."""

import asyncio
import logging
import os
import random
import signal
import sys
from collections.abc import Callable

from motorvarmare.clock import SystemClock
from motorvarmare.core.config_store import ConfigError
from motorvarmare.core.service import CoreService
from motorvarmare.mqtt import MqttClient, Will
from motorvarmare.settings import CoreSettings, SettingsError


def _mqtt_factory(settings: CoreSettings):
    def factory(client_id: str, will: Will | None,
                on_connect: Callable[[], None]) -> MqttClient:
        client = MqttClient(settings.mqtt_host, settings.mqtt_port, settings.mqtt_user,
                            settings.mqtt_password, client_id, asyncio.get_running_loop(),
                            will=will)
        client.on_connect = on_connect
        return client

    return factory


async def _run(service: CoreService) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, service.request_stop)
    await service.run()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = CoreSettings.from_env(os.environ)
        service = CoreService(settings, SystemClock(), _mqtt_factory(settings),
                              random.SystemRandom())
    except (SettingsError, ConfigError) as e:
        print(f"motorvarmare-core: {e}", file=sys.stderr)
        return 1
    asyncio.run(_run(service))
    return 0


if __name__ == "__main__":
    sys.exit(main())
