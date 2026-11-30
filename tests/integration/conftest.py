import pytest

from integration.broker import Broker, close_all
from integration.processes import CoreProcess, Simulator, WebProcess


@pytest.fixture(scope="session")
def broker():
    """A clean broker per test run, with the repo's ACL if it exists."""
    b = Broker().start()
    yield b
    b.stop()


@pytest.fixture(autouse=True)
def _close_mqtt_clients():
    yield
    close_all()


@pytest.fixture
def core_proc(broker, tmp_path):
    """`motorvarmare-core` with its own state directory and short timeouts."""
    proc = CoreProcess(broker, tmp_path).start()
    yield proc
    proc.stop()


@pytest.fixture
def sim(broker, tmp_path):
    """The Shelly simulator with four plugs and a random prefix. Request it after `core_proc`."""
    s = Simulator(broker, tmp_path).start()
    yield s
    s.stop()


@pytest.fixture
def web_proc(broker, tmp_path):
    """`motorvarmare-web` on a free port. Request it after `core_proc`."""
    proc = WebProcess(broker, tmp_path).start()
    yield proc
    proc.stop()
