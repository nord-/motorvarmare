#!/usr/bin/env bats

setup() {
  source "$BATS_TEST_DIRNAME/../../provision/lib/netplan.sh"
}

@test "valid_ipv4 accepts a valid address" {
  run valid_ipv4 192.168.1.50
  [ "$status" -eq 0 ]
}

@test "valid_ipv4 rejects invalid addresses" {
  for ip in 192.168.1 192.168.1.256 192.168.01.5 192.168.1.5.6 a.b.c.d ""; do
    run valid_ipv4 "$ip"
    [ "$status" -eq 1 ]
  done
}

@test "valid_cidr accepts 192.168.1.50/24" {
  run valid_cidr 192.168.1.50/24
  [ "$status" -eq 0 ]
}

@test "valid_cidr rejects invalid values" {
  for c in 192.168.1.50/33 192.168.1.50/0 192.168.1.256/24 192.168.01.5/24 192.168.1.50 192.168.1.50/ 192.168.1.50/x; do
    run valid_cidr "$c"
    [ "$status" -eq 1 ]
  done
}

@test "same_subnet: same network gives 0" {
  run same_subnet 192.168.1.50/24 192.168.1.1
  [ "$status" -eq 0 ]
}

@test "same_subnet: other network gives 1" {
  run same_subnet 192.168.1.50/24 192.168.2.1
  [ "$status" -eq 1 ]
}

@test "same_subnet: /8 works" {
  run same_subnet 10.0.0.5/8 10.255.0.1
  [ "$status" -eq 0 ]
}

@test "same_subnet: /32 requires an identical address" {
  run same_subnet 10.0.0.5/32 10.0.0.6
  [ "$status" -eq 1 ]
  run same_subnet 10.0.0.5/32 10.0.0.5
  [ "$status" -eq 0 ]
}

@test "render_netplan_yaml gives exactly the expected text" {
  expected=$(cat <<'YAML'
network:
  version: 2
  renderer: NetworkManager
  ethernets:
    eth0:
      dhcp4: false
      addresses: [192.168.1.50/24]
      routes:
        - to: default
          via: 192.168.1.1
      nameservers:
        addresses: [192.168.1.1]
YAML
)
  run render_netplan_yaml 192.168.1.50/24 192.168.1.1 192.168.1.1
  [ "$status" -eq 0 ]
  [ "$output" = "$expected" ]
}
