#!/usr/bin/env bash
# Sätter statisk IP på eth0 via netplan, med återställning om ändringen inte bekräftas.
# Körs som root på plats i klubben, helst via SSH över Tailscale-adressen.
#   set-static-ip.sh <ip/prefix> <gateway> [dns]
#   set-static-ip.sh --remove          (tillbaka till DHCP)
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
Användning:
  set-static-ip.sh <ip/prefix> <gateway> [dns]   (dns är gatewayen om den utelämnas)
  set-static-ip.sh --remove                      (tillbaka till DHCP)
USAGE
}

# parse_args ARG...: sätter MODE, CIDR, GATEWAY och DNS; anropar die vid fel.
parse_args() {
  if [[ ${1:-} == --remove ]]; then
    [[ $# -eq 1 ]] || { usage; die "--remove tar inga fler argument"; }
    MODE="remove"
    return 0
  fi
  if [[ $# -lt 2 || $# -gt 3 ]]; then
    usage
    die "Fel antal argument"
  fi
  CIDR=$1
  GATEWAY=$2
  DNS=${3:-$2}
  valid_cidr "$CIDR" || die "Ogiltig adress/prefix: $CIDR (förväntat t.ex. 192.168.1.50/24)"
  valid_ipv4 "$GATEWAY" || die "Ogiltig gateway: $GATEWAY"
  valid_ipv4 "$DNS" || die "Ogiltig DNS: $DNS"
  same_subnet "$CIDR" "$GATEWAY" || die "Gatewayen $GATEWAY ligger utanför subnätet $CIDR"
  MODE="set"
}

require_root() {
  [[ $EUID -eq 0 ]] || die "Skriptet måste köras som root (sudo)."
}

# check_network_control: eth0 ska styras av netplan och inte av en fristående NM-profil.
check_network_control() {
  local name dev
  [[ -n $(netplan get ethernets.eth0 2> /dev/null) ]] \
    || die "eth0 finns inte i netplan-konfigurationen; avbryter."
  while IFS=: read -r name dev; do
    if [[ $dev == eth0 && $name != netplan-* ]]; then
      die "eth0 styrs av en fristående NetworkManager-profil ('$name'), inte av netplan. Två profiler skulle konkurrera; ta bort eller byt namn på profilen först."
    fi
  done < <(nmcli -t -f NAME,DEVICE connection show --active)
}

# newest_candidate: skriver sökvägen till den nyaste netplan-filen som netplan try lagt
# i /etc/netplan (alla 90-motorvarmare-static*.yaml utom det stabila namnet).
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

# stash_stable BACKUP: flyttar undan en befintlig stabil konfig före netplan try, så att
# kandidaten ensam definierar eth0 under provet (annars slås adresser och rutter ihop)
# och så att rollback kan återställa den.
stash_stable() {
  local backup=$1
  if [[ -f $NETPLAN_STABLE ]]; then
    mv "$NETPLAN_STABLE" "$backup"
  fi
}

# promote_candidate: byter namn på netplans fil till det stabila namnet.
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

# rollback BACKUP: tar bort kandidatfiler, återställer ett tidigare stabilt konfig och tillämpar.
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
    log_info "eth0 har redan $CIDR och konfigurationen är på plats; inget att göra."
    return 0
  fi

  tmp=$(umask 077 && mktemp -d)
  candidate="$tmp/90-motorvarmare-static.yaml"
  backup="$tmp/stable.bak"
  (umask 077 && printf '%s\n' "$yaml" > "$candidate")

  stash_stable "$backup"
  log_info "Provar $CIDR via netplan try. Bekräfta med ENTER inom 5 minuter, annars återställs ändringen."
  netplan try --config-file "$candidate" --timeout 300 || try_rc=$?
  ((try_rc == 0)) || failed=1
  if ((!failed)); then promote_candidate || failed=1; fi
  if ((!failed)); then verify_static || failed=1; fi

  if ((failed)); then
    rollback "$backup"
    rm -rf "$tmp"
    die "Ändringen återställdes – Pi:n kör med tidigare nätverksinställning."
  fi
  rm -rf "$tmp"
  log_info "Statisk IP satt: $CIDR (gateway $GATEWAY, dns $DNS)"
  ip -4 -o addr show eth0
}

remove_static() {
  local f
  require_root
  for f in "$NETPLAN_DIR"/90-motorvarmare-static*.yaml; do
    [[ -e $f ]] && rm -f "$f"
  done
  netplan apply
  log_info "Tillbaka till DHCP. Ny adress:"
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
