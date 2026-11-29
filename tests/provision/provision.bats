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
