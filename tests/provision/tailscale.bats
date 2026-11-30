#!/usr/bin/env bats

setup() {
  TS="$BATS_TEST_DIRNAME/../../provision/lib/tailscale.py"
}

# status_json CAPS...: `tailscale status --json` with the given keys in Self.CapMap.
status_json() {
  local caps="" c
  for c in "$@"; do
    caps+="${caps:+,}\"$c\":null"
  done
  printf '{"Self":{"DNSName":"pi.example-tailnet.ts.net.","CapMap":{%s}}}' "$caps"
}

PORTS='https://tailscale.com/cap/funnel-ports?ports='

@test "caps-ok: accepts https, funnel and port 443" {
  run python3 "$TS" caps-ok <<< "$(status_json https funnel "${PORTS}443")"
  [ "$status" -eq 0 ]
}

@test "caps-ok: accepts port 443 in a list" {
  run python3 "$TS" caps-ok <<< "$(status_json https funnel "${PORTS}443,8443")"
  [ "$status" -eq 0 ]
}

@test "caps-ok: accepts port 443 within a range" {
  run python3 "$TS" caps-ok <<< "$(status_json https funnel "${PORTS}1-1000")"
  [ "$status" -eq 0 ]
}

@test "caps-ok: rejects when port 443 is missing" {
  run python3 "$TS" caps-ok <<< "$(status_json https funnel "${PORTS}8443")"
  [ "$status" -eq 1 ]
  run python3 "$TS" caps-ok <<< "$(status_json https funnel "${PORTS}8443,10000-20000")"
  [ "$status" -eq 1 ]
}

@test "caps-ok: requires all three capabilities" {
  run python3 "$TS" caps-ok <<< "$(status_json funnel "${PORTS}443")"
  [ "$status" -eq 1 ]
  run python3 "$TS" caps-ok <<< "$(status_json https "${PORTS}443")"
  [ "$status" -eq 1 ]
  run python3 "$TS" caps-ok <<< "$(status_json https funnel)"
  [ "$status" -eq 1 ]
  run python3 "$TS" caps-ok <<< '{"Self":{}}'
  [ "$status" -eq 1 ]
}

@test "caps-ok: rejects invalid JSON" {
  run python3 "$TS" caps-ok <<< 'not json'
  [ "$status" -eq 1 ]
}

HOST=pi.example-tailnet.ts.net

serve_json() {
  printf '{"TCP":{"443":{"HTTPS":true}},"Web":{"%s:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8080"}}}}%s}' "$HOST" "$1"
}

@test "funnel-active: 1 when only the tailnet has access" {
  run python3 "$TS" funnel-active "$HOST" <<< "$(serve_json '')"
  [ "$status" -eq 1 ]
}

@test "funnel-active: 0 when AllowFunnel is set" {
  run python3 "$TS" funnel-active "$HOST" <<< "$(serve_json ",\"AllowFunnel\":{\"$HOST:443\":true}")"
  [ "$status" -eq 0 ]
}

@test "funnel-active: 1 when AllowFunnel is false or applies to another host" {
  run python3 "$TS" funnel-active "$HOST" <<< "$(serve_json ",\"AllowFunnel\":{\"$HOST:443\":false}")"
  [ "$status" -eq 1 ]
  run python3 "$TS" funnel-active "$HOST" <<< "$(serve_json ',"AllowFunnel":{"other.ts.net:443":true}')"
  [ "$status" -eq 1 ]
}

@test "funnel-active: 1 when the proxy points elsewhere" {
  json="{\"Web\":{\"$HOST:443\":{\"Handlers\":{\"/\":{\"Proxy\":\"http://127.0.0.1:9999\"}}}},\"AllowFunnel\":{\"$HOST:443\":true}}"
  run python3 "$TS" funnel-active "$HOST" <<< "$json"
  [ "$status" -eq 1 ]
}

@test "funnel-active: 1 for an empty configuration" {
  run python3 "$TS" funnel-active "$HOST" <<< '{}'
  [ "$status" -eq 1 ]
}

@test "dns-name: removes the trailing dot" {
  run python3 "$TS" dns-name <<< "$(status_json https)"
  [ "$status" -eq 0 ]
  [ "$output" = "$HOST" ]
}

@test "dns-name: fails without DNSName" {
  run python3 "$TS" dns-name <<< '{"Self":{}}'
  [ "$status" -eq 1 ]
  [[ "$output" != *.ts.net* ]]
}

@test "unknown subcommand gives exit code 2" {
  run python3 "$TS" nonsense <<< '{}'
  [ "$status" -eq 2 ]
}
