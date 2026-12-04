"""`core` and the Shelly simulator as processes in integration tests.

Imported with `from integration.processes import ...`. The fixtures in
`conftest.py` build on the classes here.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

from integration.broker import REPO, Broker, Collector, connect, dev_passwords, unique_id, \
    wait_until

SIM = REPO / "tools" / "shelly_sim.py"
CORE_CREDENTIALS = REPO / "dev" / "credentials" / "core"
WEB_CREDENTIALS = REPO / "dev" / "credentials" / "web"
MYWEBLOG_CREDENTIALS = REPO / "dev" / "credentials" / "myweblog"
MYWEBLOG_FAKE = REPO / "tools" / "myweblog_fake.py"
APP_RETAINED = ("motorvarmare/core/online", "motorvarmare/config", "motorvarmare/state",
                "motorvarmare/myweblog/data", "motorvarmare/myweblog/online")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class CoreProcess:
    """`python3 -m motorvarmare.core` against the test's broker, with short timeouts."""

    def __init__(self, broker: Broker, state_dir: Path):
        self.broker = broker
        self.state_dir = state_dir
        self.log_path = state_dir / "core.log"
        self.proc: subprocess.Popen | None = None

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k != "CREDENTIALS_DIRECTORY"}
        env.update({
            "MQTT_HOST": "127.0.0.1",
            "MQTT_PORT": str(self.broker.port),
            "MQTT_USER": "core",
            "STATE_DIRECTORY": str(self.state_dir),
            "CREDENTIALS_DIRECTORY": str(CORE_CREDENTIALS),
            "PLUG_SILENCE_SECONDS": "2",
            "PLUG_REPLY_SECONDS": "2",
            "STATE_PUBLISH_SECONDS": "1",
            "PYTHONPATH": str(REPO / "src"),
            "PYTHONUNBUFFERED": "1",
        })
        return env

    def start(self) -> "CoreProcess":
        client = connect(self.broker, "core", dev_passwords()["core"], unique_id("core-ready"))
        try:
            # Retained messages from an earlier core in the same broker must not be read as new.
            for topic in APP_RETAINED:
                client.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)
            online = Collector(client, "motorvarmare/core/online")
            log = open(self.log_path, "ab")
            self.proc = subprocess.Popen([sys.executable, "-m", "motorvarmare.core"],
                                         env=self._env(), cwd=REPO,
                                         stdout=log, stderr=subprocess.STDOUT)
            log.close()
            if not wait_until(lambda: b"true" in online.payloads(), 10):
                raise RuntimeError(f"core did not connect:\n{self.log()}")
        finally:
            client.disconnect()
            client.loop_stop()
        return self

    def stop(self) -> None:
        if self.proc is not None:
            _terminate(self.proc)

    def restart(self) -> None:
        self.stop()
        self.start()

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


class WebProcess:
    """`python3 -m motorvarmare.web` on a free port, with a short `stale` limit."""

    def __init__(self, broker: Broker, log_dir: Path):
        self.broker = broker
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.log_path = log_dir / "web.log"
        self.proc: subprocess.Popen | None = None

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k != "CREDENTIALS_DIRECTORY"}
        env.update({
            "MQTT_HOST": "127.0.0.1",
            "MQTT_PORT": str(self.broker.port),
            "MQTT_USER": "web",
            "CREDENTIALS_DIRECTORY": str(WEB_CREDENTIALS),
            "WEB_PUBLIC_URL": self.base,
            "WEB_HOST": "127.0.0.1",
            "WEB_PORT": str(self.port),
            "WEB_COOKIE_SECURE": "false",
            "STATE_STALE_SECONDS": "5",
            "PYTHONPATH": str(REPO / "src"),
            "PYTHONUNBUFFERED": "1",
        })
        return env

    def start(self) -> "WebProcess":
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "motorvarmare.web"],
                                     env=self._env(), cwd=REPO,
                                     stdout=log, stderr=subprocess.STDOUT)
        log.close()

        def healthy() -> bool:
            try:
                with urllib.request.urlopen(f"{self.base}/healthz", timeout=2) as resp:
                    return resp.status == 200
            except OSError:
                return False

        if not wait_until(healthy, 15):
            raise RuntimeError(f"web did not start:\n{self.log()}")
        return self

    def stop(self) -> None:
        if self.proc is not None:
            _terminate(self.proc)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


class MyweblogFake:
    """`tools/myweblog_fake.py` on a free port, serving a data file the test rewrites."""

    def __init__(self, tmp_path: Path, log_dir: Path):
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.data_path = tmp_path / "myweblog-fake.json"
        self.log_path = log_dir / "myweblog-fake.log"
        self.set([], [])
        log = open(self.log_path, "ab")
        self.proc: subprocess.Popen | None = subprocess.Popen(
            [sys.executable, str(MYWEBLOG_FAKE), "--port", str(self.port),
             "--data", str(self.data_path)],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
        log.close()

        def healthy() -> bool:
            try:
                with urllib.request.urlopen(f"{self.url}/healthz", timeout=2) as resp:
                    return resp.status == 200
            except OSError:
                return False

        if not wait_until(healthy, 10):
            self.stop()
            raise RuntimeError(f"the MyWeblog fake did not start:\n{self.log()}")

    def set(self, objects: list, bookings: list, fail: int | None = None) -> None:
        # Replace atomically: the fake re-reads the file on every request.
        tmp = self.data_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"objects": objects, "bookings": bookings, "fail": fail}))
        os.replace(tmp, self.data_path)

    def stop(self) -> None:
        if self.proc is not None:
            _terminate(self.proc)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


class MyweblogProcess:
    """`python3 -m motorvarmare.myweblog` against the test's broker and a `MyweblogFake`."""

    def __init__(self, broker: Broker, fake_url: str, log_dir: Path):
        self.broker = broker
        self.fake_url = fake_url
        self.log_path = log_dir / "myweblog.log"
        self.proc: subprocess.Popen | None = None

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k != "CREDENTIALS_DIRECTORY"}
        env.update({
            "MQTT_HOST": "127.0.0.1",
            "MQTT_PORT": str(self.broker.port),
            "MQTT_USER": "myweblog",
            "MYWEBLOG_CLIENT_ID": "1",
            "MYWEBLOG_BASE_URL": self.fake_url,
            "CREDENTIALS_DIRECTORY": str(MYWEBLOG_CREDENTIALS),
            "PYTHONPATH": str(REPO / "src"),
            "PYTHONUNBUFFERED": "1",
        })
        return env

    def start(self) -> "MyweblogProcess":
        # `myweblog` may only write its topics, so it clears them and `web` (read-only) watches.
        writer = connect(self.broker, "myweblog", dev_passwords()["myweblog"],
                         unique_id("myweblog-clear"))
        client = connect(self.broker, "web", dev_passwords()["web"], unique_id("myweblog-ready"))
        try:
            # Retained messages from an earlier service in the same broker must not be read as new.
            for topic in ("motorvarmare/myweblog/data", "motorvarmare/myweblog/online"):
                writer.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)
            online = Collector(client, "motorvarmare/myweblog/online")
            data = Collector(client, "motorvarmare/myweblog/data")
            # Cleared retained messages arrive as empty payloads; drop them before waiting.
            wait_until(lambda: False, 0.3)
            data.messages.clear()
            online.messages.clear()
            log = open(self.log_path, "ab")
            self.proc = subprocess.Popen([sys.executable, "-m", "motorvarmare.myweblog"],
                                         env=self._env(), cwd=REPO,
                                         stdout=log, stderr=subprocess.STDOUT)
            log.close()
            if not wait_until(lambda: b"true" in online.payloads(), 10):
                raise RuntimeError(f"myweblog did not connect:\n{self.log()}")
            if not wait_until(lambda: any(data.payloads()), 15):
                raise RuntimeError(f"myweblog published no data:\n{self.log()}")
        finally:
            for c in (client, writer):
                c.disconnect()
                c.loop_stop()
        return self

    def stop(self) -> None:
        if self.proc is not None:
            _terminate(self.proc)

    def restart(self) -> None:
        self.stop()
        self.start()

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


class Simulator:
    """`tools/shelly_sim.py run` with four plugs and HTTP control on a free port."""

    def __init__(self, broker: Broker, log_dir: Path, plugs: int = 4,
                 auto_off_seconds: float = 30):
        self.broker = broker
        self.base = unique_id("sim")
        self.plugs = plugs
        self.auto_off_seconds = auto_off_seconds
        self.http_port = _free_port()
        self.log_path = log_dir / "sim.log"
        self.proc: subprocess.Popen | None = None

    @property
    def prefixes(self) -> list[str]:
        return [f"{self.base}-flyg-{n:04d}" if n == 4 else f"{self.base}-{n:04d}"
                for n in range(1, self.plugs + 1)]

    def device_id(self, prefix: str) -> str:
        return self.get(prefix)["device_id"]

    def start(self) -> "Simulator":
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen(
            [sys.executable, str(SIM), "run", "--host", "127.0.0.1",
             "--port", str(self.broker.port), "--env-file", str(REPO / "dev" / "mosquitto.env"),
             "--plugs", str(self.plugs), "--prefix-base", self.base,
             "--http-port", str(self.http_port),
             "--auto-off-seconds", str(self.auto_off_seconds)],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
        log.close()

        def connected() -> bool:
            try:
                return all(self.get(p)["connected"] for p in self.prefixes)
            except OSError:
                return False

        if not wait_until(connected, 10):
            raise RuntimeError(f"the simulator did not start:\n{self.log()}")
        return self

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.http_port}{path}", data=data,
                                     method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())

    def get(self, prefix: str) -> dict:
        return self._request("GET", f"/plug/{prefix}")

    def set_mode(self, prefix: str, mode: str) -> dict:
        return self._request("POST", f"/plug/{prefix}/mode", {"mode": mode})

    def stop(self) -> None:
        if self.proc is not None:
            _terminate(self.proc)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""
