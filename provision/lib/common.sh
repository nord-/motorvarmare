#!/usr/bin/env bash
# Gemensamma hjälpfunktioner för provisioneringsskripten.
# Biblioteket sourcas och sätter inte set -e självt; det ärvs från anroparen.

CHECK_FAILURES=0

log_info() { printf '[info] %s\n' "$*" >&2; }
log_warn() { printf '[varning] %s\n' "$*" >&2; }

die() {
  printf '[fel] %s\n' "$*" >&2
  exit 1
}

# load_env FILE KEY...
# Läser NYCKEL=värde-rader bokstavligt (utan source) till den globala
# assoc-arrayen ENV, som anroparen måste ha deklarerat med `declare -gA ENV`.
load_env() {
  local file=$1
  shift
  local owners=${ENV_ALLOWED_OWNERS:-"mv root"}
  local line key value n=0 owner allowed ok=0 k

  [[ -f $file ]] || die "Hittar inte $file"
  [[ $(stat -c %a "$file") == 600 ]] || die "$file måste ha mod 600 (kör: chmod 600 $file)"
  owner=$(stat -c %U "$file")
  for allowed in $owners; do
    [[ $owner == "$allowed" ]] && ok=1
  done
  ((ok)) || die "$file ägs av $owner; tillåtna ägare: $owners"

  while IFS= read -r line || [[ -n $line ]]; do
    n=$((n + 1))
    [[ $line == *$'\r'* ]] && die "$file rad $n innehåller \r (CRLF-radslut); spara filen med LF"
    [[ -z $line || $line == \#* ]] && continue
    if [[ $line =~ ^([A-Z_][A-Z0-9_]*)=(.*)$ ]]; then
      key=${BASH_REMATCH[1]}
      value=${BASH_REMATCH[2]}
      ENV["$key"]=$value
    else
      die "$file rad $n är ogiltig (förväntat NYCKEL=värde)"
    fi
  done < "$file"

  for k in "$@"; do
    [[ -n ${ENV[$k]:-} ]] || die "$file saknar värde för $k"
  done
}

# install_if_changed SRC DEST MODE OWNER:GROUP
# Returnerar 0 om filen skrevs, 1 om innehåll, mod och ägare redan stämde.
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

# write_if_changed DEST MODE OWNER:GROUP  (innehåll från stdin)
# Samma returvärden som install_if_changed.
write_if_changed() {
  local dest=$1 mode=$2 owner=$3 tmp rc=0
  tmp=$(umask 077 && mktemp "$(dirname "$dest")/.write_if_changed.XXXXXX")
  cat > "$tmp"
  install_if_changed "$tmp" "$dest" "$mode" "$owner" || rc=$?
  rm -f "$tmp"
  return "$rc"
}

# check NAME FIX -- CMD...
# Skriver OK/FEL och räknar upp CHECK_FAILURES vid fel. Påverkas inte av set -e.
check() {
  local name=$1 fix=$2
  shift 3
  if "$@" > /dev/null 2>&1; then
    printf 'OK   %s\n' "$name"
  else
    printf 'FEL  %s – åtgärd: %s\n' "$name" "$fix"
    CHECK_FAILURES=$((CHECK_FAILURES + 1))
  fi
  return 0
}

checks_result() {
  [[ $CHECK_FAILURES -eq 0 ]]
}
