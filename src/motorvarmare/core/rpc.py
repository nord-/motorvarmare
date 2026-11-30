"""Asynchronous Shelly RPC over MQTT on top of `RpcCorrelator`."""

import asyncio
import logging
from collections.abc import Callable

from motorvarmare.core.commands import RpcFailed, RpcTimeout
from motorvarmare.core.shelly import RpcCorrelator, RpcResponse

log = logging.getLogger(__name__)

RPC_TIMEOUT = 5.0

Publish = Callable[[str, bytes], bool]


class RpcClient:
    """Sends calls to `<prefix>/rpc` and waits for the reply on `motorvarmare-core/rpc`.

    Satisfies `RpcCaller` in `commands.py`.
    """

    def __init__(self, correlator: RpcCorrelator, publish: Publish,
                 timeout: float = RPC_TIMEOUT):
        self._correlator = correlator
        self._publish = publish
        self._timeout = timeout
        self._waiting: dict[int, asyncio.Future[RpcResponse]] = {}

    async def call(self, prefix: str, method: str, params: dict | None,
                   expected_src: str | None) -> dict:
        """The `result` from the plug. Raises `RpcTimeout` or `RpcFailed`."""
        topic, payload, rid = self._correlator.request(prefix, method, params, expected_src)
        future = asyncio.get_running_loop().create_future()
        self._waiting[rid] = future
        try:
            if not self._publish(topic, payload):
                # Disconnected: the call is not queued, so it cannot reach the plug later.
                raise RpcTimeout(f"{method} to {prefix}: MQTT is disconnected")
            response = await asyncio.wait_for(future, self._timeout)
        except TimeoutError as e:
            raise RpcTimeout(f"{method} to {prefix}") from e
        finally:
            # Also on cancellation: otherwise the correlator's list of pending calls grows.
            self._waiting.pop(rid, None)
            self._correlator.cancel(rid)
        if response.error is not None:
            message = response.error.get("message")
            raise RpcFailed(message if isinstance(message, str) else str(response.error))
        return response.result or {}

    def send(self, prefix: str, method: str, params: dict | None = None) -> None:
        """A call without waiting for a reply (e.g. `Shelly.Reboot`, which replies `result: null`)."""
        topic, payload, rid = self._correlator.request(prefix, method, params, None)
        self._correlator.cancel(rid)
        self._publish(topic, payload)

    def on_message(self, payload: bytes) -> None:
        try:
            response = self._correlator.match(payload)
        except Exception:  # e.g. RecursionError from deeply nested JSON
            log.warning("Invalid RPC reply ignored")
            return
        if response is None:
            return
        future = self._waiting.get(response.id)
        if future is not None and not future.done():
            future.set_result(response)
