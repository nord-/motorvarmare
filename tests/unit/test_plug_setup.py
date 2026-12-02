import pytest

from motorvarmare.core.plug_setup import RpcCall, desired_calls, needs_reboot
from motorvarmare.core.shelly import ShellyError

NAME = "Flygplan 1"
TZ = "Europe/Stockholm"


def matching_config(**overrides):
    config = {
        "mqtt": {"enable": True, "server": "10.0.0.2:1883", "user": "shelly",
                 "client_id": "shellyflyg1", "topic_prefix": "shellyflyg1",
                 "status_ntf": True, "rpc_ntf": True},
        "switch:0": {"id": 0, "name": None, "auto_on": False, "auto_off": True,
                     "auto_off_delay": 28800.0, "initial_state": "restore_last"},
        "cloud": {"enable": False, "server": "wss://example"},
        "ble": {"enable": False},
        "wifi": {"ap": {"enable": False, "ssid": "x"}, "sta": {"ssid": "klubben"}},
        "sys": {"device": {"name": NAME, "mac": "AA"}, "location": {"tz": TZ}},
    }
    config.update(overrides)
    return config


def test_nothing_when_config_matches():
    assert desired_calls(matching_config(), NAME, 28800) == []


def test_only_deviating_fields_sent():
    config = matching_config(
        mqtt={"status_ntf": True, "rpc_ntf": False},
        **{"switch:0": {"auto_on": False, "auto_off": True,
                        "auto_off_delay": 3600.0, "initial_state": "restore_last"}},
        cloud={"enable": True},
        ble={"enable": True},
        wifi={"ap": {"enable": True}},
    )
    assert desired_calls(config, NAME, 28800) == [
        RpcCall("MQTT.SetConfig", {"config": {"rpc_ntf": True}}),
        RpcCall("Switch.SetConfig", {"id": 0, "config": {"auto_off_delay": 28800}}),
        RpcCall("Cloud.SetConfig", {"config": {"enable": False}}),
        RpcCall("BLE.SetConfig", {"config": {"enable": False}}),
        RpcCall("WiFi.SetConfig", {"config": {"ap": {"enable": False}}}),
    ]


def test_mqtt_setconfig_only_ntf_keys():
    config = matching_config(mqtt={
        "enable": False, "server": "annat:1883", "user": "annan",
        "client_id": "fel", "topic_prefix": "fel",
        "status_ntf": False, "rpc_ntf": False})
    (call,) = desired_calls(config, NAME, 28800)
    assert call.method == "MQTT.SetConfig"
    assert call.params == {"config": {"status_ntf": True, "rpc_ntf": True}}
    only_server = matching_config(mqtt={
        "server": "annat:1883", "user": "annan", "client_id": "fel",
        "status_ntf": True, "rpc_ntf": True})
    assert desired_calls(only_server, NAME, 28800) == []


def test_name_sent_when_different():
    expected = [RpcCall("Sys.SetConfig", {"config": {"device": {"name": NAME}}})]
    located = {"location": {"tz": TZ}}
    assert desired_calls(matching_config(sys={"device": {"name": "Gammalt"}, **located}),
                         NAME, 28800) == expected
    assert desired_calls(matching_config(sys={"device": {"name": None}, **located}),
                         NAME, 28800) == expected
    assert desired_calls(matching_config(), "Nytt namn", 28800) == [
        RpcCall("Sys.SetConfig", {"config": {"device": {"name": "Nytt namn"}}})]


def test_ble_without_enable_uses_rpc_flag():
    # Outdoor Plug S Gen3 answers BLE.GetConfig with only {"rpc": {"enable": ...}}.
    assert desired_calls(matching_config(ble={"rpc": {"enable": False}}),
                         NAME, 28800) == []
    assert desired_calls(matching_config(ble={"rpc": {"enable": True}}),
                         NAME, 28800) == [
        RpcCall("BLE.SetConfig", {"config": {"rpc": {"enable": False}}})]


def test_missing_component_skipped():
    config = matching_config()
    del config["ble"]
    config["cloud"] = {"enable": True}
    assert desired_calls(config, NAME, 28800) == [
        RpcCall("Cloud.SetConfig", {"config": {"enable": False}})]
    assert desired_calls({}, NAME, 28800) == []


def test_invalid_shape_raises():
    with pytest.raises(ShellyError):
        desired_calls([], NAME, 28800)
    with pytest.raises(ShellyError):
        desired_calls(matching_config(mqtt="fel"), NAME, 28800)
    with pytest.raises(ShellyError):
        desired_calls(matching_config(wifi={"ap": 1}), NAME, 28800)
    with pytest.raises(ShellyError):
        desired_calls(matching_config(sys={"device": []}), NAME, 28800)


def test_auto_off_seconds_from_argument():
    config = matching_config()
    assert desired_calls(config, NAME, 28800.0) == []
    assert desired_calls(config, NAME, 7200) == [
        RpcCall("Switch.SetConfig", {"id": 0, "config": {"auto_off_delay": 7200}})]
    config["switch:0"]["auto_off"] = False
    config["switch:0"]["initial_state"] = "on"
    (call,) = desired_calls(config, NAME, 28800)
    assert call.params == {"id": 0, "config": {"auto_off": True, "initial_state": "restore_last"}}


def test_initial_state_restore_last_wanted():
    config = matching_config()
    config["switch:0"]["initial_state"] = "off"
    (call,) = desired_calls(config, NAME, 28800)
    assert call == RpcCall("Switch.SetConfig", {"id": 0, "config": {"initial_state": "restore_last"}})


def test_location_tz_set_when_missing_or_different():
    wanted = [RpcCall("Sys.SetConfig", {"config": {"location": {"tz": TZ}}})]
    assert desired_calls(matching_config(sys={"device": {"name": NAME}}), NAME, 28800) == wanted
    assert desired_calls(matching_config(sys={"device": {"name": NAME}, "location": {}}),
                         NAME, 28800) == wanted
    assert desired_calls(matching_config(sys={"device": {"name": NAME}, "location": {"tz": "UTC"}}),
                         NAME, 28800) == wanted
    assert desired_calls(matching_config(), NAME, 28800) == []


def test_name_and_tz_merged_in_one_sys_call():
    assert desired_calls(matching_config(sys={"device": {"name": "Gammalt"}}), NAME, 28800) == [
        RpcCall("Sys.SetConfig", {"config": {"device": {"name": NAME}, "location": {"tz": TZ}}})]


def test_needs_reboot():
    assert needs_reboot({"restart_required": True}) is True
    assert needs_reboot({"restart_required": False}) is False
    assert needs_reboot({}) is False
    assert needs_reboot({"restart_required": "true"}) is False
