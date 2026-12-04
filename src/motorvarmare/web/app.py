"""The Starlette app: routes, status codes, password flow, session and security headers."""

import asyncio
import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from motorvarmare import booking
from motorvarmare.clock import Clock
from motorvarmare.contracts import (ACTION_FIELDS, ERROR_MESSAGES, FETCH_MIN_SECONDS,
                                    ContractError, PlugStatus, Reply, encode, from_iso, to_iso)
from motorvarmare.settings import WebSettings
from motorvarmare.web.auth import origin_ok, session_fingerprint
from motorvarmare.web.bus import Bus
from motorvarmare.web.ratelimit import RateLimiter, client_key

log = logging.getLogger(__name__)

HERE = Path(__file__).parent

ERROR_STATUS = {"invalid": 400, "unknown_plug": 404, "unreachable": 409, "internal": 500,
                "stale": 503, "timeout": 504}

WIDGET_BUCKET = "widget"
LOGIN_BUCKET = "login"
FAILED_DELAY = 1.0
SESSION_MAX_AGE = 30 * 24 * 3600
SESSION_KEY = "fp"
# Command bodies are small. The cap protects RAM on the Pi from large POSTs via Funnel.
MAX_BODY_BYTES = 4096

# Exactly the fields the spec allows in /api/status. Everything else (prefix, RSSI, fw ...) stays in admin.
PUBLIC_PLUG_FIELDS = ("id", "name", "reachable", "output", "apower", "low_power",
                      "auto_off_ok", "auto_off_delay", "auto_off_at", "next_on_at")

# Field types in admin commands. `order` is a list of plug ids, the rest are strings.
_LIST_FIELDS = frozenset({"order"})

Sleep = Callable[[float], Awaitable[Any]]


class Checker(Protocol):
    async def verify(self, pw: str) -> bool: ...


def client_address(request: Request) -> str:
    return request.client.host if request.client else ""


def _plain_value(value: Any) -> Any:
    return to_iso(value) if isinstance(value, datetime) else value


def _departures(bus: Bus, now: datetime) -> dict[str, str | None]:
    """Plug id -> departure that still counts (see `booking.active`), as an ISO string."""
    config = bus.config()
    plugs = config.plugs if config is not None else ()
    result: dict[str, str | None] = {}
    for p in plugs:
        departure = booking.active(p.departure_at, now)
        result[p.id] = None if departure is None else to_iso(departure)
    return result


def _departure_source(plug: PlugStatus) -> str | None:
    if plug.next_booking_id is not None:
        return "myweblog"
    return None if plug.next_departure_at is None else "manual"


def public_status(bus: Bus, now: datetime) -> dict[str, Any]:
    state = bus.state()
    departures = _departures(bus, now)
    plugs = None if state is None else [
        {**{name: _plain_value(getattr(p, name)) for name in PUBLIC_PLUG_FIELDS},
         "departure_at": departures.get(p.id),
         "next_departure_at": _plain_value(p.next_departure_at),
         "next_departure_source": _departure_source(p)}
        for p in state.plugs]
    return {"core_online": bus.core_online(), "stale": bus.is_stale(), "plugs": plugs}


def _contract_json(obj: Any) -> Any:
    return None if obj is None else json.loads(encode(obj))


def _fail(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": error, "message": message}, status_code=status)


def _invalid() -> JSONResponse:
    return _fail(400, "invalid", ERROR_MESSAGES["invalid"])


def _reply_response(reply: Reply) -> JSONResponse:
    if reply.ok:
        return JSONResponse({"ok": True})
    code = reply.error or "internal"
    message = reply.message or ERROR_MESSAGES.get(code, ERROR_MESSAGES["internal"])
    return _fail(ERROR_STATUS.get(code, 500), code, message)


async def _limited_body(request: Request) -> bytes | None:
    """The body, or None if it is larger than MAX_BODY_BYTES (also chunked without length)."""
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


async def _json_object(request: Request) -> dict[str, Any] | None:
    """The JSON body as an object, or None if it is too large, broken or not an object."""
    raw = await _limited_body(request)
    if raw is None:
        return None
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _valid_fields(action: Any, fields: dict[str, Any]) -> bool:
    if not isinstance(action, str) or action not in ACTION_FIELDS:
        return False
    if set(fields) != ACTION_FIELDS[action]:
        return False
    for name, value in fields.items():
        if name in _LIST_FIELDS:
            if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
                return False
        elif name == "departure_at":
            if value is not None and not isinstance(value, str):
                return False
        elif name == "object_id":
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)
                                      or value < 0):
                return False
        elif name == "follow":
            if not isinstance(value, bool):
                return False
        elif not isinstance(value, str):
            return False
    return True


def _departure(value: str | None) -> datetime | None:
    """The wire `departure_at` of a book command as a datetime (`None` removes the booking)."""
    return None if value is None else from_iso(value)


class InternalErrors:
    """Unhandled exceptions become a JSON 500 inside SecurityHeaders, so that headers are included.

    Starlette's `exception_handlers[Exception]` runs in ServerErrorMiddleware, which sits
    outside all user middleware, and is therefore not enough.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            if started:
                raise
            log.exception("Unhandled error in %s %s", scope["method"], scope["path"])
            await _fail(500, "internal", ERROR_MESSAGES["internal"])(scope, receive, send)


class SecurityHeaders:
    """Security headers on all responses, CSP per path and no-store under the API paths."""

    def __init__(self, app: ASGIApp, frame_ancestors: str):
        self.app = app
        self.widget_csp = f"default-src 'self'; frame-ancestors {frame_ancestors}".encode()
        self.other_csp = b"default-src 'self'; frame-ancestors 'none'"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        csp = self.widget_csp if path == "/widget" else self.other_csp
        no_store = path.startswith(("/api/", "/admin/api/"))
        replaced = {b"content-security-policy"} | ({b"cache-control"} if no_store else set())

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in replaced]
                headers += [(b"content-security-policy", csp),
                            (b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy", b"same-origin")]
                if no_store:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app(settings: WebSettings, bus: Bus, limiter: RateLimiter, widget_checker: Checker,
               admin_checker: Checker, clock: Clock, sleep: Sleep = asyncio.sleep) -> Starlette:
    templates = Jinja2Templates(directory=HERE / "templates")
    fingerprint = session_fingerprint(settings.admin_password_hash, settings.session_secret)

    def has_session(request: Request) -> bool:
        stored = request.session.get(SESSION_KEY)
        return isinstance(stored, str) and hmac.compare_digest(stored, fingerprint)

    def no_session() -> JSONResponse:
        return _fail(401, "unauthorized", "Not logged in")

    def bad_origin() -> JSONResponse:
        return _fail(403, "forbidden", ERROR_MESSAGES["invalid"])

    async def check_password(request: Request, bucket: str, checker: Checker,
                             pw: str) -> JSONResponse | None:
        """None when the password is correct, otherwise the response (401 or 429)."""
        address = client_address(request)
        key = client_key(address)
        delay = limiter.begin(bucket, key)
        if delay is None:
            return _fail(429, "rate_limited", "Too many attempts – wait a minute")
        ok = False
        try:
            if delay:
                await sleep(delay)
            ok = await checker.verify(pw)
            if not ok:
                await sleep(FAILED_DELAY)
                return _fail(401, "unauthorized", "Wrong password")
            return None
        finally:
            limiter.end(bucket, key, failed=not ok)
            if not ok and limiter.should_log(key):
                log.warning("Failed password attempt (%s) from %s", bucket, address)

    def plug_name(plug_id: str) -> str:
        config = bus.config()
        plugs = config.plugs if config is not None else ()
        return next((p.name for p in plugs if p.id == plug_id), plug_id)

    async def forward(request: Request, source: str, action: str,
                      fields: dict[str, Any]) -> JSONResponse:
        if not bus.core_online() or bus.is_stale():
            return _reply_response(Reply.error_of("stale"))
        reply = await bus.send(action, fields)
        if reply.ok and action in ("on", "off"):
            # IP address only: everyone shares the widget password, so there is no person.
            log.info("Plug %s switched %s from %s by %s", plug_name(fields["plug"]),
                     action, source, client_address(request))
        elif reply.ok and action == "book":
            departure = fields["departure_at"]
            what = ("booking removed" if departure is None else
                    f"booked for {departure.astimezone(booking.TZ):%Y-%m-%d %H:%M}")
            log.info("Plug %s %s from %s by %s", plug_name(fields["plug"]), what, source,
                     client_address(request))
        elif reply.ok and action == "link":
            # Plug, object id and switch only: no registration, no booker.
            object_id = fields["object_id"]
            log.info("Plug %s link set: object %s, MyWeblog %s from %s by %s",
                     plug_name(fields["plug"]), "none" if object_id is None else object_id,
                     "on" if fields["follow"] else "off", source, client_address(request))
        return _reply_response(reply)

    async def widget(request: Request) -> Response:
        return templates.TemplateResponse(request, "widget.html")

    async def api_status(request: Request) -> Response:
        return JSONResponse(public_status(bus, clock.now()))

    async def widget_command(request: Request) -> Response:
        action = request.path_params["action"]
        if action not in ("on", "off"):
            return PlainTextResponse("Not Found", status_code=404)
        body = await _json_object(request)
        if body is None or not isinstance(body.get("password"), str):
            return _invalid()
        denied = await check_password(request, WIDGET_BUCKET, widget_checker, body["password"])
        if denied is not None:
            return denied
        return await forward(request, "widget", action, {"plug": request.path_params["plug"]})

    async def widget_book(request: Request) -> Response:
        body = await _json_object(request)
        if (body is None or not isinstance(body.get("password"), str)
                or "departure_at" not in body):
            return _invalid()
        try:
            departure = _departure(body["departure_at"])
        except ContractError:
            return _invalid()
        denied = await check_password(request, WIDGET_BUCKET, widget_checker, body["password"])
        if denied is not None:
            return denied
        return await forward(request, "widget", "book",
                             {"plug": request.path_params["plug"], "departure_at": departure})

    async def login_page(request: Request) -> Response:
        return templates.TemplateResponse(request, "login.html")

    async def login(request: Request) -> Response:
        if not origin_ok(request.headers):
            return bad_origin()
        body = await _json_object(request)
        if body is None or not isinstance(body.get("password"), str):
            return _invalid()
        denied = await check_password(request, LOGIN_BUCKET, admin_checker, body["password"])
        if denied is not None:
            return denied
        request.session.clear()
        request.session[SESSION_KEY] = fingerprint
        return JSONResponse({"ok": True})

    async def logout(request: Request) -> Response:
        if not has_session(request):
            return no_session()
        if not origin_ok(request.headers):
            return bad_origin()
        request.session.clear()
        return JSONResponse({"ok": True})

    async def admin(request: Request) -> Response:
        if not has_session(request):
            return RedirectResponse("/login", status_code=303)
        return templates.TemplateResponse(request, "admin.html")

    def myweblog_section() -> dict[str, Any]:
        data = bus.myweblog()
        online = bus.myweblog_online()
        last_attempt = None if data is None else data.last_attempt_at
        allowed = online and (last_attempt is None or clock.now()
                              >= last_attempt + timedelta(seconds=FETCH_MIN_SECONDS))
        objects = None if data is None or data.objects is None else [
            {"id": o.id, "registration": o.registration,
             "type_designator": o.type_designator, "active": o.active} for o in data.objects]
        return {
            "online": online,
            "last_attempt_at": None if data is None else to_iso(data.last_attempt_at),
            "fetched_at": None if data is None or data.fetched_at is None
            else to_iso(data.fetched_at),
            "next_at": None if data is None else to_iso(data.next_at),
            "error": None if data is None else data.error,
            "objects": objects,
            "fetch_allowed": allowed,
        }

    def state_with_next_booking() -> Any:
        status = bus.state()
        state = _contract_json(status)
        if state is None:
            return None
        data = bus.myweblog()
        bookings = {b.id: b for b in (data.bookings or ())} if data is not None else {}
        for plug, p in zip(state["plugs"], status.plugs, strict=True):
            found = None if p.next_booking_id is None else bookings.get(p.next_booking_id)
            plug["next_booking"] = (None if found is None else
                                    {"booker": found.booker, "booking_type": found.booking_type})
        return state

    async def admin_state(request: Request) -> Response:
        if not has_session(request):
            return no_session()
        return JSONResponse({
            "core_online": bus.core_online(),
            "stale": bus.is_stale(),
            "state_age_seconds": bus.state_age(),
            "public_url": settings.public_url,
            "state": state_with_next_booking(),
            "config": _contract_json(bus.config()),
            "myweblog": myweblog_section(),
        })

    async def admin_fetch(request: Request) -> Response:
        if not has_session(request):
            return no_session()
        if not origin_ok(request.headers):
            return bad_origin()
        if not bus.request_fetch():
            return _reply_response(Reply.error_of("internal"))
        return JSONResponse({"ok": True})

    async def admin_command(request: Request) -> Response:
        if not has_session(request):
            return no_session()
        if not origin_ok(request.headers):
            return bad_origin()
        body = await _json_object(request)
        if body is None:
            return _invalid()
        fields = {k: v for k, v in body.items() if k != "action"}
        action = body.get("action")
        if not _valid_fields(action, fields):
            return _invalid()
        if "order" in fields:
            fields["order"] = tuple(fields["order"])
        if action == "book":
            try:
                fields["departure_at"] = _departure(fields["departure_at"])
            except ContractError:
                return _invalid()
        return await forward(request, "admin", action, fields)

    async def root(request: Request) -> Response:
        return RedirectResponse("/widget", status_code=303)

    async def healthz(request: Request) -> Response:
        return PlainTextResponse("ok")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        await bus.start()
        try:
            yield
        finally:
            await bus.stop()

    routes = [
        Route("/", root),
        Route("/widget", widget),
        Route("/api/status", api_status),
        Route("/api/plug/{plug}/book", widget_book, methods=["POST"]),
        Route("/api/plug/{plug}/{action}", widget_command, methods=["POST"]),
        Route("/login", login_page),
        Route("/login", login, methods=["POST"]),
        Route("/logout", logout, methods=["POST"]),
        Route("/admin", admin),
        Route("/admin/api/state", admin_state),
        Route("/admin/api/command", admin_command, methods=["POST"]),
        Route("/admin/api/myweblog/fetch", admin_fetch, methods=["POST"]),
        Route("/healthz", healthz),
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ]
    middleware = [
        Middleware(SecurityHeaders, frame_ancestors=settings.frame_ancestors),
        Middleware(InternalErrors),
        Middleware(SessionMiddleware, secret_key=settings.session_secret,
                   max_age=SESSION_MAX_AGE, same_site="lax", https_only=settings.cookie_secure),
    ]
    return Starlette(routes=routes, middleware=middleware, lifespan=lifespan)
