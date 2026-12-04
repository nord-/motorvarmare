import base64
import http.client
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from motorvarmare.contracts import MwBooking, MwObject
from motorvarmare.myweblog.client import FetchError, MyweblogClient

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
OBJECT = {"id": 7, "registration": "SE-XAA", "type_designator": "C172", "active": True}


def envelope(rows, has_more=False):
    return json.dumps({"data": rows, "meta": {"count": len(rows), "limit": 500, "offset": 0,
                                              "has_more": has_more}, "links": {}}).encode()


def booking(id=1, start="2026-12-05T09:00:00Z", object_id=7, primary=True, **extra):
    row = {"id": id, "start_at": start, "object": {"id": object_id}, "is_primary": primary,
           "user": {"name": "Test Pilot", "email": "pilot@example.invalid",
                    "mobile": "+46700000000"},
           "booking_type": {"name": "Private"}, "student": {"name": "Test Student"}}
    row.update(extra)
    return row


class FakeTransport:
    """Replies per step (token, objects, bookings); an Exception value is raised."""

    def __init__(self, bookings=None, objects=None, overrides=None):
        self.requests = []
        self.replies = {"token": (200, b'{"access_token": "tok"}'),
                        "objects": (200, envelope([OBJECT] if objects is None else objects)),
                        "bookings": (200, envelope([] if bookings is None else bookings))}
        self.replies.update(overrides or {})

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        reply = self.replies[urlsplit(request.full_url).path.rsplit("/", 1)[-1]]
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(transport):
    return MyweblogClient("https://api.example.invalid/v5", "cid", "secret-key", transport)


def test_fetch_gets_new_token_each_time():
    t = FakeTransport()
    c = client(t)
    c.fetch(NOW)
    c.fetch(NOW)
    token_calls = [r for r, _ in t.requests if r.full_url.endswith("/oauth/token")]
    assert len(token_calls) == 2
    request = token_calls[0]
    assert request.get_method() == "POST"
    assert request.data == b"grant_type=client_credentials"
    assert request.get_header("Authorization") == (
        "Basic " + base64.b64encode(b"cid:secret-key").decode())
    assert request.get_header("Accept-language") == "en"


def test_fetch_sends_accept_language_en_and_bearer():
    t = FakeTransport()
    client(t).fetch(NOW)
    assert len(t.requests) == 3
    for request, timeout in t.requests:
        assert request.get_header("Accept-language") == "en"
        assert timeout == 30
    assert all(r.get_header("Authorization") == "Bearer tok" for r, _ in t.requests[1:])
    objects = urlsplit(t.requests[1][0].full_url)
    assert objects.path == "/v5/objects"
    assert parse_qs(objects.query) == {"category_id": ["0"], "limit": ["500"]}


def test_bookings_date_range_today_minus_1_to_plus_7_local():
    t = FakeTransport()
    client(t).fetch(datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc))
    url = urlsplit(t.requests[2][0].full_url)
    assert url.path == "/v5/bookings"
    assert parse_qs(url.query) == {"object_category_id": ["0"], "limit": ["500"],
                                   "date_from": ["2026-12-03"], "date_to": ["2026-12-11"]}


def test_keeps_primary_complete_future_bookings_only():
    rows = [
        booking(1, "2026-12-06T09:00:00Z"),
        booking(2, "2026-12-05T09:00:00Z"),
        booking(3, primary=False),
        booking(4, start=None),
        {**booking(5), "object": {}},
        {**booking(6), "object": None},
        booking(7, "2026-12-04T08:59:00Z"),   # started 61 min ago: gone
        booking(8, "2026-12-04T09:01:00Z"),   # started 59 min ago: kept
        booking(9, "2026-12-04T12:00:00Z", object_id=0),             # object id 0 exists
    ]
    result = client(FakeTransport(bookings=rows)).fetch(NOW)
    assert [b.id for b in result.bookings] == [8, 9, 2, 1]
    assert result.bookings[2] == MwBooking(
        2, 7, datetime(2026, 12, 5, 9, tzinfo=timezone.utc), "Test Pilot", "Private")
    assert result.bookings[1].object_id == 0
    assert result.objects == (MwObject(7, "SE-XAA", "C172", True),)


def test_start_at_parsed_to_utc_and_bad_values_skipped():
    rows = [booking(1, "2026-12-05T09:00:00.123Z"),
            booking(2, "2026-12-05T09:00:00"),
            booking(3, "tomorrow"),
            booking(4, "2026-12-05T10:00:00+01:00")]
    result = client(FakeTransport(bookings=rows)).fetch(NOW)
    assert [b.id for b in result.bookings] == [1, 4]
    nine = datetime(2026, 12, 5, 9, 0, 0, tzinfo=timezone.utc)
    assert [b.start_at for b in result.bookings] == [nine, nine]
    assert result.bookings[0].start_at.microsecond == 0


def test_drops_email_mobile_student():
    text = repr(client(FakeTransport(bookings=[booking()])).fetch(NOW))
    assert "pilot@example.invalid" not in text
    assert "+46700000000" not in text
    assert "Test Student" not in text
    assert "Test Pilot" in text


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("step", ["token", "objects", "bookings"])
def test_401_and_403_are_unauthorized(status, step):
    t = FakeTransport(overrides={step: (status, b'{"code": 10005, "request_id": "r1"}')})
    with pytest.raises(FetchError) as e:
        client(t).fetch(NOW)
    assert e.value.code == "unauthorized"


BAD_REPLIES = [
    (500, b""), (503, b"x"), (429, b"{}"), (404, b"{}"), OSError("timed out"),
    (200, b"not json"), (200, b"[]"), (200, b'{"nodata": 1}'), (200, b'{"data": {}}'),
]


@pytest.mark.parametrize("step", ["token", "objects", "bookings"])
@pytest.mark.parametrize("reply", BAD_REPLIES)
def test_5xx_429_oserror_badjson_has_more_are_unavailable(step, reply):
    with pytest.raises(FetchError) as e:
        client(FakeTransport(overrides={step: reply})).fetch(NOW)
    assert e.value.code == "unavailable"


@pytest.mark.parametrize("reply", [(200, b'{"access_token": 5}'), (200, b"{}")])
def test_token_reply_without_a_string_token_is_unavailable(reply):
    with pytest.raises(FetchError) as e:
        client(FakeTransport(overrides={"token": reply})).fetch(NOW)
    assert e.value.code == "unavailable"


@pytest.mark.parametrize("step", ["objects", "bookings"])
def test_has_more_is_unavailable(step):
    with pytest.raises(FetchError) as e:
        client(FakeTransport(overrides={step: (200, envelope([], has_more=True))})).fetch(NOW)
    assert e.value.code == "unavailable"


def test_wrong_types_are_unavailable():
    bad_booking = [{"id": "x", "start_at": "2026-12-05T09:00:00Z",
                    "object": {"id": 1}, "is_primary": True}]
    bad_object = [{"id": 1, "registration": 5, "type_designator": None, "active": True}]
    for kwargs in ({"bookings": bad_booking}, {"objects": bad_object}):
        with pytest.raises(FetchError) as e:
            client(FakeTransport(**kwargs)).fetch(NOW)
        assert e.value.code == "unavailable"


def test_fetch_error_detail_has_code_and_request_id_only():
    body = json.dumps({"type": "t", "title": "Secret title", "status": 401, "code": 10005,
                       "request_id": "b7e2c41a9d0f3e55", "detail": "Test Pilot"}).encode()
    with pytest.raises(FetchError) as e:
        client(FakeTransport(overrides={"bookings": (401, body)})).fetch(NOW)
    assert e.value.detail == "code=10005 request_id=b7e2c41a9d0f3e55"
    assert "Secret title" not in str(e.value)
    assert "Test Pilot" not in str(e.value)


def test_fetch_error_detail_is_none_without_json():
    with pytest.raises(FetchError) as e:
        client(FakeTransport(overrides={"objects": (500, b"<html>")})).fetch(NOW)
    assert e.value.detail is None


def test_incomplete_read_is_unavailable():
    t = FakeTransport(overrides={"objects": http.client.IncompleteRead(b"x")})
    with pytest.raises(FetchError) as e:
        client(t).fetch(NOW)
    assert e.value.code == "unavailable"


def test_default_transport_does_not_follow_a_redirect():
    # The Authorization header must never be sent to wherever `Location` points.
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from motorvarmare.myweblog.client import default_transport

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/start"
        status, _ = default_transport(urllib.request.Request(url), 5)
    finally:
        server.shutdown()
        server.server_close()
    assert status == 302
    assert seen == ["/start"]
