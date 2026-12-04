import pytest

from motorvarmare.settings import (CoreSettings, MyweblogSettings, SettingsError, WebSettings,
                                    read_credential)


def creds(tmp_path, **files):
    for name, value in files.items():
        (tmp_path / name.replace("_", "-")).write_text(value, newline="")
    return str(tmp_path)


def web_env(tmp_path, **extra):
    d = creds(tmp_path, mqtt_password="pw\n", widget_password_hash="wh",
              admin_password_hash="ah", session_secret="sec")
    env = {"MQTT_HOST": "localhost", "MQTT_USER": "web",
           "WEB_PUBLIC_URL": "https://pi.example.ts.net", "CREDENTIALS_DIRECTORY": d}
    env.update(extra)
    return env


def test_credential_strips_crlf(tmp_path):
    creds(tmp_path, abc="abc\r\n")
    assert read_credential({"CREDENTIALS_DIRECTORY": str(tmp_path)}, "abc") == "abc"


def test_credential_missing_names_it(tmp_path):
    with pytest.raises(SettingsError, match="nope"):
        read_credential({"CREDENTIALS_DIRECTORY": str(tmp_path)}, "nope")
    with pytest.raises(SettingsError, match="nope"):
        read_credential({}, "nope")


def test_web_settings_missing_credential(tmp_path):
    env = web_env(tmp_path)
    (tmp_path / "widget-password-hash").unlink()
    with pytest.raises(SettingsError, match="widget-password-hash"):
        WebSettings.from_env(env)


def test_web_settings_defaults(tmp_path):
    s = WebSettings.from_env(web_env(tmp_path))
    assert (s.mqtt_host, s.mqtt_port, s.mqtt_user, s.mqtt_password) == (
        "localhost", 1883, "web", "pw")
    assert (s.widget_password_hash, s.admin_password_hash, s.session_secret) == (
        "wh", "ah", "sec")
    assert (s.host, s.port, s.cookie_secure, s.state_stale_seconds) == (
        "127.0.0.1", 8080, True, 90)
    assert s.public_url == "https://pi.example.ts.net"
    assert s.frame_ancestors == (
        "https://sites.google.com https://*.googleusercontent.com "
        "https://flygklubben.nu https://www.flygklubben.nu")


def test_secrets_not_read_from_env(tmp_path):
    env = web_env(tmp_path, MQTT_PASSWORD="fel", SESSION_SECRET="fel",
                  WIDGET_PASSWORD_HASH="fel")
    s = WebSettings.from_env(env)
    assert s.mqtt_password == "pw"
    assert s.session_secret == "sec"
    assert s.widget_password_hash == "wh"
    del env["CREDENTIALS_DIRECTORY"]
    with pytest.raises(SettingsError):
        WebSettings.from_env(env)


def test_core_settings_defaults(tmp_path):
    env = {"MQTT_HOST": "h", "MQTT_USER": "core",
           "CREDENTIALS_DIRECTORY": creds(tmp_path, mqtt_password="pw")}
    s = CoreSettings.from_env(env)
    assert (s.mqtt_host, s.mqtt_port, s.mqtt_user, s.mqtt_password) == ("h", 1883, "core", "pw")
    assert s.config_path.as_posix() == "/var/lib/motorvarmare/config.json"
    assert (s.plug_silence_seconds, s.plug_reply_seconds, s.state_publish_seconds) == (60, 30, 30)
    assert s.plug_auto_off_seconds == 28800
    env["STATE_DIRECTORY"] = str(tmp_path)
    env["PLUG_SILENCE_SECONDS"] = "5"
    s = CoreSettings.from_env(env)
    assert s.config_path == tmp_path / "config.json"
    assert s.plug_silence_seconds == 5


def test_missing_required_names_variable(tmp_path):
    env = web_env(tmp_path)
    for name in ("MQTT_HOST", "MQTT_USER", "WEB_PUBLIC_URL"):
        e = dict(env)
        del e[name]
        with pytest.raises(SettingsError, match=name):
            WebSettings.from_env(e)


@pytest.mark.parametrize("value,expected", [("false", False), ("0", False), ("true", True)])
def test_cookie_secure_false_parsed(tmp_path, value, expected):
    s = WebSettings.from_env(web_env(tmp_path, WEB_COOKIE_SECURE=value))
    assert s.cookie_secure is expected


def test_invalid_values_rejected(tmp_path):
    with pytest.raises(SettingsError, match="WEB_COOKIE_SECURE"):
        WebSettings.from_env(web_env(tmp_path, WEB_COOKIE_SECURE="kanske"))
    with pytest.raises(SettingsError, match="WEB_PORT"):
        WebSettings.from_env(web_env(tmp_path, WEB_PORT="abc"))


def test_plug_auto_off_seconds_setting(tmp_path):
    env = {"MQTT_HOST": "h", "MQTT_USER": "core",
           "CREDENTIALS_DIRECTORY": creds(tmp_path, mqtt_password="pw")}
    assert CoreSettings.from_env(env).plug_auto_off_seconds == 28800
    env["PLUG_AUTO_OFF_SECONDS"] = "21600"
    assert CoreSettings.from_env(env).plug_auto_off_seconds == 21600
    for bad in ("0", "-5", "abc", "nan", "inf", "-inf"):
        env["PLUG_AUTO_OFF_SECONDS"] = bad
        with pytest.raises(SettingsError, match="PLUG_AUTO_OFF_SECONDS"):
            CoreSettings.from_env(env)


def test_auto_off_shorter_than_window_refused(tmp_path):
    env = {"MQTT_HOST": "h", "MQTT_USER": "core",
           "CREDENTIALS_DIRECTORY": creds(tmp_path, mqtt_password="pw"),
           "PLUG_AUTO_OFF_SECONDS": "21599"}
    with pytest.raises(SettingsError, match="PLUG_AUTO_OFF_SECONDS"):
        CoreSettings.from_env(env)


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "0"])
def test_plug_silence_seconds_rejects_non_finite(tmp_path, bad):
    env = {"MQTT_HOST": "h", "MQTT_USER": "core",
           "CREDENTIALS_DIRECTORY": creds(tmp_path, mqtt_password="pw"),
           "PLUG_SILENCE_SECONDS": bad}
    with pytest.raises(SettingsError, match="PLUG_SILENCE_SECONDS"):
        CoreSettings.from_env(env)


def myweblog_env(tmp_path, **extra):
    d = creds(tmp_path, mqtt_password="pw\n", api_key="key\n")
    env = {"MQTT_HOST": "localhost", "MQTT_USER": "myweblog",
           "MYWEBLOG_CLIENT_ID": "client-1", "CREDENTIALS_DIRECTORY": d}
    env.update(extra)
    return env


def test_myweblog_settings_from_env(tmp_path):
    s = MyweblogSettings.from_env(myweblog_env(tmp_path))
    assert (s.mqtt_host, s.mqtt_port, s.mqtt_user, s.mqtt_password) == (
        "localhost", 1883, "myweblog", "pw")
    assert (s.client_id, s.api_key) == ("client-1", "key")
    assert s.base_url == "https://api.myweblog.se/main/v5"
    s = MyweblogSettings.from_env(myweblog_env(tmp_path, MYWEBLOG_BASE_URL="http://fake:8090"))
    assert s.base_url == "http://fake:8090"


def test_myweblog_settings_missing_client_id(tmp_path):
    env = myweblog_env(tmp_path)
    del env["MYWEBLOG_CLIENT_ID"]
    with pytest.raises(SettingsError, match="MYWEBLOG_CLIENT_ID"):
        MyweblogSettings.from_env(env)
