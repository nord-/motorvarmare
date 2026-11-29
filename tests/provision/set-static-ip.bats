#!/usr/bin/env bats

SCRIPT="$BATS_TEST_DIRNAME/../../provision/set-static-ip.sh"

# parse: sourcar skriptet, kör parse_args och skriver de satta variablerna.
parse() {
  run bash -c 'source "$1"; shift; parse_args "$@"; echo "MODE=$MODE CIDR=$CIDR GATEWAY=$GATEWAY DNS=$DNS"' _ "$SCRIPT" "$@"
}

@test "sourcing kör inte main" {
  run bash -c 'source "$1" && declare -F parse_args' _ "$SCRIPT"
  [ "$status" -eq 0 ]
  [ "$output" = "parse_args" ]
}

@test "ip/prefix och gateway ger MODE=set och DNS=gateway" {
  parse 192.168.1.50/24 192.168.1.1
  [ "$status" -eq 0 ]
  [ "$output" = "MODE=set CIDR=192.168.1.50/24 GATEWAY=192.168.1.1 DNS=192.168.1.1" ]
}

@test "tredje argumentet blir DNS" {
  parse 192.168.1.50/24 192.168.1.1 1.1.1.1
  [ "$status" -eq 0 ]
  [[ "$output" == *"DNS=1.1.1.1" ]]
}

@test "--remove ger MODE=remove" {
  parse --remove
  [ "$status" -eq 0 ]
  [[ "$output" == "MODE=remove"* ]]
}

@test "gateway utanför subnätet avvisas" {
  parse 192.168.1.50/24 192.168.2.1
  [ "$status" -ne 0 ]
  [[ "$output" == *subnät* ]]
}

@test "prefix över 32 avvisas" {
  parse 192.168.1.50/33 192.168.1.1
  [ "$status" -ne 0 ]
}

@test "ogiltig gateway avvisas" {
  parse 192.168.1.50/24 192.168.1.256
  [ "$status" -ne 0 ]
}

@test "ogiltig DNS avvisas" {
  parse 192.168.1.50/24 192.168.1.1 dns.example
  [ "$status" -ne 0 ]
}

@test "inga argument ger användningstext" {
  parse
  [ "$status" -ne 0 ]
  [[ "$output" == *Användning* ]]
}

@test "--remove med extra argument avvisas" {
  parse --remove 192.168.1.50/24
  [ "$status" -ne 0 ]
}

# Kör kod i set-static-ip.sh mot en temporär netplan-katalog och en stubbad netplan.
npdo() {
  mkdir -p "$BATS_TEST_TMPDIR/np" "$BATS_TEST_TMPDIR/bin"
  printf '#!/bin/sh\nexit 0\n' > "$BATS_TEST_TMPDIR/bin/netplan"
  chmod +x "$BATS_TEST_TMPDIR/bin/netplan"
  run env PATH="$BATS_TEST_TMPDIR/bin:$PATH" NETPLAN_DIR="$BATS_TEST_TMPDIR/np" \
    bash -c 'source "$1"; shift; eval "$1"' _ "$SCRIPT" "$1"
}

@test "stash_stable flyttar undan den stabila filen" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo A > "$NP/90-motorvarmare-static.yaml"
  npdo "stash_stable '$BATS_TEST_TMPDIR/bak'"
  [ "$status" -eq 0 ]
  [ ! -e "$NP/90-motorvarmare-static.yaml" ]
  [ "$(cat "$BATS_TEST_TMPDIR/bak")" = "A" ]
}

@test "rollback återställer tidigare stabil konfig och tar bort kandidater" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo A > "$BATS_TEST_TMPDIR/bak"
  echo B > "$NP/90-motorvarmare-static.20261129.yaml"
  npdo "rollback '$BATS_TEST_TMPDIR/bak'"
  [ "$status" -eq 0 ]
  [ "$(cat "$NP/90-motorvarmare-static.yaml")" = "A" ]
  [ ! -e "$NP/90-motorvarmare-static.20261129.yaml" ]
}

@test "rollback utan tidigare konfig lämnar inga filer kvar" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo B > "$NP/90-motorvarmare-static.20261129.yaml"
  npdo "rollback '$BATS_TEST_TMPDIR/finns-inte'"
  [ "$status" -eq 0 ]
  [ -z "$(ls "$NP")" ]
}
