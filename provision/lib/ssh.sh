#!/usr/bin/env bash
# Validation of authorized_keys before SSH hardening.

# authorized_keys_valid FILE: 0 if the file exists, has at least one key line and every
# line that is not empty or a comment is accepted by ssh-keygen.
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
