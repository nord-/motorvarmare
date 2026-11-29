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
