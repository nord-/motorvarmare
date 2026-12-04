"""Settings from environment variables. Secrets are read only from credential files."""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from motorvarmare.booking import WINDOW_SECONDS

DEFAULT_FRAME_ANCESTORS = (
    "https://sites.google.com https://*.googleusercontent.com "
    "https://flygklubben.nu https://www.flygklubben.nu"
)
DEFAULT_STATE_DIRECTORY = "/var/lib/motorvarmare"


class SettingsError(ValueError):
    """Missing or invalid setting."""


def read_credential(env: Mapping[str, str], name: str) -> str:
    directory = env.get("CREDENTIALS_DIRECTORY")
    if not directory:
        raise SettingsError(f"Credential {name} cannot be read: CREDENTIALS_DIRECTORY is missing")
    try:
        text = (Path(directory) / name).read_text(encoding="utf-8")
    except OSError as e:
        raise SettingsError(f"Credential {name} is missing or cannot be read: {e}") from e
    return text.removesuffix("\n").removesuffix("\r")


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SettingsError(f"The environment variable {name} is missing")
    return value


def _optional(env: Mapping[str, str], name: str, default: Any,
              parse: Callable[[str], Any]) -> Any:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        return parse(raw)
    except ValueError as e:
        raise SettingsError(f"Invalid value for {name}: {raw!r}") from e


def _bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in ("true", "1", "yes", "on"):
        return True
    if value in ("false", "0", "no", "off"):
        return False
    raise ValueError(raw)


def _port(raw: str) -> int:
    value = int(raw)
    if not 1 <= value <= 65535:
        raise ValueError(raw)
    return value


def _seconds(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(raw)
    return value


@dataclass(frozen=True)
class CoreSettings:
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_password: str
    config_path: Path
    plug_silence_seconds: float
    plug_reply_seconds: float
    state_publish_seconds: float
    plug_auto_off_seconds: float

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "CoreSettings":
        auto_off = _optional(env, "PLUG_AUTO_OFF_SECONDS", 28800, _seconds)
        if auto_off < WINDOW_SECONDS:
            raise SettingsError(
                f"PLUG_AUTO_OFF_SECONDS ({auto_off:g}) is shorter than the "
                f"{WINDOW_SECONDS} s heating window")
        return cls(
            mqtt_host=_required(env, "MQTT_HOST"),
            mqtt_port=_optional(env, "MQTT_PORT", 1883, _port),
            mqtt_user=_required(env, "MQTT_USER"),
            mqtt_password=read_credential(env, "mqtt-password"),
            config_path=Path(env.get("STATE_DIRECTORY") or DEFAULT_STATE_DIRECTORY) / "config.json",
            plug_silence_seconds=_optional(env, "PLUG_SILENCE_SECONDS", 60, _seconds),
            plug_reply_seconds=_optional(env, "PLUG_REPLY_SECONDS", 30, _seconds),
            state_publish_seconds=_optional(env, "STATE_PUBLISH_SECONDS", 30, _seconds),
            plug_auto_off_seconds=auto_off,
        )


@dataclass(frozen=True)
class WebSettings:
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_password: str
    widget_password_hash: str
    admin_password_hash: str
    session_secret: str
    public_url: str
    host: str
    port: int
    cookie_secure: bool
    frame_ancestors: str
    state_stale_seconds: float

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "WebSettings":
        return cls(
            mqtt_host=_required(env, "MQTT_HOST"),
            mqtt_port=_optional(env, "MQTT_PORT", 1883, _port),
            mqtt_user=_required(env, "MQTT_USER"),
            mqtt_password=read_credential(env, "mqtt-password"),
            widget_password_hash=read_credential(env, "widget-password-hash"),
            admin_password_hash=read_credential(env, "admin-password-hash"),
            session_secret=read_credential(env, "session-secret"),
            public_url=_required(env, "WEB_PUBLIC_URL"),
            host=env.get("WEB_HOST") or "127.0.0.1",
            port=_optional(env, "WEB_PORT", 8080, _port),
            cookie_secure=_optional(env, "WEB_COOKIE_SECURE", True, _bool),
            frame_ancestors=env.get("WEB_FRAME_ANCESTORS") or DEFAULT_FRAME_ANCESTORS,
            state_stale_seconds=_optional(env, "STATE_STALE_SECONDS", 90, _seconds),
        )


DEFAULT_MYWEBLOG_BASE_URL = "https://api.myweblog.se/main/v5"


@dataclass(frozen=True)
class MyweblogSettings:
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_password: str
    client_id: str
    api_key: str
    base_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "MyweblogSettings":
        return cls(
            mqtt_host=_required(env, "MQTT_HOST"),
            mqtt_port=_optional(env, "MQTT_PORT", 1883, _port),
            mqtt_user=_required(env, "MQTT_USER"),
            mqtt_password=read_credential(env, "mqtt-password"),
            client_id=_required(env, "MYWEBLOG_CLIENT_ID"),
            api_key=read_credential(env, "api-key"),
            base_url=env.get("MYWEBLOG_BASE_URL") or DEFAULT_MYWEBLOG_BASE_URL,
        )
