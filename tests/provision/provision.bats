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
