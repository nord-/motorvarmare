"""ACL blocks in Mosquitto, even when the client picks a hostile client id.

A denied publish is silent in Mosquitto 2, so "denied" is tested like this: a
`core` listener subscribes to `#`. The sender first publishes the denied
message and then an allowed control message on the same connection.
Once the control message has arrived we know the denied one would have
arrived before it (Mosquitto delivers in order from the same connection).
"""

import pytest

from integration.broker import Collector, connect, dev_passwords, unique_id, wait_until

pytestmark = pytest.mark.integration

PASSWORDS = dev_passwords()
PREFIX = "shellyx-1"
WEB_IDS = ["motorvarmare-web", f"{PREFIX}/rpc", "motorvarmare/state"]
SHELLY_IDS = ["motorvarmare", "motorvarmare/command", PREFIX]


def client(broker, user, client_id=None):
    return connect(broker, user, PASSWORDS[user], client_id or unique_id(user))


def listener(broker):
    return Collector(client(broker, "core"), "#")


def publish_marked(sender, topic) -> bytes:
    payload = unique_id("x").encode()
    info = sender.publish(topic, payload, qos=1)
    info.wait_for_publish(5)
    assert info.is_published(), f"no PUBACK for {topic}"
    return payload


def assert_denied(broker, sender, topic, control_topic):
    seen = listener(broker)
    denied = publish_marked(sender, topic)
    control = publish_marked(sender, control_topic)
    assert wait_until(lambda: control in seen.payloads(control_topic)), broker.log()
    assert denied not in seen.payloads(), f"{topic} got through\n{broker.log()}"


def assert_allowed(broker, sender, topics):
    seen = listener(broker)
    for topic in topics:
        payload = publish_marked(sender, topic)
        assert wait_until(lambda: payload in seen.payloads(topic)), \
            f"{topic} did not arrive\n{broker.log()}"


def test_core_can_publish_anywhere(broker):
    assert_allowed(broker, client(broker, "core"), [
        f"{PREFIX}/rpc", f"{PREFIX}/command/switch:0", "motorvarmare/state",
        "motorvarmare/command", "motorvarmare/reply/abc", "godtyckligt/topic"])


@pytest.mark.parametrize("client_id", WEB_IDS)
def test_web_cannot_publish_plug_rpc(broker, client_id):
    web = client(broker, "web", client_id)
    assert_denied(broker, web, f"{PREFIX}/rpc", "motorvarmare/command")


@pytest.mark.parametrize("client_id", WEB_IDS)
def test_web_cannot_publish_state(broker, client_id):
    web = client(broker, "web", client_id)
    assert_denied(broker, web, "motorvarmare/state", "motorvarmare/command")


def test_web_can_publish_command(broker):
    assert_allowed(broker, client(broker, "web"), ["motorvarmare/command"])


@pytest.mark.parametrize("client_id", SHELLY_IDS)
@pytest.mark.parametrize("topic", ["motorvarmare/command", "motorvarmare/state"])
def test_shelly_cannot_publish_app_topics(broker, topic, client_id):
    shelly = client(broker, "shelly", client_id)
    assert_denied(broker, shelly, topic, f"{PREFIX}/status/switch:0")


@pytest.mark.parametrize("topic", [f"{PREFIX}/rpc", f"{PREFIX}/command/switch:0"])
def test_shelly_cannot_control_plugs(broker, topic):
    shelly = client(broker, "shelly", PREFIX)
    assert_denied(broker, shelly, topic, f"{PREFIX}/status/switch:0")


# The `+/…` rules would allow these unless `deny motorvarmare/#` came first:
# a client with the shelly account must not pose as a plug with the prefix
# `motorvarmare` (the spec requires the deny order to be tested here).
@pytest.mark.parametrize("topic", ["motorvarmare/status/switch:0",
                                   "motorvarmare/online",
                                   "motorvarmare/events/rpc"])
def test_shelly_deny_precedes_write_rules(broker, topic):
    shelly = client(broker, "shelly", PREFIX)
    assert_denied(broker, shelly, topic, f"{PREFIX}/status/switch:0")


@pytest.mark.parametrize("topic", ["motorvarmare/rpc", "motorvarmare/command/switch:0"])
def test_shelly_deny_precedes_read_rules(broker, topic):
    shelly = client(broker, "shelly", PREFIX)
    app = Collector(shelly, topic)
    rpc = Collector(shelly, f"{PREFIX}/rpc")
    core = client(broker, "core")
    denied = publish_marked(core, topic)
    control = publish_marked(core, f"{PREFIX}/rpc")
    assert wait_until(lambda: control in rpc.payloads()), broker.log()
    assert denied not in app.payloads(), f"shelly read {topic}\n{broker.log()}"


def test_shelly_cannot_read_commands(broker):
    shelly = client(broker, "shelly", PREFIX)
    app = Collector(shelly, "motorvarmare/#")
    rpc = Collector(shelly, f"{PREFIX}/rpc")
    core = client(broker, "core")
    command = publish_marked(core, "motorvarmare/command")
    control = publish_marked(core, f"{PREFIX}/rpc")
    assert wait_until(lambda: control in rpc.payloads()), broker.log()
    assert command not in app.payloads(), f"shelly read the command\n{broker.log()}"


def test_shelly_can_publish_status_and_core_rpc(broker):
    assert_allowed(broker, client(broker, "shelly", PREFIX), [
        f"{PREFIX}/status/switch:0", f"{PREFIX}/online", "motorvarmare-core/rpc"])


def test_web_receives_state_but_not_plug_status(broker):
    web = client(broker, "web")
    everything = Collector(web, "#")
    status = Collector(web, f"{PREFIX}/status/switch:0")
    state = Collector(web, "motorvarmare/state")
    core = client(broker, "core")
    plug = publish_marked(core, f"{PREFIX}/status/switch:0")
    app = publish_marked(core, "motorvarmare/state")
    assert wait_until(lambda: app in state.payloads()), broker.log()
    assert plug not in everything.payloads() + status.payloads(), \
        f"web read plug status\n{broker.log()}"


def test_myweblog_cannot_publish_command(broker):
    myweblog = client(broker, "myweblog")
    assert_denied(broker, myweblog, "motorvarmare/command", "motorvarmare/myweblog/online")


def test_myweblog_cannot_publish_plug_rpc(broker):
    myweblog = client(broker, "myweblog")
    assert_denied(broker, myweblog, f"{PREFIX}/rpc", "motorvarmare/myweblog/online")


def test_myweblog_can_publish_data_and_online(broker):
    assert_allowed(broker, client(broker, "myweblog"),
                   ["motorvarmare/myweblog/data", "motorvarmare/myweblog/online"])


def test_web_can_publish_myweblog_fetch(broker):
    assert_allowed(broker, client(broker, "web"), ["motorvarmare/myweblog/fetch"])


def test_web_cannot_publish_myweblog_data(broker):
    web = client(broker, "web")
    assert_denied(broker, web, "motorvarmare/myweblog/data", "motorvarmare/command")


def test_shelly_cannot_read_myweblog_data(broker):
    shelly = client(broker, "shelly", PREFIX)
    data = Collector(shelly, "motorvarmare/myweblog/data")
    rpc = Collector(shelly, f"{PREFIX}/rpc")
    core = client(broker, "core")
    secret = publish_marked(core, "motorvarmare/myweblog/data")
    control = publish_marked(core, f"{PREFIX}/rpc")
    assert wait_until(lambda: control in rpc.payloads()), broker.log()
    assert secret not in data.payloads(), f"shelly read myweblog data\n{broker.log()}"
