"""The fake MyWeblog API, alone and with the real client against it."""

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from motorvarmare.myweblog.client import FetchError, MyweblogClient

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("myweblog_fake", ROOT / "tools" / "myweblog_fake.py")
myweblog_fake = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(myweblog_fake)

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
DATA = {"objects": [{"id": 1, "registration": "SE-XAA", "type_designator": "C172", "active": True}],
        "bookings": [{"id": 5, "start_at": "2026-12-05T09:00:00Z", "object": {"id": 1},
                      "user": {"name": "Test Pilot"}, "booking_type": {"name": "Private"},
                      "is_primary": True}],
        "fail": None}


@pytest.fixture
def fake(tmp_path):
    data_file = tmp_path / "data.json"

    def write(**changes):
        data_file.write_text(json.dumps({**DATA, **changes}), encoding="utf-8")

    write()
    server = ThreadingHTTPServer(("127.0.0.1", 0), myweblog_fake.make_handler(data_file))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", write
    server.shutdown()
    server.server_close()
    thread.join()


def test_client_against_fake_round_trip(fake):
    url, write = fake
    client = MyweblogClient(url, "cid", "key")
    result = client.fetch(NOW)
    assert [(o.id, o.registration) for o in result.objects] == [(1, "SE-XAA")]
    assert [(b.id, b.object_id, b.booker, b.booking_type) for b in result.bookings] == [
        (5, 1, "Test Pilot", "Private")]
    write(fail=401)
    with pytest.raises(FetchError) as e:
        client.fetch(NOW)
    assert e.value.code == "unauthorized"
    write(fail=503)
    with pytest.raises(FetchError) as e:
        client.fetch(NOW)
    assert e.value.code == "unavailable"
    write()
    assert client.fetch(NOW).bookings


def test_fake_healthz_ignores_fail(fake):
    url, write = fake
    write(fail=500)
    with urllib.request.urlopen(f"{url}/healthz", timeout=5) as response:
        assert (response.status, response.read()) == (200, b"ok")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{url}/objects?category_id=0", timeout=5)
    assert e.value.code == 500
    e.value.close()
