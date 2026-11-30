#!/usr/bin/env bats

SCRIPT="$BATS_TEST_DIRNAME/../../provision/set-static-ip.sh"

# parse: sources the script, runs parse_args and prints the set variables.
parse() {
  run bash -c 'source "$1"; shift; parse_args "$@"; echo "MODE=$MODE CIDR=$CIDR GATEWAY=$GATEWAY DNS=$DNS"' _ "$SCRIPT" "$@"
}

@test "sourcing does not run main" {
  run bash -c 'source "$1" && declare -F parse_args' _ "$SCRIPT"
  [ "$status" -eq 0 ]
  [ "$output" = "parse_args" ]
}

@test "ip/prefix and gateway give MODE=set and DNS=gateway" {
  parse 192.168.1.50/24 192.168.1.1
  [ "$status" -eq 0 ]
  [ "$output" = "MODE=set CIDR=192.168.1.50/24 GATEWAY=192.168.1.1 DNS=192.168.1.1" ]
}

@test "the third argument becomes DNS" {
  parse 192.168.1.50/24 192.168.1.1 1.1.1.1
  [ "$status" -eq 0 ]
  [[ "$output" == *"DNS=1.1.1.1" ]]
}

@test "--remove gives MODE=remove" {
  parse --remove
  [ "$status" -eq 0 ]
  [[ "$output" == "MODE=remove"* ]]
}

@test "gateway outside the subnet is rejected" {
  parse 192.168.1.50/24 192.168.2.1
  [ "$status" -ne 0 ]
  [[ "$output" == *subnet* ]]
}

@test "prefix over 32 is rejected" {
  parse 192.168.1.50/33 192.168.1.1
  [ "$status" -ne 0 ]
}

@test "invalid gateway is rejected" {
  parse 192.168.1.50/24 192.168.1.256
  [ "$status" -ne 0 ]
}

@test "invalid DNS is rejected" {
  parse 192.168.1.50/24 192.168.1.1 dns.example
  [ "$status" -ne 0 ]
}

@test "no arguments give usage text" {
  parse
  [ "$status" -ne 0 ]
  [[ "$output" == *Usage* ]]
}

@test "--remove with extra arguments is rejected" {
  parse --remove 192.168.1.50/24
  [ "$status" -ne 0 ]
}

# Runs code in set-static-ip.sh against a temporary netplan directory and a stubbed netplan.
npdo() {
  mkdir -p "$BATS_TEST_TMPDIR/np" "$BATS_TEST_TMPDIR/bin"
  printf '#!/bin/sh\nexit 0\n' > "$BATS_TEST_TMPDIR/bin/netplan"
  chmod +x "$BATS_TEST_TMPDIR/bin/netplan"
  run env PATH="$BATS_TEST_TMPDIR/bin:$PATH" NETPLAN_DIR="$BATS_TEST_TMPDIR/np" \
    bash -c 'source "$1"; shift; eval "$1"' _ "$SCRIPT" "$1"
}

@test "stash_stable moves the stable file aside" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo A > "$NP/90-motorvarmare-static.yaml"
  npdo "stash_stable '$BATS_TEST_TMPDIR/bak'"
  [ "$status" -eq 0 ]
  [ ! -e "$NP/90-motorvarmare-static.yaml" ]
  [ "$(cat "$BATS_TEST_TMPDIR/bak")" = "A" ]
}

@test "rollback restores the previous stable config and removes candidates" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo A > "$BATS_TEST_TMPDIR/bak"
  echo B > "$NP/90-motorvarmare-static.20261129.yaml"
  npdo "rollback '$BATS_TEST_TMPDIR/bak'"
  [ "$status" -eq 0 ]
  [ "$(cat "$NP/90-motorvarmare-static.yaml")" = "A" ]
  [ ! -e "$NP/90-motorvarmare-static.20261129.yaml" ]
}

@test "rollback without a previous config leaves no files behind" {
  NP="$BATS_TEST_TMPDIR/np"; mkdir -p "$NP"
  echo B > "$NP/90-motorvarmare-static.20261129.yaml"
  npdo "rollback '$BATS_TEST_TMPDIR/does-not-exist'"
  [ "$status" -eq 0 ]
  [ -z "$(ls "$NP")" ]
}
