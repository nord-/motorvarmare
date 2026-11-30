#!/usr/bin/env bats

setup() {
  export ENV_ALLOWED_OWNERS
  ENV_ALLOWED_OWNERS="$(id -un)"
  source "$BATS_TEST_DIRNAME/../../provision/lib/common.sh"
  declare -gA ENV=()
  F="$BATS_TEST_TMPDIR/provision.env"
}

mkenv() {
  printf '%s\n' "$@" > "$F"
  chmod 600 "$F"
}

@test "load_env reads values literally" {
  mkenv 'MQTT_APP_PASSWORD=a=b $c #d e'
  load_env "$F" MQTT_APP_PASSWORD
  [ "${ENV[MQTT_APP_PASSWORD]}" = 'a=b $c #d e' ]
}

@test "load_env skips comments and empty lines" {
  mkenv '# comment' '' 'A=1' '' '# more'
  load_env "$F" A
  [ "${ENV[A]}" = "1" ]
}

@test "load_env rejects CR" {
  printf 'A=x\r\n' > "$F"
  chmod 600 "$F"
  run load_env "$F" A
  [ "$status" -ne 0 ]
  [[ "$output" == *'\r'* ]]
}

@test "load_env rejects mode 644" {
  mkenv 'A=1'
  chmod 644 "$F"
  run load_env "$F" A
  [ "$status" -ne 0 ]
}

@test "load_env rejects wrong owner" {
  mkenv 'A=1'
  ENV_ALLOWED_OWNERS=nobody
  run load_env "$F" A
  [ "$status" -ne 0 ]
}

@test "load_env rejects missing file" {
  run load_env "$BATS_TEST_TMPDIR/does-not-exist" A
  [ "$status" -ne 0 ]
}

@test "load_env rejects missing key" {
  mkenv 'A=1'
  run load_env "$F" A B
  [ "$status" -ne 0 ]
}

@test "load_env rejects empty value" {
  mkenv 'A='
  run load_env "$F" A
  [ "$status" -ne 0 ]
}

@test "load_env rejects invalid line" {
  mkenv 'foo bar'
  run load_env "$F" A
  [ "$status" -ne 0 ]
}

@test "install_if_changed writes new file" {
  src="$BATS_TEST_TMPDIR/src"; dest="$BATS_TEST_TMPDIR/dest"
  echo hello > "$src"
  run install_if_changed "$src" "$dest" 640 "$(id -un):$(id -gn)"
  [ "$status" -eq 0 ]
  [ "$(stat -c %a "$dest")" = "640" ]
  m1=$(stat -c %Y "$dest")
  sleep 1
  run install_if_changed "$src" "$dest" 640 "$(id -un):$(id -gn)"
  [ "$status" -eq 1 ]
  [ "$(stat -c %Y "$dest")" = "$m1" ]
}

@test "install_if_changed writes on changed content" {
  src="$BATS_TEST_TMPDIR/src"; dest="$BATS_TEST_TMPDIR/dest"
  echo hello > "$src"
  install_if_changed "$src" "$dest" 640 "$(id -un):$(id -gn)"
  echo other > "$src"
  run install_if_changed "$src" "$dest" 640 "$(id -un):$(id -gn)"
  [ "$status" -eq 0 ]
  [ "$(cat "$dest")" = "other" ]
}

@test "write_if_changed writes new file" {
  dest="$BATS_TEST_TMPDIR/dest"
  run bash -c 'source "$1"; echo hello | write_if_changed "$2" 640 "$3"' _ \
    "$BATS_TEST_DIRNAME/../../provision/lib/common.sh" "$dest" "$(id -un):$(id -gn)"
  [ "$status" -eq 0 ]
  [ "$(stat -c %a "$dest")" = "640" ]
  m1=$(stat -c %Y "$dest")
  sleep 1
  run bash -c 'source "$1"; echo hello | write_if_changed "$2" 640 "$3"' _ \
    "$BATS_TEST_DIRNAME/../../provision/lib/common.sh" "$dest" "$(id -un):$(id -gn)"
  [ "$status" -eq 1 ]
  [ "$(stat -c %Y "$dest")" = "$m1" ]
}

@test "write_if_changed writes on changed content" {
  dest="$BATS_TEST_TMPDIR/dest"
  echo hello | write_if_changed "$dest" 640 "$(id -un):$(id -gn)"
  run bash -c 'source "$1"; echo other | write_if_changed "$2" 640 "$3"' _ \
    "$BATS_TEST_DIRNAME/../../provision/lib/common.sh" "$dest" "$(id -un):$(id -gn)"
  [ "$status" -eq 0 ]
  [ "$(cat "$dest")" = "other" ]
}

@test "check counts failures without aborting" {
  run bash -c 'set -euo pipefail; source "$1"; CHECK_FAILURES=0
    check a x -- true; check b y -- false
    echo "FAIL=$CHECK_FAILURES"; checks_result || echo "rc=$?"' _ \
    "$BATS_TEST_DIRNAME/../../provision/lib/common.sh"
  [ "$status" -eq 0 ]
  [[ "$output" == *"OK   a"* ]]
  [[ "$output" == *"FAIL b – fix: y"* ]]
  [[ "$output" == *"FAIL=1"* ]]
  [[ "$output" == *"rc=1"* ]]
}
