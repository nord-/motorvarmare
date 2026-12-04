"""Mosquitto broker and MQTT helpers for integration tests.

Imported with `from integration.broker import ...`. `conftest.py` imports
the same names but is never imported directly.
"""

import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import paho.mqtt.client as mqtt

REPO = Path(__file__).resolve().parents[2]
ACL = REPO / "provision" / "files" / "mosquitto" / "acl"
DEV_ENV = REPO / "dev" / "mosquitto.env"
ACCOUNTS = {"shelly": "MQTT_SHELLY_PASSWORD",
            "core": "MQTT_CORE_PASSWORD",
            "web": "MQTT_WEB_PASSWORD",
            "myweblog": "MQTT_MYWEBLOG_PASSWORD"}


def dev_passwords() -> dict[str, str]:
    """Account name -> password from dev/mosquitto.env."""
    env = {}
    for line in DEV_ENV.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key] = value.rstrip("\r\n")
    return {user: env[key] for user, key in ACCOUNTS.items()}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _restrict(path: Path) -> None:
    if os.geteuid() == 0:
        shutil.chown(path, "mosquitto", "mosquitto")
    os.chmod(path, 0o600)


class Broker:
    def __init__(self):
        self.port = 0
        self.dir: Path | None = None
        self.proc: subprocess.Popen | None = None
        self._log = None

    def start(self) -> "Broker":
        self.dir = Path(tempfile.mkdtemp(prefix="mv-broker-"))
        # Mosquitto drops privileges to `mosquitto` before the files are read.
        os.chmod(self.dir, 0o755)
        self.port = _free_port()

        passwd = self.dir / "passwd"
        passwd.write_text("".join(f"{u}:{p}\n" for u, p in dev_passwords().items()))
        subprocess.run(["mosquitto_passwd", "-U", str(passwd)], check=True)
        _restrict(passwd)

        conf = [f"listener {self.port} 127.0.0.1",
                "allow_anonymous false",
                f"password_file {passwd}",
                "persistence false",
                "log_dest stderr",
                "log_type all"]
        if ACL.exists():
            acl = self.dir / "acl"
            shutil.copyfile(ACL, acl)
            _restrict(acl)
            conf.append(f"acl_file {acl}")
        conf_path = self.dir / "mosquitto.conf"
        conf_path.write_text("\n".join(conf) + "\n")

        self._log = open(self.dir / "mosquitto.log", "wb")
        self.proc = subprocess.Popen(["mosquitto", "-c", str(conf_path)],
                                     stdout=self._log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                log = self.log()
                self.stop()
                raise RuntimeError(f"mosquitto avslutades:\n{log}")
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return self
            except OSError:
                time.sleep(0.05)
        self.stop()
        raise RuntimeError("mosquitto did not answer on the port")

    def log(self) -> str:
        return (self.dir / "mosquitto.log").read_text(errors="replace")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self._log:
            self._log.close()
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)


_open_clients: list[mqtt.Client] = []


def connect(broker: Broker, user: str, password: str, client_id: str) -> mqtt.Client:
    """Connected client with a started loop. Raises if CONNACK is not successful."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                         protocol=mqtt.MQTTv311, clean_session=True)
    client.username_pw_set(user, password)
    connected = threading.Event()
    result = {}

    def on_connect(_c, _u, _flags, reason_code, _props):
        result["rc"] = reason_code
        connected.set()

    client.on_connect = on_connect
    client.connect("127.0.0.1", broker.port)
    client.loop_start()
    _open_clients.append(client)
    if not connected.wait(5):
        raise TimeoutError(f"no CONNACK for {user}/{client_id}")
    if result["rc"].is_failure:
        raise ConnectionError(f"{user}/{client_id} nekades: {result['rc']}")
    return client


def close_all() -> None:
    while _open_clients:
        client = _open_clients.pop()
        client.disconnect()
        client.loop_stop()


def wait_until(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def unique_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Collector:
    """Subscribes to `topic` and collects (topic, payload) in `.messages`.

    Waits for SUBACK. `.granted` is False if the broker denied the subscription.
    """

    def __init__(self, client: mqtt.Client, topic: str, qos: int = 1):
        self.messages: list[tuple[str, bytes]] = []
        acked = {}

        def on_subscribe(_c, _u, mid, reason_codes, _props):
            acked[mid] = reason_codes

        client.on_subscribe = on_subscribe
        client.message_callback_add(
            topic, lambda _c, _u, msg: self.messages.append((msg.topic, msg.payload)))
        _rc, mid = client.subscribe(topic, qos)
        if not wait_until(lambda: mid in acked):
            raise TimeoutError(f"no SUBACK for {topic}")
        self.granted = not acked[mid][0].is_failure

    def payloads(self, topic: str | None = None) -> list[bytes]:
        return [p for t, p in list(self.messages) if topic is None or t == topic]
