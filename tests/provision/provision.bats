#!/usr/bin/env bats

PROVISION="$BATS_TEST_DIRNAME/../../provision/provision.sh"

@test "sourcing kör inte main" {
  run bash -c 'source "$1" && declare -F step_precheck' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "step_precheck" ]
}

@test "step_precheck kräver root" {
  [ "$EUID" -ne 0 ] || skip "körs som root"
  run bash -c 'source "$1" && step_precheck' _ "$PROVISION"
  [ "$status" -ne 0 ]
  [[ "$output" == *root* ]]
}

@test "mqtt_passwd_fingerprint är deterministisk och känslig för lösenord" {
  expected=$(printf 'shelly:s1\nmotorvarmare:a1\n' | sha256sum | cut -d' ' -f1)
  run bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=s1; ENV[MQTT_APP_PASSWORD]=a1; mqtt_passwd_fingerprint' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$expected" ]
  run bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=s1; ENV[MQTT_APP_PASSWORD]=a2; mqtt_passwd_fingerprint' _ "$PROVISION"
  [ "$output" != "$expected" ]
}

@test "mqtt_client_env skapar privata konfigfiler" {
  run bash -c 'source "$1"; mqtt_client_env u1 p1' _ "$PROVISION"
  [ "$status" -eq 0 ]
  dir="$output"
  [ -d "$dir" ]
  [ "$(stat -c %a "$dir")" = "700" ]
  grep -qx -e '-u u1' "$dir/mosquitto_sub"
  grep -qx -e '-P p1' "$dir/mosquitto_sub"
  grep -qx -e '-u u1' "$dir/mosquitto_pub"
  grep -qx -e '-P p1' "$dir/mosquitto_pub"
  [[ "$output" != *"-P"* ]]
  rm -rf "$dir"
}

@test "step_summary städar klientkonfigen och returnerar 1 vid FEL" {
  d=$(mktemp -d)
  run bash -c 'source "$1"; D=$2; mqtt_client_env() { echo "$D"; }
    check() { CHECK_FAILURES=$((CHECK_FAILURES + 1)); }
    ENV[MQTT_APP_PASSWORD]=x; step_summary' _ "$PROVISION" "$d"
  [ "$status" -eq 1 ]
  [ ! -d "$d" ]
  rm -rf "$d"
}

@test "log2ram_size_ok tål blanksteg runt findmnts värde (' 128M')" {
  run bash -c 'source "$1"; log2ram_size_ok " 128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok "128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok " 40M"' _ "$PROVISION"
  [ "$status" -eq 1 ]
}
