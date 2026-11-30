#!/usr/bin/env bash
# Sets a static IP on eth0 via netplan, rolling back if the change is not confirmed.
# Run as root on site at the club, preferably over SSH via the Tailscale address.
#   set-static-ip.sh <ip/prefix> <gateway> [dns]
#   set-static-ip.sh --remove          (back to DHCP)
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=lib/common.sh
source "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/netplan.sh
source "$SCRIPT_DIR/lib/netplan.sh"

NETPLAN_DIR=${NETPLAN_DIR:-/etc/netplan}
NETPLAN_STABLE="$NETPLAN_DIR/90-motorvarmare-static.yaml"
NM_PROFILES=/run/NetworkManager/system-connections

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

# check_network_control: eth0 must be controlled by netplan and not by a standalone NM profile.
check_network_control() {
  local name dev
  [[ -n $(netplan get ethernets.eth0 2> /dev/null) ]] \
    || die "eth0 is not in the netplan configuration; aborting."
  while IFS=: read -r name dev; do
    if [[ $dev == eth0 && $name != netplan-* ]]; then
      die "eth0 is controlled by a standalone NetworkManager profile ('$name'), not by netplan. Two profiles would compete; remove or rename the profile first."
    fi
  done < <(nmcli -t -f NAME,DEVICE connection show --active)
}

# newest_candidate: writes the path of the newest netplan file that netplan try placed
# in /etc/netplan (any 90-motorvarmare-static*.yaml except the stable name).
newest_candidate() {
  local f newest=""
  for f in "$NETPLAN_DIR"/90-motorvarmare-static*.yaml; do
    [[ -e $f && $f != "$NETPLAN_STABLE" ]] || continue
    if [[ -z $newest || $f -nt $newest ]]; then
      newest=$f
    fi
  done
  [[ -n $newest ]] || return 1
  echo "$newest"
}

# stash_stable BACKUP: moves an existing stable config aside before netplan try, so that
# the candidate alone defines eth0 during the trial (otherwise addresses and routes are merged)
# and so that rollback can restore it.
stash_stable() {
  local backup=$1
  if [[ -f $NETPLAN_STABLE ]]; then
    mv "$NETPLAN_STABLE" "$backup"
  fi
}

# promote_candidate: renames netplan's file to the stable name.
promote_candidate() {
  local newest
  newest=$(newest_candidate) || return 1
  mv -f "$newest" "$NETPLAN_STABLE" || return 1
  chmod 600 "$NETPLAN_STABLE"
}

verify_static() {
  local addrs profile
  addrs=$(ip -4 -o addr show eth0)
  [[ $addrs == *" $CIDR "* ]] || return 1
  for profile in "$NM_PROFILES"/netplan-eth0*.nmconnection; do
    [[ -e $profile ]] && grep -q 'method=manual' "$profile" && return 0
  done
  return 1
}

# rollback BACKUP: removes candidate files, restores a previous stable config and applies.
rollback() {
  local backup=$1 f
  for f in "$NETPLAN_DIR"/90-motorvarmare-static*.yaml; do
    [[ -e $f ]] && rm -f "$f"
  done
  if [[ -f $backup ]]; then
    cp "$backup" "$NETPLAN_STABLE"
    chmod 600 "$NETPLAN_STABLE"
  fi
  netplan apply
}

set_static() {
  local yaml tmp candidate backup try_rc=0 failed=0
  require_root
  check_network_control

  yaml=$(render_netplan_yaml "$CIDR" "$GATEWAY" "$DNS")
  if [[ $(ip -4 -o addr show eth0) == *" $CIDR "* && -f $NETPLAN_STABLE && $(< "$NETPLAN_STABLE") == "$yaml" ]]; then
    log_info "eth0 already has $CIDR and the configuration is in place; nothing to do."
    return 0
  fi

  tmp=$(umask 077 && mktemp -d)
  candidate="$tmp/90-motorvarmare-static.yaml"
  backup="$tmp/stable.bak"
  (umask 077 && printf '%s\n' "$yaml" > "$candidate")

  stash_stable "$backup"
  log_info "Trying $CIDR via netplan try. Confirm with ENTER within 5 minutes, otherwise the change is rolled back."
  netplan try --config-file "$candidate" --timeout 300 || try_rc=$?
  ((try_rc == 0)) || failed=1
  if ((!failed)); then promote_candidate || failed=1; fi
  if ((!failed)); then verify_static || failed=1; fi

  if ((failed)); then
    rollback "$backup"
    rm -rf "$tmp"
    die "The change was rolled back – the Pi is running with its previous network settings."
  fi
  rm -rf "$tmp"
  log_info "Static IP set: $CIDR (gateway $GATEWAY, dns $DNS)"
  ip -4 -o addr show eth0
}

remove_static() {
  local f
  require_root
  for f in "$NETPLAN_DIR"/90-motorvarmare-static*.yaml; do
    [[ -e $f ]] && rm -f "$f"
  done
  netplan apply
  log_info "Back to DHCP. New address:"
  ip -4 -o addr show eth0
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
