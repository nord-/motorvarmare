#!/bin/bash
# Runs a command as non-root with the host's uid/gid and a passwd entry, so that
# `id -un` and ssh-keygen work. Used by CI for bats (HOST_UID, HOST_GID).
set -euo pipefail
: "${HOST_UID:?HOST_UID is missing}" "${HOST_GID:?HOST_GID is missing}"
getent group "$HOST_GID" > /dev/null || groupadd -g "$HOST_GID" tester
useradd -M -d /tmp -u "$HOST_UID" -g "$HOST_GID" tester
exec runuser -u tester -- "$@"
