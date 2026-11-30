#!/usr/bin/env bash
# Validation of IPv4/CIDR and rendering of netplan YAML for a static IP.

# valid_ipv4 IP: four octets 0–255 without leading zeros.
valid_ipv4() {
  local ip=$1 oct
  local -a octets
  [[ $ip =~ ^[0-9]+(\.[0-9]+){3}$ ]] || return 1
  IFS=. read -ra octets <<< "$ip"
  for oct in "${octets[@]}"; do
    [[ $oct =~ ^(0|[1-9][0-9]{0,2})$ ]] || return 1
    ((oct <= 255)) || return 1
  done
}

# valid_cidr CIDR: IP/prefix with prefix 1–32.
valid_cidr() {
  local cidr=$1 prefix
  [[ $cidr == */* ]] || return 1
  prefix=${cidr#*/}
  [[ $prefix =~ ^[0-9]{1,2}$ ]] || return 1
  ((10#$prefix >= 1 && 10#$prefix <= 32)) || return 1
  valid_ipv4 "${cidr%/*}"
}

# _ipv4_to_int IP: writes the address as an integer.
_ipv4_to_int() {
  local -a o
  IFS=. read -ra o <<< "$1"
  echo $(((o[0] << 24) | (o[1] << 16) | (o[2] << 8) | o[3]))
}

# same_subnet CIDR IP: 0 if IP is within the CIDR's network.
same_subnet() {
  local cidr=$1 ip=$2 prefix mask net addr
  valid_cidr "$cidr" && valid_ipv4 "$ip" || return 1
  prefix=${cidr#*/}
  mask=$(((0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF))
  net=$(_ipv4_to_int "${cidr%/*}")
  addr=$(_ipv4_to_int "$ip")
  (((net & mask) == (addr & mask)))
}

# render_netplan_yaml CIDR GATEWAY DNS: writes YAML to stdout.
render_netplan_yaml() {
  local cidr=$1 gateway=$2 dns=$3
  cat <<YAML
network:
  version: 2
  renderer: NetworkManager
  ethernets:
    eth0:
      dhcp4: false
      addresses: [$cidr]
      routes:
        - to: default
          via: $gateway
      nameservers:
        addresses: [$dns]
YAML
}
