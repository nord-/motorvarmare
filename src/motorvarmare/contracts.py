"""Message contracts between `core` and `web` (JSON over MQTT)."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SCHEMA_VERSION = 1

TOPIC_STATE = "motorvarmare/state"
TOPIC_CONFIG = "motorvarmare/config"
TOPIC_CORE_ONLINE = "motorvarmare/core/online"
TOPIC_COMMAND = "motorvarmare/command"
TOPIC_MYWEBLOG_DATA = "motorvarmare/myweblog/data"
TOPIC_MYWEBLOG_ONLINE = "motorvarmare/myweblog/online"
TOPIC_MYWEBLOG_FETCH = "motorvarmare/myweblog/fetch"

CORE_CLIENT_ID = "motorvarmare-core"
WEB_CLIENT_ID = "motorvarmare-web"
MYWEBLOG_MQTT_CLIENT_ID = "motorvarmare-myweblog"
FETCH_MIN_SECONDS = 60
CORE_RPC_TOPIC = "motorvarmare-core/rpc"


def reply_topic(command_id: str) -> str:
    return f"motorvarmare/reply/{command_id}"


ERROR_MESSAGES: dict[str, str] = {
    "invalid": "Something went wrong – try again",
    "unknown_plug": "The plug no longer exists – reload the page",
    "unreachable": "The plug has no contact",
    "timeout": "The plug did not respond",
    "stale": "Control is not responding right now",
    "internal": "Something went wrong – try again",
}

ACTION_FIELDS: dict[str, frozenset[str]] = {
    "on": frozenset({"plug"}),
    "off": frozenset({"plug"}),
    "remove": frozenset({"plug"}),
    "rename": frozenset({"plug", "name"}),
    "reorder": frozenset({"order"}),
    "adopt": frozenset({"prefix", "name"}),
    "book": frozenset({"plug", "departure_at"}),
    "link": frozenset({"plug", "object_id", "follow"}),
}


class ContractError(ValueError):
    """The message does not follow the contract."""


@dataclass(frozen=True)
class PlugConfig:
    id: str
    prefix: str
    device_id: str
    name: str
    departure_at: datetime | None = None
    object_id: int | None = None
    follow_myweblog: bool = True


@dataclass(frozen=True)
class LowPower:
    watts: float = 20
    seconds: float = 60


@dataclass(frozen=True)
class Config:
    plugs: tuple[PlugConfig, ...] = ()
    low_power: LowPower = field(default_factory=LowPower)


@dataclass(frozen=True)
class PlugStatus:
    id: str
    name: str
    reachable: bool
    output: bool | None
    apower: float | None
    low_power: bool
    auto_off_ok: bool | None
    auto_off_delay: int | None
    auto_off_at: datetime | None
    next_on_at: datetime | None
    rssi: int | None
    last_seen: datetime | None
    fw: str | None
    schedule_synced: bool | None = None
    guard_at: datetime | None = None
    next_departure_at: datetime | None = None
    next_booking_id: int | None = None


@dataclass(frozen=True)
class Discovered:
    prefix: str
    model: str
    first_seen: datetime


@dataclass(frozen=True)
class State:
    published_at: datetime
    plugs: tuple[PlugStatus, ...] = ()
    discovered: tuple[Discovered, ...] = ()


@dataclass(frozen=True)
class Command:
    id: str
    sent_at: datetime
    action: str
    plug: str | None = None
    name: str | None = None
    order: tuple[str, ...] | None = None
    prefix: str | None = None
    departure_at: datetime | None = None
    object_id: int | None = None
    follow: bool | None = None


@dataclass(frozen=True)
class Reply:
    ok: bool
    error: str | None = None
    message: str | None = None

    @classmethod
    def error_of(cls, code: str, message: str | None = None) -> "Reply":
        return cls(ok=False, error=code, message=message or ERROR_MESSAGES[code])


MYWEBLOG_ERRORS = frozenset({"unauthorized", "unavailable"})


@dataclass(frozen=True)
class MwObject:
    id: int
    registration: str | None
    type_designator: str | None
    active: bool


@dataclass(frozen=True)
class MwBooking:
    id: int
    object_id: int
    start_at: datetime
    booker: str | None
    booking_type: str | None


@dataclass(frozen=True)
class MyweblogData:
    last_attempt_at: datetime
    next_at: datetime
    error: str | None
    fetched_at: datetime | None
    objects: tuple[MwObject, ...] | None
    bookings: tuple[MwBooking, ...] | None


def to_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(s: Any) -> datetime:
    if not isinstance(s, str):
        raise ContractError(f"Invalid time: {s!r}")
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as e:
        raise ContractError(f"Invalid time: {s!r}") from e


def _iso_or_none(dt: datetime | None) -> str | None:
    return None if dt is None else to_iso(dt)


def _plain(obj: Any) -> dict[str, Any]:
    if isinstance(obj, Config):
        return {
            "plugs": [{"id": p.id, "prefix": p.prefix, "device_id": p.device_id, "name": p.name,
                       "departure_at": _iso_or_none(p.departure_at),
                       "object_id": p.object_id, "follow_myweblog": p.follow_myweblog}
                      for p in obj.plugs],
            "low_power": {"watts": obj.low_power.watts, "seconds": obj.low_power.seconds},
        }
    if isinstance(obj, State):
        return {
            "published_at": to_iso(obj.published_at),
            "plugs": [{
                "id": p.id, "name": p.name, "reachable": p.reachable, "output": p.output,
                "apower": p.apower, "low_power": p.low_power,
                "auto_off_ok": p.auto_off_ok, "auto_off_delay": p.auto_off_delay,
                "auto_off_at": _iso_or_none(p.auto_off_at),
                "next_on_at": _iso_or_none(p.next_on_at),
                "rssi": p.rssi, "last_seen": _iso_or_none(p.last_seen), "fw": p.fw,
                "schedule_synced": p.schedule_synced, "guard_at": _iso_or_none(p.guard_at),
                "next_departure_at": _iso_or_none(p.next_departure_at),
                "next_booking_id": p.next_booking_id,
            } for p in obj.plugs],
            "discovered": [{"prefix": d.prefix, "model": d.model,
                            "first_seen": to_iso(d.first_seen)} for d in obj.discovered],
        }
    if isinstance(obj, Command):
        out: dict[str, Any] = {"id": obj.id, "sent_at": to_iso(obj.sent_at), "action": obj.action}
        for name in sorted(ACTION_FIELDS.get(obj.action, ())):
            value = getattr(obj, name)
            if name == "order" and value is not None:
                value = list(value)
            elif name == "departure_at":
                value = _iso_or_none(value)
            out[name] = value
        return out
    if isinstance(obj, MyweblogData):
        return {
            "last_attempt_at": to_iso(obj.last_attempt_at), "next_at": to_iso(obj.next_at),
            "error": obj.error, "fetched_at": _iso_or_none(obj.fetched_at),
            "objects": None if obj.objects is None else [
                {"id": o.id, "registration": o.registration,
                 "type_designator": o.type_designator, "active": o.active}
                for o in obj.objects],
            "bookings": None if obj.bookings is None else [
                {"id": b.id, "object_id": b.object_id, "start_at": to_iso(b.start_at),
                 "booker": b.booker, "booking_type": b.booking_type}
                for b in obj.bookings],
        }
    if isinstance(obj, Reply):
        out = {"ok": obj.ok}
        if obj.error is not None:
            out["error"] = obj.error
        if obj.message is not None:
            out["message"] = obj.message
        return out
    raise TypeError(f"Cannot encode {type(obj).__name__}")


def encode(obj: Config | State | Command | Reply | MyweblogData) -> bytes:
    return json.dumps({"v": SCHEMA_VERSION, **_plain(obj)}, separators=(",", ":")).encode()


# --- decoding ---------------------------------------------------------------

def _load(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        raise ContractError(f"Invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise ContractError("The message is not an object")
    if data.get("v") != SCHEMA_VERSION or isinstance(data.get("v"), bool):
        raise ContractError(f"Unknown version: {data.get('v')!r}")
    return data


def _get(d: dict[str, Any], key: str, types: tuple[type, ...], *, nullable: bool = False,
         required: bool = True) -> Any:
    if key not in d:
        if required:
            raise ContractError(f"Missing field: {key}")
        return None
    value = d[key]
    if value is None:
        if nullable:
            return None
        raise ContractError(f"The field {key} must not be null")
    if isinstance(value, bool) and bool not in types:
        raise ContractError(f"Wrong type for {key}")
    if not isinstance(value, types):
        raise ContractError(f"Wrong type for {key}")
    return value


def _list(d: dict[str, Any], key: str) -> list[dict[str, Any]]:
    items = _get(d, key, (list,))
    if not all(isinstance(i, dict) for i in items):
        raise ContractError(f"Wrong type in {key}")
    return items


def _time(d: dict[str, Any], key: str, *, nullable: bool = False,
          required: bool = True) -> datetime | None:
    value = _get(d, key, (str,), nullable=nullable, required=required)
    return None if value is None else from_iso(value)


_NUM = (int, float)


def _object_id(d: dict[str, Any], *, required: bool) -> int | None:
    value = _get(d, "object_id", (int,), nullable=True, required=required)
    if value is not None and value < 0:
        raise ContractError("object_id must not be negative")
    return value


def decode_config(raw: bytes) -> Config:
    d = _load(raw)
    plugs = tuple(
        PlugConfig(_get(p, "id", (str,)), _get(p, "prefix", (str,)),
                   _get(p, "device_id", (str,)), _get(p, "name", (str,)),
                   _time(p, "departure_at", nullable=True, required=False),
                   _object_id(p, required=False),
                   _get(p, "follow_myweblog", (bool,), required=False) in (True, None))
        for p in _list(d, "plugs"))
    lp = _get(d, "low_power", (dict,))
    return Config(plugs, LowPower(_get(lp, "watts", _NUM), _get(lp, "seconds", _NUM)))


def decode_state(raw: bytes) -> State:
    d = _load(raw)
    plugs = tuple(PlugStatus(
        id=_get(p, "id", (str,)),
        name=_get(p, "name", (str,)),
        reachable=_get(p, "reachable", (bool,)),
        output=_get(p, "output", (bool,), nullable=True),
        apower=_get(p, "apower", _NUM, nullable=True),
        low_power=_get(p, "low_power", (bool,)),
        auto_off_ok=_get(p, "auto_off_ok", (bool,), nullable=True),
        auto_off_delay=_get(p, "auto_off_delay", _NUM, nullable=True),
        auto_off_at=_time(p, "auto_off_at", nullable=True),
        next_on_at=_time(p, "next_on_at", nullable=True),
        rssi=_get(p, "rssi", _NUM, nullable=True),
        last_seen=_time(p, "last_seen", nullable=True),
        fw=_get(p, "fw", (str,), nullable=True),
        schedule_synced=_get(p, "schedule_synced", (bool,), nullable=True, required=False),
        guard_at=_time(p, "guard_at", nullable=True, required=False),
        next_departure_at=_time(p, "next_departure_at", nullable=True, required=False),
        next_booking_id=_get(p, "next_booking_id", (int,), nullable=True, required=False),
    ) for p in _list(d, "plugs"))
    discovered = tuple(
        Discovered(_get(x, "prefix", (str,)), _get(x, "model", (str,)), _time(x, "first_seen"))
        for x in _list(d, "discovered"))
    return State(_time(d, "published_at"), plugs, discovered)


def decode_command(raw: bytes) -> Command:
    d = _load(raw)
    action = _get(d, "action", (str,))
    if action not in ACTION_FIELDS:
        raise ContractError(f"Unknown action: {action}")
    values: dict[str, Any] = {}
    for name in ACTION_FIELDS[action]:
        if name == "order":
            order = _get(d, "order", (list,))
            if not all(isinstance(i, str) for i in order):
                raise ContractError("Wrong type in order")
            values["order"] = tuple(order)
        elif name == "departure_at":
            values[name] = _time(d, name, nullable=True)
        elif name == "object_id":
            values[name] = _object_id(d, required=True)
        elif name == "follow":
            values[name] = _get(d, name, (bool,))
        else:
            values[name] = _get(d, name, (str,))
    return Command(_get(d, "id", (str,)), _time(d, "sent_at"), action, **values)


def decode_reply(raw: bytes) -> Reply:
    d = _load(raw)
    return Reply(
        ok=_get(d, "ok", (bool,)),
        error=_get(d, "error", (str,), nullable=True, required=False),
        message=_get(d, "message", (str,), nullable=True, required=False),
    )


def decode_myweblog_data(raw: bytes) -> MyweblogData:
    d = _load(raw)
    error = _get(d, "error", (str,), nullable=True)
    if error is not None and error not in MYWEBLOG_ERRORS:
        raise ContractError(f"Unknown error code: {error}")
    fetched_at = _time(d, "fetched_at", nullable=True)
    if len({fetched_at is None, d.get("objects") is None, d.get("bookings") is None}) != 1:
        raise ContractError("fetched_at, objects and bookings must all be set or all be null")
    objects = bookings = None
    if fetched_at is not None:
        objects = tuple(_mw_object(o) for o in _list(d, "objects"))
        bookings = tuple(_mw_booking(b) for b in _list(d, "bookings"))
    return MyweblogData(_time(d, "last_attempt_at"), _time(d, "next_at"), error,
                        fetched_at, objects, bookings)


def _mw_object(o: dict[str, Any]) -> MwObject:
    return MwObject(_get(o, "id", (int,)), _get(o, "registration", (str,), nullable=True),
                    _get(o, "type_designator", (str,), nullable=True), _get(o, "active", (bool,)))


def _mw_booking(b: dict[str, Any]) -> MwBooking:
    return MwBooking(_get(b, "id", (int,)), _get(b, "object_id", (int,)), _time(b, "start_at"),
                     _get(b, "booker", (str,), nullable=True),
                     _get(b, "booking_type", (str,), nullable=True))
