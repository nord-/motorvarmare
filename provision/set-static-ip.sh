#!/usr/bin/env bash
# Sets a static IP on eth0 through NetworkManager, rolling back if the change is not confirmed.
# On Raspberry Pi OS, NetworkManager stores its profiles as netplan files
# (/etc/netplan/90-NM-<uuid>.yaml), so a change made with nmcli survives a reboot.
# Run as root on site at the club, over SSH via the Tailscale address, which survives
# the address change on the LAN.
#   set-static-ip.sh <ip/prefix> <gateway> [dns]
#   set-static-ip.sh --remove          (back to DHCP)
set -euo pipefail

SCRIPT_PATH=$(readlink -f "${BASH_SOURCE[0]}")
SCRIPT_DIR=$(dirname "$SCRIPT_PATH")
# shellcheck source=lib/common.sh
source "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/ipv4.sh
source "$SCRIPT_DIR/lib/ipv4.sh"

IFACE=eth0
# The profile netplan generates for ethernets.eth0.
PROFILE="netplan-$IFACE"
ROLLBACK_UNIT=motorvarmare-ip-rollback
CONFIRM_SECONDS=${CONFIRM_SECONDS:-240}
ROLLBACK_SECONDS=${ROLLBACK_SECONDS:-300}

MODE=""
CIDR=""
GATEWAY=""
DNS=""

usage() {
  cat >&2 <<'USAGE'
Usage:
  set-static-ip.sh <ip/prefix> <gateway> [dns]   (dns defaults to the gateway if omitted)
  set-static-ip.sh --remove                      (back to DHCP)
USAGE
}

# parse_args ARG...: sets MODE, CIDR, GATEWAY and DNS; calls die on error.
parse_args() {
  if [[ ${1:-} == --remove ]]; then
    [[ $# -eq 1 ]] || { usage; die "--remove takes no further arguments"; }
    MODE="remove"
    return 0
  fi
  if [[ $# -lt 2 || $# -gt 3 ]]; then
    usage
    die "Wrong number of arguments"
  fi
  CIDR=$1
  GATEWAY=$2
  DNS=${3:-$2}
  valid_cidr "$CIDR" || die "Invalid address/prefix: $CIDR (expected e.g. 192.168.1.50/24)"
  valid_ipv4 "$GATEWAY" || die "Invalid gateway: $GATEWAY"
  valid_ipv4 "$DNS" || die "Invalid DNS: $DNS"
  same_subnet "$CIDR" "$GATEWAY" || die "Gateway $GATEWAY is outside subnet $CIDR"
  MODE="set"
}

require_root() {
  [[ $EUID -eq 0 ]] || die "The script must be run as root (sudo)."
}

# require_active_profile: eth0 must be run by the netplan profile. After a NetworkManager
# restart, NetworkManager may instead keep the existing address under a generated in-memory
# profile ("connected (externally)"); a change to the netplan profile would then not apply.
require_active_profile() {
  local active
  active=$(nmcli -g GENERAL.CONNECTION device show "$IFACE" 2> /dev/null) || true
  [[ $active == "$PROFILE" ]] \
    || die "$IFACE is run by '${active:-no profile}', not by $PROFILE. Reboot the Pi and run the script again."
}

has_address() {
  [[ $(ip -4 -o addr show "$IFACE") == *" $CIDR "* ]]
}

# arm_rollback: schedules --remove, so that the Pi goes back to DHCP even if this
# script dies with the SSH session.
arm_rollback() {
  systemctl reset-failed "$ROLLBACK_UNIT.timer" "$ROLLBACK_UNIT.service" 2> /dev/null || true
  systemd-run --quiet --unit="$ROLLBACK_UNIT" --on-active="$ROLLBACK_SECONDS" "$SCRIPT_PATH" --remove \
    || die "Could not schedule the rollback; nothing was changed."
}

set_static() {
  require_root
  require_active_profile
  if [[ $(nmcli -g ipv4.method connection show "$PROFILE") == manual ]] && has_address; then
    log_info "$IFACE already has $CIDR; nothing to do."
    return 0
  fi

  arm_rollback
  log_info "Switching $IFACE to $CIDR. Unless confirmed, the Pi goes back to DHCP after $ROLLBACK_SECONDS seconds."
  nmcli connection modify "$PROFILE" ipv4.method manual ipv4.addresses "$CIDR" \
    ipv4.gateway "$GATEWAY" ipv4.dns "$DNS" ipv4.routes ""
  nmcli connection up "$PROFILE" ifname "$IFACE" || true

  log_info "Press ENTER within $CONFIRM_SECONDS seconds to keep $CIDR. If this session was lost, log in again via Tailscale and run: sudo systemctl stop $ROLLBACK_UNIT.timer"
  if read -r -t "$CONFIRM_SECONDS" && has_address; then
    systemctl stop "$ROLLBACK_UNIT.timer"
    log_info "Static IP set: $CIDR (gateway $GATEWAY, dns $DNS)"
    ip -4 -o addr show "$IFACE"
  else
    remove_static
    die "The change was rolled back – $IFACE is back on DHCP."
  fi
}

remove_static() {
  require_root
  systemctl stop "$ROLLBACK_UNIT.timer" 2> /dev/null || true
  nmcli connection modify "$PROFILE" ipv4.method auto ipv4.addresses "" \
    ipv4.gateway "" ipv4.dns "" ipv4.routes ""
  nmcli connection up "$PROFILE" ifname "$IFACE"
  log_info "Back to DHCP. New address:"
  ip -4 -o addr show "$IFACE"
}

main() {
  parse_args "$@"
  case $MODE in
    set) set_static ;;
    remove) remove_static ;;
  esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
