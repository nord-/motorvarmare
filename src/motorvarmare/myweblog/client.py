"""MyWeblog API client: objects and primary bookings. Logs nothing and never exposes bodies."""

import base64
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from motorvarmare.contracts import MwBooking, MwObject

TIMEOUT_SECONDS = 30.0
LOCAL_TZ = ZoneInfo("Europe/Stockholm")
PAGE_LIMIT = 500
KEEP_AFTER_START = timedelta(hours=1)

Transport = Callable[[urllib.request.Request, float], tuple[int, bytes]]


class FetchError(Exception):
    """`code` is `unauthorized` or `unavailable`; `detail` has only MyWeblog's code and request id."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code} ({detail})")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FetchResult:
    objects: tuple[MwObject, ...]
    bookings: tuple[MwBooking, ...]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx surfaces as an `HTTPError`, so the Authorization header never follows a redirect."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def default_transport(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read()


def _detail(body: bytes) -> str | None:
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    parts = []
    for key in ("code", "request_id"):
        value = parsed.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            parts.append(f"{key}={value}")
    return " ".join(parts) or None


class MyweblogClient:
    def __init__(self, base_url: str, client_id: str, api_key: str,
                 transport: Transport = default_transport) -> None:
        self._base = base_url.rstrip("/")
        self._basic = base64.b64encode(f"{client_id}:{api_key}".encode()).decode("ascii")
        self._transport = transport

    def fetch(self, now: datetime) -> FetchResult:
        token = self._token()
        objects = self._list(token, "objects", {"category_id": 0, "limit": PAGE_LIMIT})
        today = now.astimezone(LOCAL_TZ).date()
        bookings = self._list(token, "bookings", {
            "object_category_id": 0, "limit": PAGE_LIMIT,
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=7)).isoformat()})
        try:
            return FetchResult(tuple(_object(o) for o in objects), _bookings(bookings, now))
        except (KeyError, TypeError, AttributeError) as e:
            raise FetchError("unavailable") from e

    def _call(self, request: urllib.request.Request) -> Any:
        try:
            status, body = self._transport(request, TIMEOUT_SECONDS)
        except (OSError, http.client.HTTPException) as e:
            raise FetchError("unavailable") from e
        if status in (401, 403):
            raise FetchError("unauthorized", _detail(body))
        if not 200 <= status < 300:
            raise FetchError("unavailable", _detail(body))
        try:
            return json.loads(body)
        except ValueError as e:
            raise FetchError("unavailable") from e

    def _token(self) -> str:
        request = urllib.request.Request(
            f"{self._base}/oauth/token", data=b"grant_type=client_credentials", method="POST",
            headers={"Authorization": f"Basic {self._basic}", "Accept-Language": "en",
                     "Content-Type": "application/x-www-form-urlencoded"})
        reply = self._call(request)
        token = reply.get("access_token") if isinstance(reply, dict) else None
        if not isinstance(token, str) or not token:
            raise FetchError("unavailable")
        return token

    def _list(self, token: str, path: str, query: dict[str, Any]) -> list[Any]:
        request = urllib.request.Request(
            f"{self._base}/{path}?{urllib.parse.urlencode(query)}", method="GET",
            headers={"Authorization": f"Bearer {token}", "Accept-Language": "en"})
        reply = self._call(request)
        if not isinstance(reply, dict) or not isinstance(reply.get("data"), list):
            raise FetchError("unavailable")
        meta = reply.get("meta")
        if isinstance(meta, dict) and meta.get("has_more") is True:
            raise FetchError("unavailable")
        return reply["data"]


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("not an int")
    return value


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise TypeError("not a bool")
    return value


def _opt_str(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError("not a string")
    return value


def _object(o: dict[str, Any]) -> MwObject:
    return MwObject(_int(o["id"]), _opt_str(o.get("registration")),
                    _opt_str(o.get("type_designator")), _bool(o["active"]))


def _start(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def _bookings(rows: list[Any], now: datetime) -> tuple[MwBooking, ...]:
    kept = []
    for row in rows:
        if not isinstance(row, dict) or row.get("is_primary") is not True:
            continue
        start = _start(row.get("start_at"))
        obj = row.get("object")
        if start is None or not isinstance(obj, dict) or obj.get("id") is None:
            continue
        if start + KEEP_AFTER_START <= now:
            continue
        user, kind = row.get("user"), row.get("booking_type")
        kept.append(MwBooking(
            _int(row["id"]), _int(obj["id"]), start,
            _opt_str(user.get("name")) if isinstance(user, dict) else None,
            _opt_str(kind.get("name")) if isinstance(kind, dict) else None))
    return tuple(sorted(kept, key=lambda b: b.start_at))
