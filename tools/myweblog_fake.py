#!/usr/bin/env python3
"""Fake MyWeblog API for development and integration tests (standard library only).

    python3 tools/myweblog_fake.py --port 8090 --data dev/myweblog-fake.json

The data file is re-read on every request:
`{"objects": [...], "bookings": [...], "fail": null | <status>}`, with objects and
bookings in the API's own shape. `GET /healthz` always answers 200 `ok`. Every other
endpoint answers with the status in `fail` when it is set. The token endpoint accepts
any credentials; simulate a rejected key with `"fail": 401`. Objects and bookings are
returned unfiltered, and auth headers and query parameters are not checked.
"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_handler(data_file: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: object) -> None:
            self._send(status, json.dumps(payload).encode())

        def _list(self, rows: list) -> None:
            meta = {"count": len(rows), "limit": 500, "offset": 0, "has_more": False}
            self._json(200, {"data": rows, "meta": meta, "links": {}})

        def _handle(self, method: str) -> None:
            path = self.path.split("?", 1)[0]
            if method == "GET" and path == "/healthz":
                self._send(200, b"ok", "text/plain")
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            data = json.loads(data_file.read_text(encoding="utf-8"))
            fail = data.get("fail")
            if fail:
                self._json(int(fail), {"title": "Simulated failure", "status": int(fail),
                                       "code": "fake", "request_id": "fake"})
            elif method == "POST" and path.endswith("/oauth/token"):
                self._json(200, {"access_token": "fake"})
            elif method == "GET" and path.endswith("/objects"):
                self._list(data.get("objects", []))
            elif method == "GET" and path.endswith("/bookings"):
                self._list(data.get("bookings", []))
            else:
                self._json(404, {"title": "Not found", "status": 404})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake MyWeblog API")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(args.data)).serve_forever()


if __name__ == "__main__":
    main()
