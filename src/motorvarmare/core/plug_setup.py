"""Desired configuration for adopted Shelly plugs.

Pure logic without I/O: compares the reply from `Shelly.GetConfig` with the
desired configuration and returns only the `SetConfig` calls that are needed.
`MQTT.SetConfig` never touches server, user, password, client id, topic prefix
or WiFi credentials, because a mistake there can make the plug unreachable.
"""

from typing import Any

from motorvarmare.booking import RpcCall
from motorvarmare.core.shelly import ShellyError


TIME_ZONE = "Europe/Stockholm"


def _section(config: dict, key: str) -> dict | None:
    value = config.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ShellyError(f"Shelly.GetConfig: {key} is not an object")
    return value


def _differs(actual: Any, wanted: Any) -> bool:
    if isinstance(wanted, bool) or isinstance(actual, bool):
        return actual is not wanted
    return actual != wanted


def _deviating(section: dict, wanted: dict) -> dict:
    return {k: v for k, v in wanted.items() if _differs(section.get(k), v)}


def _number(seconds: float) -> int | float:
    return int(seconds) if float(seconds).is_integer() else seconds


def desired_calls(config: dict, name: str, auto_off_seconds: float) -> list[RpcCall]:
    """The calls required for `config` (the result from `Shelly.GetConfig`) to
    match the desired configuration. Missing components are skipped."""
    if not isinstance(config, dict):
        raise ShellyError("Shelly.GetConfig is not an object")
    calls: list[RpcCall] = []

    mqtt = _section(config, "mqtt")
    if mqtt is not None:
        diff = _deviating(mqtt, {"status_ntf": True, "rpc_ntf": True})
        if diff:
            calls.append(RpcCall("MQTT.SetConfig", {"config": diff}))

    switch = _section(config, "switch:0")
    if switch is not None:
        diff = _deviating(switch, {"auto_on": False, "auto_off": True,
                                   "auto_off_delay": _number(auto_off_seconds),
                                   "initial_state": "restore_last"})
        if diff:
            calls.append(RpcCall("Switch.SetConfig", {"id": 0, "config": diff}))

    cloud = _section(config, "cloud")
    if cloud is not None and _deviating(cloud, {"enable": False}):
        calls.append(RpcCall("Cloud.SetConfig", {"config": {"enable": False}}))

    ble = _section(config, "ble")
    if ble is not None:
        if "enable" in ble:
            if _deviating(ble, {"enable": False}):
                calls.append(RpcCall("BLE.SetConfig", {"config": {"enable": False}}))
        else:
            # Outdoor Plug S Gen3 has no top-level `enable`, only `rpc.enable`.
            # Comparing a missing key would resend the call at every check.
            rpc = _section(ble, "rpc")
            if rpc is not None and _deviating(rpc, {"enable": False}):
                calls.append(RpcCall("BLE.SetConfig", {"config": {"rpc": {"enable": False}}}))

    wifi = _section(config, "wifi")
    if wifi is not None:
        ap = _section(wifi, "ap")
        if ap is not None and _deviating(ap, {"enable": False}):
            calls.append(RpcCall("WiFi.SetConfig", {"config": {"ap": {"enable": False}}}))

    sys_ = _section(config, "sys")
    if sys_ is not None:
        wanted: dict = {}
        device = _section(sys_, "device")
        if device is not None and device.get("name") != name:
            wanted["device"] = {"name": name}
        location = _section(sys_, "location") or {}
        if location.get("tz") != TIME_ZONE:
            wanted["location"] = {"tz": TIME_ZONE}
        if wanted:
            calls.append(RpcCall("Sys.SetConfig", {"config": wanted}))

    return calls


def needs_reboot(result: dict) -> bool:
    """True when a `SetConfig` reply requires the plug to restart."""
    return isinstance(result, dict) and result.get("restart_required") is True
