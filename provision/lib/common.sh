#!/usr/bin/env bash
# Shared helper functions for the provisioning scripts.
# The library is sourced and does not set set -e itself; it is inherited from the caller.

CHECK_FAILURES=0

log_info() { printf '[info] %s\n' "$*" >&2; }
log_warn() { printf '[warning] %s\n' "$*" >&2; }

die() {
  printf '[error] %s\n' "$*" >&2
  exit 1
}

# load_env FILE KEY...
# Reads KEY=value lines literally (without source) into the global
# assoc array ENV, which the caller must have declared with `declare -gA ENV`.
load_env() {
  local file=$1
  shift
  local owners=${ENV_ALLOWED_OWNERS:-"mv root"}
  local line key value n=0 owner allowed ok=0 k

  [[ -f $file ]] || die "Cannot find $file"
  [[ $(stat -c %a "$file") == 600 ]] || die "$file must have mode 600 (run: chmod 600 $file)"
  owner=$(stat -c %U "$file")
  for allowed in $owners; do
    [[ $owner == "$allowed" ]] && ok=1
  done
  ((ok)) || die "$file is owned by $owner; allowed owners: $owners"

  while IFS= read -r line || [[ -n $line ]]; do
    n=$((n + 1))
    [[ $line == *$'\r'* ]] && die "$file line $n contains \r (CRLF line ending); save the file with LF"
    [[ -z $line || $line == \#* ]] && continue
    if [[ $line =~ ^([A-Z_][A-Z0-9_]*)=(.*)$ ]]; then
      key=${BASH_REMATCH[1]}
      value=${BASH_REMATCH[2]}
      ENV["$key"]=$value
    else
      die "$file line $n is invalid (expected KEY=value)"
    fi
  done < "$file"

  for k in "$@"; do
    [[ -n ${ENV[$k]:-} ]] || die "$file has no value for $k"
  done
}

# install_if_changed SRC DEST MODE OWNER:GROUP
# Returns 0 if the file was written, 1 if content, mode and owner already matched.
install_if_changed() {
  local src=$1 dest=$2 mode=$3 owner=$4
  if [[ -f $dest ]] \
    && cmp -s "$src" "$dest" \
    && [[ $(stat -c %a "$dest") == "$mode" ]] \
    && [[ $(stat -c %U:%G "$dest") == "$owner" ]]; then
    return 1
  fi
  install -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$src" "$dest"
  return 0
}

# write_if_changed DEST MODE OWNER:GROUP  (content from stdin)
# Same return values as install_if_changed.
write_if_changed() {
  local dest=$1 mode=$2 owner=$3 tmp rc=0
  tmp=$(umask 077 && mktemp "$(dirname "$dest")/.write_if_changed.XXXXXX")
  cat > "$tmp"
  install_if_changed "$tmp" "$dest" "$mode" "$owner" || rc=$?
  rm -f "$tmp"
  return "$rc"
}

# check NAME FIX -- CMD...
# Prints OK/FAIL and increments CHECK_FAILURES on failure. Not affected by set -e.
check() {
  local name=$1 fix=$2
  shift 3
  if "$@" > /dev/null 2>&1; then
    printf 'OK   %s\n' "$name"
  else
    printf 'FAIL %s – fix: %s\n' "$name" "$fix"
    CHECK_FAILURES=$((CHECK_FAILURES + 1))
  fi
  return 0
}

checks_result() {
  [[ $CHECK_FAILURES -eq 0 ]]
}
