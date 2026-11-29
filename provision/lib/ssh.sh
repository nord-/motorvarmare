#!/usr/bin/env bash
# Validering av authorized_keys inför SSH-härdning.

# authorized_keys_valid FILE: 0 om filen finns, har minst en nyckelrad och varje
# rad som inte är tom eller en kommentar godkänns av ssh-keygen.
authorized_keys_valid() {
  local file=$1 line keys=0
  [[ -f $file ]] || return 1
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line#"${line%%[![:space:]]*}"}
    [[ -z $line || $line == \#* ]] && continue
    ssh-keygen -lf <(printf '%s\n' "$line") > /dev/null 2>&1 || return 1
    keys=$((keys + 1))
  done < "$file"
  ((keys > 0))
}
