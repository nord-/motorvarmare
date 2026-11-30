import json
import random

import pytest
from helpers import load_fixture

from motorvarmare.core.shelly import (
    DeviceInfo,
    RpcCorrelator,
    ShellyError,
    SwitchConfig,
    is_switch_config_changed,
    parse_device_info,
    parse_get_status,
    parse_online,
    parse_switch_config,
    parse_switch_status,
    split_plug_topic,
)

DEVICE = "shellyoutdoorsg3-e4b063000001"


def _responses(name):
    """Reply frames (with result or error) from a recording, in order."""
    out = []
    for rec in load_fixture(name):
        if rec.topic == "rec/rpc":
            out.append(json.loads(rec.payload))
    return out


def _result(name, index):
    return _responses(name)[index]["result"]


def test_parse_get_status_from_recording():
    st = parse_get_status(_result("rpc", 0))
    assert st.switch is not None
    assert st.switch.output is False
    assert st.switch.apower == 0.0
    assert st.switch.timer_started_at is None
    assert isinstance(st.unixtime, int) or st.unixtime is None
    on = parse_get_status(_result("timer_expiry", 1))
    assert on.switch.output is True
    assert on.switch.timer_duration == 60.0
    assert on.switch.timer_started_at == pytest.approx(1795986567.54)
    assert isinstance(on.unixtime, int)
    assert parse_get_status({}).switch is None
    assert parse_get_status({"wifi": {"rssi": -61}}).rssi == -61
    assert parse_get_status({"wifi": {"rssi": True}}).rssi is None
    assert parse_get_status({"wifi": None}).rssi is None
    assert parse_get_status({"sys": {"unixtime": None}}).unixtime is None
    assert parse_get_status({"sys": {"unixtime": 1.5}}).unixtime is None
    with pytest.raises(ShellyError):
        parse_get_status([])  # type: ignore[arg-type]
    with pytest.raises(ShellyError):
        parse_get_status({"switch:0": "x"})


def test_parse_switch_status_with_and_without_timer():
    recs = [r for r in load_fixture("on_off") if r.topic.endswith("/status/switch:0")]
    on = parse_switch_status(json.loads(recs[0].payload))
    off = parse_switch_status(json.loads(recs[1].payload))
    assert on.output is True
    assert on.timer_started_at == pytest.approx(1795986510.40)
    assert on.timer_duration == 28800.0
    assert off.output is False
    assert off.timer_started_at is None and off.timer_duration is None
    # null fields and wrong types are treated as missing
    s = parse_switch_status({"output": True, "apower": None,
                             "timer_started_at": "x", "timer_duration": True})
    assert s == parse_switch_status({"output": True})
    assert s.apower is None
    with pytest.raises(ShellyError):
        parse_switch_status({"output": 1})
    with pytest.raises(ShellyError):
        parse_switch_status({})
    with pytest.raises(ShellyError):
        parse_switch_status("x")  # type: ignore[arg-type]


def test_parse_switch_config():
    cfg = parse_switch_config(_result("rpc", 1))
    assert cfg == SwitchConfig(auto_off=True, auto_off_delay=28800.0)
    for bad in ({}, {"auto_off": 1, "auto_off_delay": 5.0},
                {"auto_off": True, "auto_off_delay": True},
                {"auto_off": True, "auto_off_delay": "5"}, []):
        with pytest.raises(ShellyError):
            parse_switch_config(bad)  # type: ignore[arg-type]


def test_parse_device_info():
    info = parse_device_info(_result("rpc", 2))
    assert info == DeviceInfo(id=DEVICE, model="S3PL-20112EU", ver="2.2.0")
    for bad in ({}, {"id": DEVICE, "model": "x"}, {"id": 1, "model": "x", "ver": "1"},
                {"id": "", "model": "x", "ver": "1"}):
        with pytest.raises(ShellyError):
            parse_device_info(bad)  # type: ignore[arg-type]


def test_parse_online_true_false_garbage():
    recs = load_fixture("reboot")
    values = [parse_online(r.payload) for r in recs if r.topic.endswith("/online")]
    assert False in values and True in values
    assert parse_online(b"true") is True
    assert parse_online(b"false") is False
    for junk in (b"", b"1", b"TRUE", b"null", b"\xff\xfe", b"{}", b"truee"):
        assert parse_online(junk) is None


def test_split_plug_topic_rejects_nested_and_own():
    assert split_plug_topic("shellyflyg1-e4b063000001/online") == (
        "shellyflyg1-e4b063000001", "online")
    assert split_plug_topic("p/status/switch:0") == ("p", "status/switch:0")
    assert split_plug_topic("p/events/rpc") == ("p", "events/rpc")
    for bad in ("a/b/online", "a/b/status/switch:0", "motorvarmare/online",
                "motorvarmare-core/status/switch:0", "a/b/events/rpc", "p/status/sys",
                "p/status/switch:1", "p/rpc", "online", "/online", "p/online/x", ""):
        assert split_plug_topic(bad) is None


def test_switch_config_changed_from_recording():
    events = [json.loads(r.payload) for r in load_fixture("timer_expiry")
              if r.topic.endswith("/events/rpc")]
    hits = [e for e in events if is_switch_config_changed(e)]
    assert len(hits) == 1
    assert hits[0]["params"]["events"][0]["cfg_rev"] == 20


def test_switch_config_changed_ignores_other_events():
    other = {"method": "NotifyEvent", "params": {"events": [
        {"component": "mqtt", "event": "config_changed"},
        {"component": "switch:0", "event": "toggle"}]}}
    for junk in (other, {"method": "NotifyStatus", "params": {}}, [], "x", None,
                 {"method": "NotifyEvent", "params": {"events": "x"}},
                 {"method": "NotifyEvent", "params": {"events": [None, 1]}}):
        assert not is_switch_config_changed(junk)


def test_correlator_ids_start_random():
    a = RpcCorrelator("motorvarmare-core", random.Random(1))
    b = RpcCorrelator("motorvarmare-core", random.Random(2))
    ta, pa, ia = a.request("pfx", "Shelly.GetStatus", None, DEVICE)
    _, _, ib = b.request("pfx", "Shelly.GetStatus", None, DEVICE)
    assert ia != ib
    assert 1 <= ia < 2**31
    assert ta == "pfx/rpc"
    assert json.loads(pa) == {"id": ia, "src": "motorvarmare-core",
                              "method": "Shelly.GetStatus"}
    _, p2, i2 = a.request("pfx", "Switch.Set", {"id": 0, "on": True}, DEVICE)
    assert i2 == ia + 1
    assert json.loads(p2)["params"] == {"id": 0, "on": True}
    _, p3, _ = a.request("pfx", "Shelly.GetStatus", {}, DEVICE)
    assert "params" not in json.loads(p3)


def test_correlator_id_wraps():
    class Rng(random.Random):
        def randrange(self, *a, **k):
            return 2**31 - 1

    c = RpcCorrelator("s", Rng())
    ids = [c.request("p", "m", None, None)[2] for _ in range(3)]
    assert ids == [2**31 - 1, 1, 2]


def test_correlator_ignores_request_frames():
    c = RpcCorrelator("rec", random.Random(0))
    _, payload, rid = c.request("pfx", "Shelly.GetStatus", None, DEVICE)
    # the request itself (no result/error) and other frames are not replies
    assert c.match(payload) is None
    notify = {"id": rid, "src": DEVICE, "method": "NotifyStatus", "params": {}}
    assert c.match(json.dumps(notify).encode()) is None
    for junk in (b"", b"[]", b"\xff", b'{"id":"x","result":{}}', b'{"result":{}}',
                 json.dumps({"id": rid + 1, "src": DEVICE, "result": {}}).encode(),
                 json.dumps({"id": True, "src": DEVICE, "result": {}}).encode(),
                 json.dumps({"id": rid, "src": DEVICE, "result": 5}).encode()):
        assert c.match(junk) is None
    # still pending
    ok = json.dumps({"id": rid, "src": DEVICE, "result": {"a": 1}}).encode()
    resp = c.match(ok)
    assert resp is not None and resp.result == {"a": 1} and resp.error is None
    assert c.match(ok) is None  # removed after a hit


def test_correlator_rejects_wrong_src():
    c = RpcCorrelator("rec", random.Random(0))
    _, _, rid = c.request("pfx", "Shelly.GetStatus", None, DEVICE)
    wrong = json.dumps({"id": rid, "src": "annan", "result": {}}).encode()
    assert c.match(wrong) is None
    missing = json.dumps({"id": rid, "result": {}}).encode()
    assert c.match(missing) is None
    right = json.dumps({"id": rid, "src": DEVICE, "result": {}}).encode()
    assert c.match(right) is not None
    # without an expected src any src is accepted
    _, _, rid2 = c.request("pfx", "Shelly.GetDeviceInfo", None, None)
    assert c.match(json.dumps({"id": rid2, "src": "x", "result": {}}).encode())


def test_correlator_error_frame_matched():
    c = RpcCorrelator("rec", random.Random(0))
    _, _, rid = c.request("pfx", "Switch.Set", {"id": 5, "on": True}, DEVICE)
    frame = {"id": rid, "src": DEVICE, "dst": "rec",
             "error": {"code": -105, "message": "Argument 'id', value 5 not found!"}}
    resp = c.match(json.dumps(frame).encode())
    assert resp is not None and resp.result is None
    assert resp.error["code"] == -105 and resp.id == rid and resp.src == DEVICE
    # recorded frame
    rec = _responses("rpc")[-1]
    c2 = RpcCorrelator("rec", random.Random(0))
    c2._pending[rec["id"]] = rec["src"]
    got = c2.match(json.dumps(rec).encode())
    assert got is not None and got.error["code"] == -105
    c.cancel(rid)
    c.cancel(rid)  # idempotent
