import json
from datetime import UTC, datetime

import pytest

from motorvarmare import contracts as c

STATE_EXAMPLE = {
    "v": 1,
    "published_at": "2026-11-29T07:41:03Z",
    "plugs": [{
        "id": "a1b2c3d4", "name": "SE-ABC", "reachable": True, "output": True,
        "apower": 512.3, "low_power": False,
        "auto_off_ok": True, "auto_off_delay": 28800,
        "auto_off_at": "2026-11-29T13:32:00Z",
        "next_on_at": None,
        "rssi": -61, "last_seen": "2026-11-29T07:41:01Z", "fw": "1.4.4",
        "schedule_synced": True, "guard_at": "2026-11-29T13:00:00Z",
        "next_departure_at": "2026-11-30T08:00:00Z", "next_booking_id": 41,
    }],
    "discovered": [{
        "prefix": "shellyoutdoorsg3-e4b063d7c0a1", "model": "S3PL-30116EU",
        "first_seen": "2026-11-29T07:12:00Z",
    }],
}


def test_state_round_trip():
    raw = json.dumps(STATE_EXAMPLE).encode()
    state = c.decode_state(raw)
    assert state.plugs[0].auto_off_at == datetime(2026, 11, 29, 13, 32, tzinfo=UTC)
    assert state.plugs[0].next_on_at is None
    assert json.loads(c.encode(state)) == STATE_EXAMPLE


def test_state_accepts_nulls_for_unreachable_plug():
    ex = json.loads(json.dumps(STATE_EXAMPLE))
    for k in ("output", "apower", "auto_off_at", "auto_off_ok", "rssi"):
        ex["plugs"][0][k] = None
    ex["plugs"][0]["reachable"] = False
    state = c.decode_state(json.dumps(ex).encode())
    assert state.plugs[0].output is None
    assert json.loads(c.encode(state)) == ex


def test_config_round_trip_keeps_order():
    cfg = c.Config(
        plugs=(c.PlugConfig("b", "p-b", "p-b", "B"), c.PlugConfig("a", "p-a", "p-a", "A")),
        low_power=c.LowPower(15, 30),
    )
    back = c.decode_config(c.encode(cfg))
    assert back == cfg
    assert [p.id for p in back.plugs] == ["b", "a"]
    assert json.loads(c.encode(cfg))["v"] == 1


def test_unknown_version_rejected():
    with pytest.raises(c.ContractError):
        c.decode_config(b'{"v":2,"plugs":[],"low_power":{"watts":20,"seconds":60}}')
    with pytest.raises(c.ContractError):
        c.decode_reply(b'{"ok":true}')


@pytest.mark.parametrize("raw", [b"inte json", b"[]", b'{"v":1}', b'{"v":1,"plugs":"x"}'])
def test_garbage_gives_contract_error(raw):
    for decode in (c.decode_config, c.decode_state, c.decode_command, c.decode_reply):
        with pytest.raises(c.ContractError):
            decode(raw)


def cmd(**kw):
    d = {"v": 1, "id": "x", "sent_at": "2026-11-29T07:41:03Z"}
    d.update(kw)
    return json.dumps(d).encode()


def test_command_requires_fields_per_action():
    assert c.decode_command(cmd(action="on", plug="p")).plug == "p"
    assert c.decode_command(cmd(action="rename", plug="p", name="N")).name == "N"
    assert c.decode_command(cmd(action="reorder", order=["a", "b"])).order == ("a", "b")
    assert c.decode_command(cmd(action="adopt", prefix="x", name="N")).prefix == "x"
    for bad in (
        cmd(action="on"),
        cmd(action="rename", plug="p"),
        cmd(action="reorder"),
        cmd(action="reorder", order="ab"),
        cmd(action="adopt", prefix="x"),
        cmd(action="remove"),
        cmd(action="explode", plug="p"),
        cmd(action="on", plug=5),
    ):
        with pytest.raises(c.ContractError):
            c.decode_command(bad)


def test_command_encodes_only_fields_of_action():
    command = c.Command("i", datetime(2026, 11, 29, 7, 41, 3, tzinfo=UTC), "on", plug="p")
    assert json.loads(c.encode(command)) == {
        "v": 1, "id": "i", "sent_at": "2026-11-29T07:41:03Z", "action": "on", "plug": "p"}
    assert c.decode_command(c.encode(command)) == command


def test_iso_format():
    assert c.to_iso(datetime(2026, 11, 29, 7, 41, 3, tzinfo=UTC)) == "2026-11-29T07:41:03Z"
    assert c.from_iso("2026-11-29T07:41:03Z") == datetime(2026, 11, 29, 7, 41, 3, tzinfo=UTC)
    with pytest.raises(c.ContractError):
        c.from_iso("igår")


def test_reply_error_message_from_table():
    r = c.Reply.error_of("unreachable")
    assert (r.ok, r.error, r.message) == (False, "unreachable", "The plug has no contact")
    assert c.ERROR_MESSAGES["timeout"] == "The plug did not respond"
    assert set(c.ERROR_MESSAGES) == {
        "invalid", "unknown_plug", "unreachable", "timeout", "stale", "internal"}
    assert c.Reply.error_of("internal", "error from plug").message == "error from plug"
    assert json.loads(c.encode(c.Reply(ok=True))) == {"v": 1, "ok": True}
    assert c.decode_reply(c.encode(r)) == r


def test_topics():
    assert c.reply_topic("abc") == "motorvarmare/reply/abc"
    assert c.TOPIC_STATE == "motorvarmare/state"


DEP = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)


def test_config_without_departure_decodes_as_none():
    raw = (b'{"v":1,"plugs":[{"id":"a","prefix":"p","device_id":"d","name":"n"}],'
           b'"low_power":{"watts":20,"seconds":60}}')
    assert c.decode_config(raw).plugs[0].departure_at is None


def test_config_departure_round_trip():
    cfg = c.Config(plugs=(c.PlugConfig("a", "p", "d", "n", DEP),))
    assert c.decode_config(c.encode(cfg)).plugs[0].departure_at == DEP
    assert json.loads(c.encode(cfg))["plugs"][0]["departure_at"] == "2026-12-02T08:00:00Z"


@pytest.mark.parametrize("synced", [True, False, None])
def test_state_new_fields_round_trip_and_optional(synced):
    ex = json.loads(json.dumps(STATE_EXAMPLE))
    ex["plugs"][0]["schedule_synced"] = synced
    ex["plugs"][0]["guard_at"] = None
    state = c.decode_state(json.dumps(ex).encode())
    assert state.plugs[0].schedule_synced is synced
    assert json.loads(c.encode(state)) == ex
    del ex["plugs"][0]["schedule_synced"], ex["plugs"][0]["guard_at"]
    old = c.decode_state(json.dumps(ex).encode())
    assert (old.plugs[0].schedule_synced, old.plugs[0].guard_at) == (None, None)


@pytest.mark.parametrize("dep", [DEP, None])
def test_book_command_round_trip_with_time_and_null(dep):
    command = c.Command("c", datetime(2026, 12, 1, 10, 0, tzinfo=UTC), "book",
                        plug="a", departure_at=dep)
    assert c.decode_command(c.encode(command)) == command
    assert json.loads(c.encode(command))["departure_at"] == (None if dep is None else c.to_iso(dep))


def test_book_command_without_departure_at_is_invalid():
    raw = b'{"v":1,"id":"c","sent_at":"2026-12-01T10:00:00Z","action":"book","plug":"a"}'
    with pytest.raises(c.ContractError):
        c.decode_command(raw)


def test_book_command_with_milliseconds_is_invalid():
    raw = (b'{"v":1,"id":"c","sent_at":"2026-12-01T10:00:00Z","action":"book","plug":"a",'
           b'"departure_at":"2026-12-02T08:00:00.000Z"}')
    with pytest.raises(c.ContractError):
        c.decode_command(raw)


def test_config_without_link_fields_reads_as_unlinked():
    raw = (b'{"v":1,"plugs":[{"id":"a","prefix":"p","device_id":"d","name":"n"}],'
           b'"low_power":{"watts":20,"seconds":60}}')
    plug = c.decode_config(raw).plugs[0]
    assert (plug.object_id, plug.follow_myweblog) == (None, True)


def test_config_link_round_trip():
    cfg = c.Config(plugs=(c.PlugConfig("a", "p", "d", "n", object_id=0, follow_myweblog=False),))
    back = c.decode_config(c.encode(cfg))
    assert back == cfg
    assert (back.plugs[0].object_id, back.plugs[0].follow_myweblog) == (0, False)


def test_state_next_departure_round_trip_and_optional():
    state = c.decode_state(json.dumps(STATE_EXAMPLE).encode())
    assert state.plugs[0].next_departure_at == datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    assert state.plugs[0].next_booking_id == 41
    ex = json.loads(json.dumps(STATE_EXAMPLE))
    del ex["plugs"][0]["next_departure_at"], ex["plugs"][0]["next_booking_id"]
    old = c.decode_state(json.dumps(ex).encode())
    assert (old.plugs[0].next_departure_at, old.plugs[0].next_booking_id) == (None, None)


@pytest.mark.parametrize("object_id", [7, 0, None])
def test_link_command_round_trip(object_id):
    command = c.Command("c", datetime(2026, 12, 1, 10, 0, tzinfo=UTC), "link",
                        plug="a", object_id=object_id, follow=False)
    assert c.decode_command(c.encode(command)) == command


@pytest.mark.parametrize("body", [
    '"object_id":true,"follow":true', '"object_id":-1,"follow":true',
    '"object_id":"7","follow":true', '"object_id":7,"follow":1', '"object_id":7',
    '"follow":true'])
def test_link_command_invalid(body):
    raw = ('{"v":1,"id":"c","sent_at":"2026-12-01T10:00:00Z","action":"link","plug":"a",'
           + body + '}').encode()
    with pytest.raises(c.ContractError):
        c.decode_command(raw)


def _myweblog_data(**kw):
    values = dict(
        last_attempt_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        next_at=datetime(2026, 12, 3, 9, 30, tzinfo=UTC),
        error=None,
        fetched_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        objects=(c.MwObject(0, "SE-XAA", "C172", True), c.MwObject(5, None, None, False)),
        bookings=(c.MwBooking(41, 0, datetime(2026, 12, 4, 8, 0, tzinfo=UTC),
                              "Test Pilot", "private"),
                  c.MwBooking(42, 5, datetime(2026, 12, 4, 9, 0, tzinfo=UTC), None, None)))
    values.update(kw)
    return c.MyweblogData(**values)


def test_myweblog_data_round_trip_with_results():
    data = _myweblog_data()
    assert c.decode_myweblog_data(c.encode(data)) == data
    assert json.loads(c.encode(data))["bookings"][0]["start_at"] == "2026-12-04T08:00:00Z"


@pytest.mark.parametrize("error", [None, "unauthorized", "unavailable"])
def test_myweblog_data_null_results_round_trip(error):
    data = _myweblog_data(error=error, fetched_at=None, objects=None, bookings=None)
    assert c.decode_myweblog_data(c.encode(data)) == data


def test_myweblog_data_rejects_bad_error_code():
    ex = json.loads(c.encode(_myweblog_data()))
    ex["error"] = "boom"
    with pytest.raises(c.ContractError):
        c.decode_myweblog_data(json.dumps(ex).encode())


def test_myweblog_constants():
    assert c.TOPIC_MYWEBLOG_DATA == "motorvarmare/myweblog/data"
    assert c.TOPIC_MYWEBLOG_ONLINE == "motorvarmare/myweblog/online"
    assert c.TOPIC_MYWEBLOG_FETCH == "motorvarmare/myweblog/fetch"
    assert c.MYWEBLOG_MQTT_CLIENT_ID == "motorvarmare-myweblog"
    assert c.FETCH_MIN_SECONDS == 60
