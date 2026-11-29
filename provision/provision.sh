#!/usr/bin/env bash
# Provisionerar Raspberry Pi:n för motorvärmarstyrningen. Idempotent; körs som root.
# Se docs/provisionering.md och docs/superpowers/specs/2026-11-29-pi-provisionering-design.md.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
FILES_DIR="$REPO_DIR/provision/files"

# shellcheck source=lib/common.sh
source "$REPO_DIR/provision/lib/common.sh"
# shellcheck source=lib/ssh.sh
source "$REPO_DIR/provision/lib/ssh.sh"

declare -gA ENV=()
NEEDS_REBOOT=0

# install_logged SRC DEST MODE OWNER:GROUP: som install_if_changed, men loggar när filen skrevs.
install_logged() {
  local rc=0
  install_if_changed "$@" || rc=$?
  if ((rc == 0)); then
    log_info "Installerade $2"
  fi
  return "$rc"
}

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

MQTT_STATE_DIR=/var/lib/motorvarmare-provision
MQTT_PASSWD=/etc/mosquitto/passwd

# mqtt_passwd_fingerprint: sha256 (hex) av kontona och deras lösenord.
mqtt_passwd_fingerprint() {
  printf 'shelly:%s
motorvarmare:%s
' "${ENV[MQTT_SHELLY_PASSWORD]}" "${ENV[MQTT_APP_PASSWORD]}"     | sha256sum | cut -d' ' -f1
}

# _mqtt_passwd_stale FINGERPRINT: 0 om lösenordsfilen måste byggas om.
_mqtt_passwd_stale() {
  local fp=$1 fp_file="$MQTT_STATE_DIR/mqtt-passwd.sha256"
  [[ -f $MQTT_PASSWD ]] || return 0
  [[ $(stat -c '%U:%G %a' "$MQTT_PASSWD") == "mosquitto:mosquitto 600" ]] || return 0
  [[ -f $fp_file && $(< "$fp_file") == "$fp" ]] || return 0
  return 1
}

# _mqtt_passwd_rebuild FINGERPRINT: bygger lösenordsfilen atomiskt; lösenord når aldrig argumentlistan.
_mqtt_passwd_rebuild() {
  local fp=$1 tmp
  tmp=$(umask 077 && mktemp /etc/mosquitto/.passwd.XXXXXX)
  printf 'shelly:%s
motorvarmare:%s
' "${ENV[MQTT_SHELLY_PASSWORD]}" "${ENV[MQTT_APP_PASSWORD]}" > "$tmp"
  mosquitto_passwd -U "$tmp"
  chown mosquitto:mosquitto "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$MQTT_PASSWD"
  (umask 077 && printf '%s
' "$fp" > "$MQTT_STATE_DIR/mqtt-passwd.sha256")
}

# Steg 5: Mosquitto. Lösenordsfilen byggs först: konfigen pekar på den, och en omstart utan den misslyckas.
step_mosquitto() {
  local fp passwd_changed=0
  install -d -m 700 "$MQTT_STATE_DIR"

  fp=$(mqtt_passwd_fingerprint)
  if _mqtt_passwd_stale "$fp"; then
    log_info "Bygger om Mosquittos lösenordsfil"
    _mqtt_passwd_rebuild "$fp"
    passwd_changed=1
  fi

  if install_logged "$FILES_DIR/mosquitto/motorvarmare.conf"     /etc/mosquitto/conf.d/motorvarmare.conf 644 root:root; then
    systemctl restart mosquitto
    rm -f /var/log/mosquitto/mosquitto.log*
  elif ((passwd_changed)); then
    systemctl reload mosquitto
  fi
}

# Steg 6: Tailscale.
step_tailscale() {
  if ! command -v tailscale > /dev/null; then
    local codename base=https://pkgs.tailscale.com/stable/debian tmp
    # shellcheck disable=SC1091
    codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
    log_info "Installerar Tailscale ($codename)"
    tmp=$(mktemp -d)
    curl -fsSL "$base/$codename.noarmor.gpg" -o "$tmp/keyring.gpg"
    curl -fsSL "$base/$codename.tailscale-keyring.list" -o "$tmp/tailscale.list"
    install -m 644 -o root -g root "$tmp/keyring.gpg" /usr/share/keyrings/tailscale-archive-keyring.gpg
    install -m 644 -o root -g root "$tmp/tailscale.list" /etc/apt/sources.list.d/tailscale.list
    rm -rf "$tmp"
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y tailscale
  fi
  if ! tailscale status > /dev/null 2>&1; then
    log_info "Tailscale är inte inloggat; kör tailscale up (öppna länken som skrivs ut)"
    tailscale up
  fi
  tailscale set --auto-update
}

# Steg 7: grund för appen (användare, katalog, env-fil).
step_app_base() {
  id motorvarmare > /dev/null 2>&1     || useradd --system --no-create-home --shell /usr/sbin/nologin motorvarmare
  install -d -m 755 /etc/motorvarmare
  if printf 'MQTT_HOST=127.0.0.1
MQTT_USER=motorvarmare
MQTT_PASSWORD=%s
' "${ENV[MQTT_APP_PASSWORD]}"     | write_if_changed /etc/motorvarmare/motorvarmare.env 600 root:root; then
    log_info "Skrev /etc/motorvarmare/motorvarmare.env"
  fi
}

# Steg 8: automatiska uppdateringar.
step_upgrades() {
  install_logged "$FILES_DIR/apt/52motorvarmare-upgrades"     /etc/apt/apt.conf.d/52motorvarmare-upgrades 644 root:root || true
}

# Steg 9: SSH-härdning. Villkoren styr bara första installationen; en befintlig fil behålls alltid.
step_ssh() {
  local dest=/etc/ssh/sshd_config.d/00-motorvarmare.conf
  local keys=/home/mv/.ssh/authorized_keys
  local -a missing=()
  local accepted

  if [[ -f $dest ]]; then
    log_info "SSH-härdningen finns redan; behåller $dest"
    return 0
  fi

  authorized_keys_valid "$keys" || missing+=("en giltig $keys (varje rad måste vara en riktig nyckel)")
  accepted=$(journalctl -u ssh.service --grep 'Accepted publickey for mv ' -o cat -n 1 2> /dev/null || true)
  [[ -n $accepted ]] || missing+=("en inloggning som mv med nyckel (ingen träff i journalen)")

  if ((${#missing[@]} > 0)); then
    log_warn "Lämnar lösenordsinloggning på; saknas: $(IFS=';'; echo "${missing[*]}")"
    return 0
  fi

  install_logged "$FILES_DIR/ssh/00-motorvarmare.conf" "$dest" 644 root:root || true
  if sshd -t; then
    systemctl reload ssh
  else
    rm -f "$dest"
    die "sshd -t underkände konfigurationen; härdningen återtogs"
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
  step_mosquitto
  step_tailscale
  step_app_base
  step_upgrades
  step_ssh
  step_summary
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
