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

# run_with_stubs CODE [STDIN]: runs CODE in set-static-ip.sh with nmcli, ip, systemctl and
# systemd-run stubbed. Every stub call is appended to $LOG. ACTIVE is the profile running eth0,
# METHOD the profile's ipv4.method and ADDR the address on eth0.
run_with_stubs() {
  local bin="$BATS_TEST_TMPDIR/bin"
  LOG="$BATS_TEST_TMPDIR/calls.log"
  mkdir -p "$bin"
  : > "$LOG"
  for cmd in systemctl systemd-run; do
    printf '#!/bin/sh\necho "%s $*" >> "$LOG"\n' "$cmd" > "$bin/$cmd"
  done
  cat > "$bin/nmcli" <<'STUB'
#!/bin/sh
case "$*" in
  "-g GENERAL.CONNECTION device show eth0") echo "$ACTIVE" ;;
  "-g ipv4.method connection show netplan-eth0") echo "$METHOD" ;;
  *) echo "nmcli $*" >> "$LOG" ;;
esac
STUB
  printf '#!/bin/sh\necho "2: eth0    inet $ADDR brd 192.168.1.255 scope global eth0"\n' > "$bin/ip"
  chmod +x "$bin"/*
  run env PATH="$bin:$PATH" LOG="$LOG" ACTIVE="${ACTIVE-netplan-eth0}" METHOD="${METHOD-auto}" \
    ADDR="${ADDR-192.168.1.109/24}" CONFIRM_SECONDS=1 \
    bash -c 'source "$1"; require_root() { :; }; eval "$2" < "$3"' _ "$SCRIPT" "$1" "${2:-/dev/null}"
}

set_cmd='parse_args 192.168.1.50/24 192.168.1.1; set_static'

@test "set arms the rollback before changing the profile, and ENTER keeps the change" {
  printf '\n' > "$BATS_TEST_TMPDIR/enter"
  ADDR=192.168.1.50/24 run_with_stubs "$set_cmd" "$BATS_TEST_TMPDIR/enter"
  [ "$status" -eq 0 ]
  [ "$(sed -n 2p "$LOG")" = "systemd-run --quiet --unit=motorvarmare-ip-rollback --on-active=300 $(readlink -f "$SCRIPT") --remove" ]
  [ "$(sed -n 3p "$LOG")" = "nmcli connection modify netplan-eth0 ipv4.method manual ipv4.addresses 192.168.1.50/24 ipv4.gateway 192.168.1.1 ipv4.dns 192.168.1.1 ipv4.routes " ]
  [ "$(sed -n 4p "$LOG")" = "nmcli connection up netplan-eth0 ifname eth0" ]
  [ "$(sed -n 5p "$LOG")" = "systemctl stop motorvarmare-ip-rollback.timer" ]
  ! grep -q "ipv4.method auto" "$LOG"
}

@test "set without confirmation goes back to DHCP" {
  ADDR=192.168.1.50/24 run_with_stubs "$set_cmd"
  [ "$status" -ne 0 ]
  [[ "$output" == *"rolled back"* ]]
  grep -q "nmcli connection modify netplan-eth0 ipv4.method auto" "$LOG"
}

@test "set rolls back when the address did not appear, even if confirmed" {
  printf '\n' > "$BATS_TEST_TMPDIR/enter"
  run_with_stubs "$set_cmd" "$BATS_TEST_TMPDIR/enter"
  [ "$status" -ne 0 ]
  grep -q "ipv4.method auto" "$LOG"
}

@test "set refuses when eth0 is not run by the netplan profile" {
  ACTIVE=eth0 run_with_stubs "$set_cmd"
  [ "$status" -ne 0 ]
  [[ "$output" == *"Reboot the Pi"* ]]
  [ ! -s "$LOG" ]
}

@test "set does nothing when the address is already in place" {
  METHOD=manual ADDR=192.168.1.50/24 run_with_stubs "$set_cmd"
  [ "$status" -eq 0 ]
  [[ "$output" == *"nothing to do"* ]]
  [ ! -s "$LOG" ]
}

@test "remove stops the rollback timer and switches the profile to DHCP" {
  run_with_stubs 'remove_static'
  [ "$status" -eq 0 ]
  [ "$(sed -n 1p "$LOG")" = "systemctl stop motorvarmare-ip-rollback.timer" ]
  [ "$(sed -n 2p "$LOG")" = "nmcli connection modify netplan-eth0 ipv4.method auto ipv4.addresses  ipv4.gateway  ipv4.dns  ipv4.routes " ]
  [ "$(sed -n 3p "$LOG")" = "nmcli connection up netplan-eth0 ifname eth0" ]
}
