#!/usr/bin/env python3
"""Shelly simulator for integration tests and smoke tests.

Simulates a Shelly Outdoor Plug S Gen3 over MQTT with the same topics, payloads,
retain and LWT as the recorded traffic in `tests/fixtures/shelly/`:

- `<prefix>/online`: `true` retained on connect, `false` retained as LWT.
- `<prefix>/status/switch:0`: full status on change and periodically,
  only when `mqtt.status_ntf` is on (like the real plug).
- `<prefix>/events/rpc`: `NotifyStatus` with deltas on change.
- RPC on `<prefix>/rpc`, replies on `<src>/rpc` with `src` = device id.

Modes (HTTP control on 127.0.0.1, or `set-mode`):
  normal        like a real plug
  zero_power    0 W even when the plug is on
  auto_off_off  `auto_off` false, even after every `Switch.SetConfig`
  silent        connected but does not reply and publishes nothing
  offline       `online` = false and disconnected

Uses only the standard library and paho-mqtt.
"""

import argparse
import copy
import json
import logging
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import paho.mqtt.client as mqtt

log = logging.getLogger("shelly_sim")

MODES = ("normal", "zero_power", "auto_off_off", "silent", "offline")
MODEL = "S3PL-20112EU"
FW_ID = "20261109-150307/2.2.0-g7968dca"
VER = "2.2.0"
ON_WATTS = 512.3
VOLTAGE = 231.6
STATUS_INTERVAL = 60.0
QOS = 1
TZ = ZoneInfo("Europe/Stockholm")
FACTORY_JOB = {"id": 1, "enable": True, "timespec": "0 0 0 * * 0,1,2,3,4,5,6",
               "calls": [{"method": "Shelly.Update", "params": {"stage": "stable"},
                          "origin": "shelly_service"}]}


def read_env_file(path: str) -> dict[str, str]:
    env = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                env[key] = value
    return env


def _merge(target: dict, changes: dict) -> None:
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _dumps(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


class SimPlug:
    def __init__(self, n: int, base: str, host: str, port: int, password: str,
                 auto_off_seconds: float | None, lock: threading.RLock):
        self.device_id = f"{base}-{n:04d}"
        # Plug 4 has a topic prefix that differs from the device id, as in reality.
        self.prefix = f"{base}-flyg-{n:04d}" if n == 4 else self.device_id
        self.mac = f"E4B063{n:06X}"
        self._host = host
        self._port = port
        self._password = password
        self._auto_off_seconds = auto_off_seconds
        self._lock = lock
        self._client: mqtt.Client | None = None
        self._booted = time.time()
        self._timer_gen = 0
        self._next_status = 0.0
        self.mode = "normal"
        self.connected = False
        self.connects = 0
        self.output = False
        self.source = "init"
        self.timer_started_at: float | None = None
        self.timer_duration: float | None = None
        self.timer_type: str | None = None
        self.jobs: list[dict] = [copy.deepcopy(FACTORY_JOB)]
        self._job_created: dict[int, datetime] = {}
        self._schedule_rev = 0
        self._last_fire: datetime | None = None
        # Near-factory configuration that deviates from what `core` wants.
        self.config = {
            "ble": {"enable": True, "rpc": {"enable": True}},
            "cloud": {"enable": True, "server": "shelly-103-eu.shelly.cloud:6022/jrpc"},
            "mqtt": {"enable": True, "server": f"{host}:{port}", "client_id": self.device_id,
                     "user": "shelly", "topic_prefix": self.prefix, "rpc_ntf": False,
                     "status_ntf": False, "use_client_cert": False, "enable_rpc": True,
                     "enable_control": True},
            "switch:0": {"id": 0, "name": None, "initial_state": "off",
                         "auto_on": False, "auto_on_delay": 60.0, "auto_off": True,
                         "auto_off_delay": 3600.0, "power_restore_delay_enable": False,
                         "power_restore_delay": 60.0, "power_limit": 2500,
                         "voltage_limit": 280, "autorecover_voltage_errors": False,
                         "current_limit": 12.0, "reverse": False,
                         "counts": {"enable": True, "power_thr": 100}},
            "sys": {"device": {"name": None, "mac": self.mac, "fw_id": FW_ID,
                               "discoverable": True},
                    "location": {"tz": None}},
            "wifi": {"ap": {"ssid": f"ShellyOutdoorSG3-{self.mac}", "is_open": False,
                            "enable": True},
                     "sta": {"ssid": "hangar-ssid", "is_open": False, "enable": True,
                             "ipv4mode": "dhcp"}},
        }

    # --- MQTT -----------------------------------------------------------------------

    def connect(self) -> None:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.device_id,
                             protocol=mqtt.MQTTv311, clean_session=True)
        client.username_pw_set("shelly", self._password)
        client.will_set(f"{self.prefix}/online", b"false", qos=QOS, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(1, 5)
        self._client = client
        client.connect_async(self._host, self._port)
        client.loop_start()

    def disconnect(self) -> None:
        """As when the plug loses power: `online` = false (like LWT), then disconnect."""
        client = self._client
        if client is None:
            return
        self._client = None
        if self.connected:
            info = client.publish(f"{self.prefix}/online", b"false", qos=QOS, retain=True)
            try:
                info.wait_for_publish(2)
            except (RuntimeError, ValueError):
                pass
        with self._lock:
            self.connected = False
        client.disconnect()
        client.loop_stop()

    def _publish(self, topic: str, payload: bytes, retain: bool = False) -> None:
        if self._client is not None and self.connected:
            self._client.publish(topic, payload, qos=QOS, retain=retain)

    def _on_connect(self, client, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            log.warning("%s: connection refused: %s", self.prefix, reason_code)
            return
        with self._lock:
            if client is not self._client:
                return
            self.connected = True
            self.connects += 1
            client.subscribe(f"{self.prefix}/rpc", QOS)
            self._publish(f"{self.prefix}/online", b"true", retain=True)
            if self._talks():
                self._publish_status()
        log.info("Simulated plug %s (%s) connected", self.prefix, self.device_id)

    def _on_disconnect(self, client, _userdata, _flags, _reason_code, _props) -> None:
        with self._lock:
            if client is self._client:
                self.connected = False

    def _on_message(self, client, _userdata, msg) -> None:
        try:
            frame = json.loads(msg.payload)
        except ValueError:
            return
        if not isinstance(frame, dict) or not isinstance(frame.get("src"), str):
            return
        with self._lock:
            if client is not self._client or self.mode == "silent":
                return
            reply = {"id": frame.get("id"), "src": self.device_id, "dst": frame["src"]}
            params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
            try:
                reply["result"] = self._rpc(str(frame.get("method")), params)
            except RpcError as e:
                reply["error"] = {"code": e.code, "message": e.message}
            self._publish(f"{frame['src']}/rpc", _dumps(reply))

    # --- status -----------------------------------------------------------------------

    def _talks(self) -> bool:
        return self.connected and self.mode not in ("silent", "offline")

    def _apower(self) -> float:
        return ON_WATTS if self.output and self.mode != "zero_power" else 0.0

    def switch_status(self) -> dict:
        now = time.time()
        minute_ts = int(now // 60 * 60)
        status = {"id": 0, "source": self.source, "tag": None, "output": self.output}
        if self.output and self.timer_started_at is not None:
            status.update({"timer_started_at": self.timer_started_at,
                           "timer_duration": self.timer_duration, "timer_type": self.timer_type})
        apower = self._apower()
        status.update({
            "apower": apower, "voltage": VOLTAGE, "freq": 50.0,
            "current": round(apower / VOLTAGE, 3),
            "aenergy": {"total": 6.0, "by_minute": [0.0, 0.0, 0.0], "minute_ts": minute_ts},
            "ret_aenergy": {"total": 0.0, "by_minute": [0.0, 0.0, 0.0], "minute_ts": minute_ts},
            "counts": {"on_time": 1740, "on_time_rst_ts": 0, "switch_on": 6,
                       "switch_on_rst_ts": 0, "on_above_thr": 0, "on_above_thr_rst_ts": 0},
            "temperature": {"tC": 40.4, "tF": 104.7},
        })
        return status

    def full_status(self) -> dict:
        now = time.time()
        return {
            "ble": {"addr": f"{self.mac.lower()},p"}, "bthome": {},
            "cloud": {"connected": False}, "knx": {},
            "matter": {"num_fabrics": 0, "commissionable": False},
            "mqtt": {"connected": True}, "plugs_ui": {},
            "switch:0": self.switch_status(),
            "sys": {"mac": self.mac, "restart_required": False,
                    "time": time.strftime("%H:%M", time.gmtime(now)), "unixtime": int(now),
                    "last_sync_ts": int(self._booted), "uptime": int(now - self._booted),
                    "ram_size": 272496, "ram_free": 142492, "ram_min_free": 115228,
                    "fs_size": 917504, "fs_free": 425984, "cfg_rev": 18, "kvs_rev": 0,
                    "schedule_rev": self._schedule_rev, "webhook_rev": 0, "btrelay_rev": 0, "bthc_rev": 0,
                    "available_updates": {}, "reset_reason": 3, "backup": {},
                    "default_config": {"exists": False}, "utc_offset": 0},
            "wifi": {"sta_ip": "192.0.2.10", "status": "got ip", "ssid": "hangar-ssid",
                     "channel": 6, "rssi": -61, "bssid": "02:00:00:00:00:01"},
            "ws": {"connected": False},
        }

    def device_info(self) -> dict:
        return {"name": self.config["sys"]["device"]["name"], "id": self.device_id,
                "mac": self.mac, "slot": 1, "model": MODEL, "gen": 3, "fw_id": FW_ID,
                "ver": VER, "app": "OutdoorPlugSG3", "auth_en": False, "auth_domain": None,
                "matter": False, "provision": "complete", "enhanced_security": False}

    def _publish_status(self) -> None:
        if self.config["mqtt"]["status_ntf"]:
            self._publish(f"{self.prefix}/status/switch:0", _dumps(self.switch_status()))
        self._next_status = time.monotonic() + STATUS_INTERVAL

    def _notify(self, delta: dict) -> None:
        if not self._talks():
            return
        event = {"src": self.device_id, "dst": f"{self.prefix}/events",
                 "method": "NotifyStatus",
                 "params": {"ts": round(time.time(), 2), "switch:0": delta}}
        self._publish(f"{self.prefix}/events/rpc", _dumps(event))
        self._publish_status()

    def tick(self) -> None:
        with self._lock:
            self.fire_due_jobs(datetime.now(TZ))
            if self._talks() and time.monotonic() >= self._next_status:
                self._publish_status()

    # --- output and timer ----------------------------------------------------------------

    def _auto_off_delay(self) -> float:
        if self._auto_off_seconds is not None:
            return float(self._auto_off_seconds)
        return float(self.config["switch:0"]["auto_off_delay"])

    def _set_output(self, on: bool, source: str, toggle_after: float | None = None) -> None:
        self.output = on
        self.source = source
        self._timer_gen += 1
        if on and (toggle_after is not None or self.config["switch:0"]["auto_off"]):
            # `Switch.Set on:true` on a plug that is already on restarts the timer (the recording).
            # `toggle_after` replaces the `auto_off` timer while it is active.
            delay = float(toggle_after) if toggle_after is not None else self._auto_off_delay()
            self.timer_type = "toggle_after" if toggle_after is not None else "auto_off"
            self.timer_started_at = round(time.time(), 2)
            self.timer_duration = delay
            timer = threading.Timer(delay, self._expire, args=(self._timer_gen,))
            timer.daemon = True
            timer.start()
        else:
            self.timer_type = None
            self.timer_started_at = None
            self.timer_duration = None
        self._notify({"output": on, "source": source, "timer_duration": self.timer_duration,
                      "timer_started_at": self.timer_started_at,
                      "timer_type": self.timer_type})

    def _expire(self, generation: int) -> None:
        with self._lock:
            if generation == self._timer_gen and self.output:
                self._set_output(False, "timer")

    # --- RPC ------------------------------------------------------------------------------

    def _rpc(self, method: str, params: dict):
        if method == "Shelly.GetDeviceInfo":
            return self.device_info()
        if method == "Shelly.GetStatus":
            return self.full_status()
        if method == "Shelly.GetConfig":
            return copy.deepcopy(self.config)
        if method == "Shelly.Reboot":
            timer = threading.Timer(0.2, self._reboot)
            timer.daemon = True
            timer.start()
            return None
        if method in ("Switch.GetConfig", "Switch.GetStatus", "Switch.Set", "Switch.SetConfig"):
            if params.get("id") != 0:
                raise RpcError(-105, f"Argument 'id', value {params.get('id')} not found!")
            if method == "Switch.GetConfig":
                return copy.deepcopy(self.config["switch:0"])
            if method == "Switch.GetStatus":
                return self.switch_status()
            if method == "Switch.Set":
                on = params.get("on")
                if not isinstance(on, bool):
                    raise RpcError(-103, "Missing required argument 'on'!")
                was_on = self.output
                toggle_after = params.get("toggle_after")
                if toggle_after is not None and (isinstance(toggle_after, bool)
                                                 or not isinstance(toggle_after, (int, float))
                                                 or toggle_after <= 0):
                    raise RpcError(-103, "Invalid argument 'toggle_after'!")
                self._set_output(on, "MQTT", toggle_after)
                return {"was_on": was_on}
            self._set_config("switch:0", params)
            if self.mode == "auto_off_off":
                self.config["switch:0"]["auto_off"] = False
            return {"restart_required": False}
        if method == "Schedule.List":
            return {"jobs": copy.deepcopy(self.jobs), "rev": self._schedule_rev}
        if method == "Schedule.Create":
            job_id = max((j["id"] for j in self.jobs), default=0) + 1
            self.jobs.append({"id": job_id, **copy.deepcopy(params)})
            # Creation time on the same clock `fire_due_jobs` is driven by.
            self._job_created[job_id] = self._last_fire or datetime.now(TZ)
            self._schedule_rev += 1
            return {"id": job_id, "rev": self._schedule_rev}
        if method == "Schedule.Delete":
            before = len(self.jobs)
            self.jobs = [j for j in self.jobs if j["id"] != params.get("id")]
            if len(self.jobs) == before:
                raise RpcError(-105, f"Argument 'id', value {params.get('id')} not found!")
            self._job_created.pop(params.get("id"), None)
            self._schedule_rev += 1
            return {"rev": self._schedule_rev}
        sections = {"MQTT.SetConfig": "mqtt", "Cloud.SetConfig": "cloud",
                    "BLE.SetConfig": "ble", "WiFi.SetConfig": "wifi", "Sys.SetConfig": "sys"}
        if method in sections:
            self._set_config(sections[method], params)
            return {"restart_required": False}
        raise RpcError(404, f"No handler for {method}")

    def _set_config(self, section: str, params: dict) -> None:
        changes = params.get("config")
        if not isinstance(changes, dict):
            raise RpcError(-103, "Missing required argument 'config'!")
        _merge(self.config[section], copy.deepcopy(changes))
        log.info("%s: %s.config changed: %s", self.prefix, section, json.dumps(changes))

    def _reboot(self) -> None:
        log.info("%s: rebooting", self.prefix)
        self.disconnect()
        with self._lock:
            if self.config["switch:0"]["initial_state"] != "restore_last":
                self._timer_gen += 1
                self.output = self.config["switch:0"]["initial_state"] == "on"
                self.timer_started_at = self.timer_duration = self.timer_type = None
            self.source = "init"
            self._booted = time.time()
        time.sleep(0.5)
        if self.mode != "offline":
            self.connect()

    # --- schedule -------------------------------------------------------------------------

    @staticmethod
    def _job_time(timespec: str) -> datetime | None:
        """The one-off time of a 7-field `s m h D M * YYYY` timespec, else None."""
        fields = timespec.split()
        if len(fields) != 7:
            return None
        try:
            sec, minute, hour, day, month, _, year = (int(f) if f != "*" else 0 for f in fields)
            return datetime(year, month, day, hour, minute, sec, tzinfo=TZ)
        except ValueError:
            return None

    def fire_due_jobs(self, now: datetime) -> None:
        """Run enabled one-off jobs due in (previous call or job creation, now]."""
        with self._lock:
            previous, self._last_fire = self._last_fire, now
            for job in list(self.jobs):
                at = self._job_time(job.get("timespec", ""))
                if at is None or not job.get("enable"):
                    continue
                since = self._job_created.get(job["id"])
                if previous is not None and (since is None or previous > since):
                    since = previous
                if (since is not None and at <= since) or at > now:
                    continue
                for call in job.get("calls", []):
                    if call.get("method") == "Switch.Set":
                        params = call.get("params", {})
                        self._set_output(bool(params.get("on")), "loopback",
                                         params.get("toggle_after"))

    # --- control ------------------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        with self._lock:
            old, self.mode = self.mode, mode
            if mode == "auto_off_off":
                self.config["switch:0"]["auto_off"] = False
            elif old != mode and self._talks():
                self._publish_status()
        log.info("%s: mode %s", self.prefix, mode)
        if mode == "offline" and old != "offline":
            self.disconnect()
        elif old == "offline" and mode != "offline":
            self.connect()

    def info(self) -> dict:
        with self._lock:
            return {"prefix": self.prefix, "device_id": self.device_id, "mode": self.mode,
                    "connected": self.connected, "connects": self.connects,
                    "output": self.output, "apower": self._apower(),
                    "jobs": copy.deepcopy(self.jobs),
                    "config": copy.deepcopy(self.config)}


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _handler(plugs: dict[str, SimPlug]):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict) -> None:
            data = _dumps(body)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _plug(self, parts: list[str]) -> SimPlug | None:
            if len(parts) >= 2 and parts[0] == "plug":
                return plugs.get(parts[1])
            return None

        def do_GET(self) -> None:
            parts = self.path.strip("/").split("/")
            plug = self._plug(parts)
            if plug is None or len(parts) != 2:
                self._send(404, {"error": "unknown plug"})
                return
            self._send(200, plug.info())

        def do_POST(self) -> None:
            parts = self.path.strip("/").split("/")
            plug = self._plug(parts)
            if plug is None or parts[2:] != ["mode"]:
                self._send(404, {"error": "unknown plug"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                mode = json.loads(self.rfile.read(length)).get("mode")
            except (ValueError, AttributeError):
                mode = None
            if mode not in MODES:
                self._send(400, {"error": f"the mode must be one of {', '.join(MODES)}"})
                return
            plug.set_mode(mode)
            self._send(200, plug.info())

        def log_message(self, *_args) -> None:
            pass

    return Handler


def run(args) -> int:
    password = read_env_file(args.env_file)["MQTT_SHELLY_PASSWORD"]
    lock = threading.RLock()
    plugs = [SimPlug(n, args.prefix_base, args.host, args.port, password,
                     args.auto_off_seconds, lock) for n in range(1, args.plugs + 1)]
    by_prefix = {p.prefix: p for p in plugs}
    server = ThreadingHTTPServer(("127.0.0.1", args.http_port), _handler(by_prefix))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    for plug in plugs:
        plug.connect()
    log.info("Simulating %d plugs: %s", len(plugs), ", ".join(by_prefix))
    while not stop.wait(1):
        for plug in plugs:
            plug.tick()
    server.shutdown()
    for plug in plugs:
        plug.disconnect()
    return 0


def set_mode(args) -> int:
    req = urllib.request.Request(
        f"http://127.0.0.1:{args.http_port}/plug/{args.prefix}/mode",
        data=_dumps({"mode": args.mode}), method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            print(resp.read().decode())
    except urllib.error.HTTPError as e:
        print(e.read().decode(), file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"The simulator is not responding: {e.reason}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shelly simulator")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run simulated plugs")
    p_run.add_argument("--host", required=True)
    p_run.add_argument("--port", type=int, default=1883)
    p_run.add_argument("--env-file", required=True)
    p_run.add_argument("--plugs", type=int, default=4)
    p_run.add_argument("--prefix-base", required=True)
    p_run.add_argument("--http-port", type=int, default=8081)
    p_run.add_argument("--auto-off-seconds", type=float, default=None,
                       help="shortened auto_off time (otherwise the configuration's auto_off_delay)")
    p_run.set_defaults(func=run)

    p_mode = sub.add_parser("set-mode", help="change mode on a simulated plug")
    p_mode.add_argument("prefix")
    p_mode.add_argument("mode", choices=MODES)
    p_mode.add_argument("--http-port", type=int, default=8081)
    p_mode.set_defaults(func=set_mode)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(levelname)s %(name)s: %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
