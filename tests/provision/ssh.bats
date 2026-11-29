#!/usr/bin/env bats

setup() {
  source "$BATS_TEST_DIRNAME/../../provision/lib/ssh.sh"
  ssh-keygen -q -t ed25519 -N '' -f "$BATS_TEST_TMPDIR/k"
  KEY=$(cat "$BATS_TEST_TMPDIR/k.pub")
  F="$BATS_TEST_TMPDIR/authorized_keys"
}

@test "giltig nyckel ger 0" {
  echo "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 0 ]
}

@test "giltig nyckel plus kommentar och tom rad ger 0" {
  printf '# kommentar\n%s\n\n' "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 0 ]
}

@test "giltig nyckel plus trasig rad ger 1" {
  printf '%s\nssh-ed25519 trasig\n' "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "tom fil ger 1" {
  : > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "bara kommentarer ger 1" {
  printf '# bara kommentar\n' > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "saknad fil ger 1" {
  run authorized_keys_valid "$BATS_TEST_TMPDIR/finns-inte"
  [ "$status" -eq 1 ]
}
