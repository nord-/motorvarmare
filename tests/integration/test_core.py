"""`core` against a real Mosquitto and the Shelly simulator."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from integration.broker import Collector, connect, dev_passwords, unique_id, wait_until
from motorvarmare.booking import WINDOW_SECONDS, timespec, window
from motorvarmare.contracts import (
    TOPIC_COMMAND, TOPIC_CONFIG, TOPIC_STATE, Command, decode_config, decode_reply,
    decode_state, encode, reply_topic)

pytestmark = pytest.mark.integration


class App:
    """Plays `web`: reads `state`/`config` and sends commands."""

    def __init__(self, broker):
        self.client = connect(broker, "web", dev_passwords()["web"], unique_id("web-test"))
        self.state_msgs = Collector(self.client, TOPIC_STATE)
        self.config_msgs = Collector(self.client, TOPIC_CONFIG)
        self.replies = Collector(self.client, "motorvarmare/reply/#")

    def state(self):
        payloads = [p for p in self.state_msgs.payloads() if p]
        return decode_state(payloads[-1]) if payloads else None

    def config(self):
        payloads = [p for p in self.config_msgs.payloads() if p]
        return decode_config(payloads[-1]) if payloads else None

    def wait_state(self, pred, timeout=10.0):
        found = []

        def check():
            s = self.state()
            if s is not None and pred(s):
                found.append(s)
                return True
            return False

        assert wait_until(check, timeout), f"the state never became right: {self.state()}"
        return found[-1]

    def command(self, action, timeout=10.0, **fields):
        cmd = Command(str(uuid.uuid4()), datetime.now(UTC), action, **fields)
        self.client.publish(TOPIC_COMMAND, encode(cmd), qos=1).wait_for_publish(5)
        topic = reply_topic(cmd.id)
        assert wait_until(lambda: self.replies.payloads(topic), timeout), f"no reply to {action}"
        return decode_reply(self.replies.payloads(topic)[0])

    def discovered(self, sim):
        s = self.state()
        return [d for d in (s.discovered if s else ()) if d.prefix.startswith(sim.base)]

    def adopt(self, sim, prefix, name):
        self.wait_state(lambda s: any(d.prefix == prefix for d in s.discovered))
        reply = self.command("adopt", prefix=prefix, name=name)
        assert reply.ok, reply
        cfg = self.config()
        return next(p.id for p in cfg.plugs if p.prefix == prefix)

    def plug(self, plug_id, state=None):
        s = state or self.state()
        return next((p for p in s.plugs if p.id == plug_id), None) if s else None


@pytest.fixture
def app(broker):
    return App(broker)


def test_discovers_sim_plugs(core_proc, sim, app):
    assert wait_until(lambda: len(app.discovered(sim)) == 4, 10), core_proc.log()
    prefixes = {d.prefix for d in app.discovered(sim)}
    assert prefixes == set(sim.prefixes)
    assert any(p.endswith("-flyg-0004") for p in prefixes)
    assert all(d.model == "S3PL-20112EU" for d in app.discovered(sim))


def test_adopt_then_on_via_command(core_proc, sim, app):
    prefix = sim.prefixes[0]
    plug_id = app.adopt(sim, prefix, "SE-ABC")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None and p.reachable)
    assert prefix not in {d.prefix for d in app.state().discovered}

    reply = app.command("on", plug=plug_id)
    assert reply.ok, reply
    assert app.plug(plug_id).output is True  # published before the reply
    assert sim.get(prefix)["output"] is True

    assert app.command("off", plug=plug_id).ok
    assert sim.get(prefix)["output"] is False
    app.wait_state(lambda s: app.plug(plug_id, s).output is False)


def test_silent_plug_becomes_unreachable(core_proc, sim, app):
    prefix = sim.prefixes[1]
    plug_id = app.adopt(sim, prefix, "Tyst")
    app.wait_state(lambda s: app.plug(plug_id, s) is not None and app.plug(plug_id, s).reachable)
    sim.set_mode(prefix, "silent")
    # PLUG_SILENCE_SECONDS + PLUG_REPLY_SECONDS = 4 s, plus margin.
    app.wait_state(lambda s: app.plug(plug_id, s).reachable is False, timeout=10)
    assert app.command("on", plug=plug_id).error == "unreachable"

    sim.set_mode(prefix, "normal")
    app.wait_state(lambda s: app.plug(plug_id, s).reachable is True, timeout=10)


def test_restart_core_restores_contact(core_proc, sim, app):
    prefix = sim.prefixes[3]  # prefix and device id differ
    device_id = sim.device_id(prefix)
    assert device_id != prefix
    plug_id = app.adopt(sim, prefix, "Flyg 4")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None and p.reachable and p.fw)
    connects = sim.get(prefix)["connects"]

    core_proc.restart()
    app.state_msgs.messages.clear()
    s = app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                       and p.reachable and p.fw == "2.2.0", timeout=10)
    assert app.plug(plug_id, s).name == "Flyg 4"
    cfg = app.config()
    assert [(p.prefix, p.device_id) for p in cfg.plugs] == [(prefix, device_id)]
    assert sim.get(prefix)["connects"] == connects  # the simulator did not reconnect


def test_auto_off_off_reported(core_proc, sim, app):
    prefix = sim.prefixes[2]
    sim.set_mode(prefix, "auto_off_off")
    plug_id = app.adopt(sim, prefix, "Utan timer")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                   and p.reachable and p.auto_off_ok is False)
    assert app.command("on", plug=plug_id).ok
    assert sim.get(prefix)["output"] is True

    other = app.adopt(sim, sim.prefixes[0], "Med timer")
    app.wait_state(lambda s: (p := app.plug(other, s)) is not None and p.auto_off_ok is True)


def test_adopt_configures_plug(core_proc, sim, app):
    prefix = sim.prefixes[0]
    before = sim.get(prefix)["config"]
    assert before["cloud"]["enable"] is True
    assert before["mqtt"]["status_ntf"] is False

    app.adopt(sim, prefix, "Flyg 1")

    def configured():
        c = sim.get(prefix)["config"]
        return (c["cloud"]["enable"] is False and c["mqtt"]["status_ntf"] is True
                and c["mqtt"]["rpc_ntf"] is True and c["ble"]["enable"] is False
                and c["wifi"]["ap"]["enable"] is False
                and c["switch:0"]["auto_off"] is True
                and c["switch:0"]["auto_off_delay"] == 28800
                and c["switch:0"]["initial_state"] == "restore_last"
                and c["sys"].get("location", {}).get("tz") == "Europe/Stockholm"
                and c["sys"]["device"]["name"] == "Flyg 1")

    assert wait_until(configured, 10), (sim.get(prefix)["config"], core_proc.log())
    after = sim.get(prefix)["config"]
    assert after["mqtt"]["topic_prefix"] == before["mqtt"]["topic_prefix"]
    assert after["mqtt"]["client_id"] == before["mqtt"]["client_id"]
    # Unadopted plugs are not configured.
    assert sim.get(sim.prefixes[1])["config"]["cloud"]["enable"] is True
    assert wait_until(lambda: "configuration changed: MQTT.SetConfig, Switch.SetConfig, "
                      "Cloud.SetConfig, BLE.SetConfig, WiFi.SetConfig, Sys.SetConfig"
                      in core_proc.log(), 5), core_proc.log()


def _core_jobs(sim, prefix):
    jobs = sim.get(prefix)["jobs"]
    assert jobs[0]["id"] == 1  # the factory job is never touched
    return jobs[1:]


def test_book_puts_job_in_plug(core_proc, sim, app):
    prefix = sim.prefixes[0]
    plug_id = app.adopt(sim, prefix, "Flyg 1")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None and p.reachable)

    departure = (datetime.now(UTC) + timedelta(hours=6)).replace(microsecond=0)
    start = window(departure).start
    reply = app.command("book", plug=plug_id, departure_at=departure)
    assert reply.ok, reply

    assert wait_until(lambda: len(_core_jobs(sim, prefix)) == 1, 10), (
        sim.get(prefix)["jobs"], core_proc.log())
    (job,) = _core_jobs(sim, prefix)
    assert job["timespec"] == timespec(start)
    assert job["calls"][0]["method"] == "Switch.Set"
    assert job["calls"][0]["params"]["toggle_after"] == WINDOW_SECONDS == 21600

    s = app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                       and p.next_on_at == start and p.schedule_synced is True)
    assert app.plug(plug_id, s).next_on_at == start


def test_remove_booking_deletes_job(core_proc, sim, app):
    prefix = sim.prefixes[0]
    plug_id = app.adopt(sim, prefix, "Flyg 1")
    app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None and p.reachable)
    departure = (datetime.now(UTC) + timedelta(hours=6)).replace(microsecond=0)
    assert app.command("book", plug=plug_id, departure_at=departure).ok
    assert wait_until(lambda: len(_core_jobs(sim, prefix)) == 1, 10), core_proc.log()

    assert app.command("book", plug=plug_id, departure_at=None).ok

    assert wait_until(lambda: not _core_jobs(sim, prefix), 10), (
        sim.get(prefix)["jobs"], core_proc.log())
    assert sim.get(prefix)["jobs"][0]["id"] == 1
    s = app.wait_state(lambda s: (p := app.plug(plug_id, s)) is not None
                       and p.next_on_at is None and p.schedule_synced is True)
    assert app.plug(plug_id, s).next_on_at is None
