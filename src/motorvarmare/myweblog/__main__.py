"""Entry point for motorvarmare-myweblog: reads settings and runs the service."""

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Callable

from motorvarmare.clock import SystemClock
from motorvarmare.mqtt import MqttClient, Will
from motorvarmare.myweblog.client import MyweblogClient
from motorvarmare.myweblog.service import MyweblogService
from motorvarmare.settings import MyweblogSettings, SettingsError


def _mqtt_factory(settings: MyweblogSettings):
    def factory(client_id: str, will: Will | None,
                on_connect: Callable[[], None]) -> MqttClient:
        client = MqttClient(settings.mqtt_host, settings.mqtt_port, settings.mqtt_user,
                            settings.mqtt_password, client_id, asyncio.get_running_loop(),
                            will=will)
        client.on_connect = on_connect
        return client

    return factory


async def _run(service: MyweblogService) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, service.request_stop)
    await service.run()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = MyweblogSettings.from_env(os.environ)
    except SettingsError as e:
        print(f"motorvarmare-myweblog: {e}", file=sys.stderr)
        return 1
    client = MyweblogClient(settings.base_url, settings.client_id, settings.api_key)
    service = MyweblogService(SystemClock(), _mqtt_factory(settings), client.fetch)
    asyncio.run(_run(service))
    return 0


if __name__ == "__main__":
    sys.exit(main())
