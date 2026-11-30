"""Shelly Gen2+/Gen3 over MQTT: build RPC calls and parse replies and status.

Pure logic without I/O. Parsing tolerates missing and malformed fields and raises
only `ShellyError`, so that `core` can ignore junk from the broker.
"""

import json
import math
import random
from dataclasses import dataclass
from typing import Any

_ID_MAX = 2**31 - 1
_SUFFIXES = ("online", "status/switch:0", "events/rpc")
_OWN_PREFIX = "motorvarmare"


class ShellyError(ValueError):
    """A Shelly message that cannot be parsed."""


@dataclass(frozen=True)
class SwitchStatus:
    output: bool
    apower: float | None
    timer_started_at: float | None
    timer_duration: float | None


@dataclass(frozen=True)
class DeviceStatus:
    switch: SwitchStatus | None
    rssi: int | None
    unixtime: int | None


@dataclass(frozen=True)
class SwitchConfig:
    auto_off: bool
    auto_off_delay: float


@dataclass(frozen=True)
class DeviceInfo:
    id: str
    model: str
    ver: str


@dataclass(frozen=True)
class RpcResponse:
    id: int
    src: str
    result: dict | None
    error: dict | None


def _number(value: Any) -> float | None:
    """A finite number, or None. bool is not accepted (True is an int in Python)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return float(value)


def _integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _require_dict(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise ShellyError(f"{what} is not an object")
    return value


def parse_switch_status(d: dict) -> SwitchStatus:
    d = _require_dict(d, "switch status")
    output = d.get("output")
    if not isinstance(output, bool):
        raise ShellyError("switch status lacks output")
    return SwitchStatus(
        output=output,
        apower=_number(d.get("apower")),
        timer_started_at=_number(d.get("timer_started_at")),
        timer_duration=_number(d.get("timer_duration")),
    )


def parse_get_status(result: dict) -> DeviceStatus:
    result = _require_dict(result, "Shelly.GetStatus")
    raw_switch = result.get("switch:0")
    switch = None if raw_switch is None else parse_switch_status(raw_switch)
    wifi = result.get("wifi")
    sys_ = result.get("sys")
    return DeviceStatus(
        switch=switch,
        rssi=_integer(wifi.get("rssi")) if isinstance(wifi, dict) else None,
        unixtime=_integer(sys_.get("unixtime")) if isinstance(sys_, dict) else None,
    )


def parse_switch_config(result: dict) -> SwitchConfig:
    result = _require_dict(result, "Switch.GetConfig")
    auto_off = result.get("auto_off")
    delay = _number(result.get("auto_off_delay"))
    if not isinstance(auto_off, bool) or delay is None:
        raise ShellyError("Switch.GetConfig lacks auto_off or auto_off_delay")
    return SwitchConfig(auto_off=auto_off, auto_off_delay=delay)


def parse_device_info(result: dict) -> DeviceInfo:
    result = _require_dict(result, "Shelly.GetDeviceInfo")
    values = []
    for key in ("id", "model", "ver"):
        value = result.get(key)
        if not isinstance(value, str) or not value:
            raise ShellyError(f"Shelly.GetDeviceInfo lacks {key}")
        values.append(value)
    return DeviceInfo(*values)


def parse_online(payload: bytes) -> bool | None:
    if payload == b"true":
        return True
    if payload == b"false":
        return False
    return None


def is_switch_config_changed(frame: Any) -> bool:
    """True for a `NotifyEvent` that reports changed configuration of `switch:0`."""
    if not isinstance(frame, dict) or frame.get("method") != "NotifyEvent":
        return False
    params = frame.get("params")
    events = params.get("events") if isinstance(params, dict) else None
    if not isinstance(events, list):
        return False
    return any(isinstance(e, dict) and e.get("component") == "switch:0"
               and e.get("event") == "config_changed" for e in events)


def split_plug_topic(topic: str) -> tuple[str, str] | None:
    """Gives (prefix, suffix) for `<prefix>/online`, `<prefix>/status/switch:0`
    and `<prefix>/events/rpc`."""
    for suffix in _SUFFIXES:
        tail = "/" + suffix
        if topic.endswith(tail):
            prefix = topic[: -len(tail)]
            if not prefix or "/" in prefix or prefix.startswith(_OWN_PREFIX):
                return None
            return prefix, suffix
    return None


class RpcCorrelator:
    """Builds RPC calls and matches replies against pending ids."""

    def __init__(self, src: str, rng: random.Random):
        self._src = src
        self._next = rng.randrange(1, 2**31)
        self._pending: dict[int, str | None] = {}

    def _take_id(self) -> int:
        while True:
            rid = self._next
            self._next = 1 if rid >= _ID_MAX else rid + 1
            if rid not in self._pending:
                return rid

    def request(self, prefix: str, method: str, params: dict | None,
                expected_src: str | None) -> tuple[str, bytes, int]:
        rid = self._take_id()
        frame: dict[str, Any] = {"id": rid, "src": self._src, "method": method}
        if params:
            frame["params"] = params
        self._pending[rid] = expected_src
        return f"{prefix}/rpc", json.dumps(frame, separators=(",", ":")).encode(), rid

    def match(self, payload: bytes) -> RpcResponse | None:
        try:
            frame = json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(frame, dict):
            return None
        rid = _integer(frame.get("id"))
        if rid is None or rid not in self._pending:
            return None
        result, error = frame.get("result"), frame.get("error")
        if isinstance(result, dict):
            error = None
        elif isinstance(error, dict):
            result = None
        else:
            return None
        src = frame.get("src")
        expected = self._pending[rid]
        if expected is not None and src != expected:
            return None
        del self._pending[rid]
        return RpcResponse(id=rid, src=src if isinstance(src, str) else "",
                           result=result, error=error)

    def cancel(self, id: int) -> None:
        self._pending.pop(id, None)
