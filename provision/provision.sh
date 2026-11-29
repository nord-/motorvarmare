#!/usr/bin/env bash
# Provisionerar Raspberry Pi:n för motorvärmarstyrningen. Idempotent; körs som root.
# Se docs/provisionering.md och docs/superpowers/specs/2026-11-29-pi-provisionering-design.md.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
FILES_DIR="$REPO_DIR/provision/files"

# shellcheck source=lib/common.sh
source "$REPO_DIR/provision/lib/common.sh"

declare -gA ENV=()
NEEDS_REBOOT=0

# Steg 1: förkontroll.
step_precheck() {
  [[ $EUID -eq 0 ]] || die "Skriptet måste köras som root (sudo)."
  load_env "$REPO_DIR/provision/provision.env" MQTT_SHELLY_PASSWORD MQTT_APP_PASSWORD
}

# Steg 2: paket. Ingen full uppgradering, så en omkörning drar aldrig in ny kärna.
step_packages() {
  log_info "Installerar paket"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y mosquitto mosquitto-clients unattended-upgrades log2ram rsync
}

# Steg 3: tidszon och klocka.
step_time() {
  if [[ $(timedatectl show -p Timezone --value) != "Europe/Stockholm" ]]; then
    log_info "Sätter tidszon Europe/Stockholm"
    timedatectl set-timezone Europe/Stockholm
  fi
  systemctl enable systemd-time-wait-sync.service
}

# Steg 4: SD-skonsamhet (journald; log2ram aktiveras vid omstart).
step_logging() {
  install -d -m 755 /etc/systemd/journald.conf.d
  if install_if_changed "$FILES_DIR/journald/90-motorvarmare.conf" \
    /etc/systemd/journald.conf.d/90-motorvarmare.conf 644 root:root; then
    log_info "Installerade journald-konfig; startar om systemd-journald"
    systemctl restart systemd-journald
  fi

  if [[ $(findmnt -n -o SOURCE /var/log || true) != "log2ram" ]]; then
    local used_mb
    used_mb=$(du -sm /var/log | cut -f1)
    if ((used_mb >= 100)); then
      log_info "/var/log är ${used_mb} MB (RAM-disken är 128 MB); rensar journalen till 40M"
      journalctl --vacuum-size=40M
    fi
    log_warn "log2ram är inte aktiv än; omstart krävs"
    # shellcheck disable=SC2034  # läses av step_summary (uppgift 7)
    NEEDS_REBOOT=1
  fi
}

step_summary() {
  return 0
}

main() {
  step_precheck
  step_packages
  step_time
  step_logging
  step_summary
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
