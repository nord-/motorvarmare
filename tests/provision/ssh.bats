#!/usr/bin/env bats

setup() {
  source "$BATS_TEST_DIRNAME/../../provision/lib/ssh.sh"
  ssh-keygen -q -t ed25519 -N '' -f "$BATS_TEST_TMPDIR/k"
  KEY=$(cat "$BATS_TEST_TMPDIR/k.pub")
  F="$BATS_TEST_TMPDIR/authorized_keys"
}

@test "valid key gives 0" {
  echo "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 0 ]
}

@test "valid key plus comment and empty line gives 0" {
  printf '# comment\n%s\n\n' "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 0 ]
}

@test "valid key plus broken line gives 1" {
  printf '%s\nssh-ed25519 broken\n' "$KEY" > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "empty file gives 1" {
  : > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "only comments gives 1" {
  printf '# only a comment\n' > "$F"
  run authorized_keys_valid "$F"
  [ "$status" -eq 1 ]
}

@test "missing file gives 1" {
  run authorized_keys_valid "$BATS_TEST_TMPDIR/does-not-exist"
  [ "$status" -eq 1 ]
}
