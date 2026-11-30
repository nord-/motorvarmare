#!/usr/bin/env python3
"""Interprets Tailscale JSON from stdin for provision.sh. Standard library only.

Subcommands (exit code 0 = yes, 1 = no, 2 = invalid call):
  caps-ok              `tailscale status --json`: the node has https, funnel and port 443 among the Funnel ports
  funnel-active HOST   `tailscale funnel status --json`: the proxy to the app is public via Funnel on HOST:443
  dns-name             `tailscale status --json`: writes Self.DNSName without the trailing dot
"""

import json
import sys

PROXY = "http://127.0.0.1:8080"
PORT = 443
FUNNEL_PORTS_CAP = "https://tailscale.com/cap/funnel-ports?ports="


def _port_allowed(ports: str, port: int) -> bool:
    """`ports` is comma-separated single ports or ranges such as 1-1000."""
    for part in ports.split(","):
        low, _, high = part.strip().partition("-")
        try:
            if int(low) <= port <= int(high or low):
                return True
        except ValueError:
            continue
    return False


def caps_ok(status: dict) -> bool:
    caps = (status.get("Self") or {}).get("CapMap") or {}
    if "https" not in caps or "funnel" not in caps:
        return False
    return any(
        key.startswith(FUNNEL_PORTS_CAP) and _port_allowed(key[len(FUNNEL_PORTS_CAP):], PORT)
        for key in caps
    )


def funnel_active(serve: dict, host: str) -> bool:
    hostport = f"{host}:{PORT}"
    if (serve.get("AllowFunnel") or {}).get(hostport) is not True:
        return False
    handlers = ((serve.get("Web") or {}).get(hostport) or {}).get("Handlers") or {}
    return any((h or {}).get("Proxy") == PROXY for h in handlers.values())


def dns_name(status: dict) -> str:
    return ((status.get("Self") or {}).get("DNSName") or "").rstrip(".")


def main(argv: list[str]) -> int:
    arity = {"caps-ok": 1, "funnel-active": 2, "dns-name": 1}
    if not argv or arity.get(argv[0]) != len(argv):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        data = json.load(sys.stdin)
    except ValueError as e:
        print(f"tailscale.py: invalid JSON: {e}", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print("tailscale.py: expected a JSON object", file=sys.stderr)
        return 1

    command = argv[0]
    if command == "caps-ok":
        return 0 if caps_ok(data) else 1
    if command == "funnel-active":
        return 0 if funnel_active(data, argv[1]) else 1
    name = dns_name(data)
    if not name:
        print("tailscale.py: Self.DNSName is missing", file=sys.stderr)
        return 1
    print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
