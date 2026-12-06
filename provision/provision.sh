#!/usr/bin/env bash
# Provisions the Raspberry Pi for the engine heater control. Idempotent; run as root.
# See docs/provisionering.md and docs/superpowers/specs/2026-11-29-pi-provisionering-design.md.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
FILES_DIR="$REPO_DIR/provision/files"

# shellcheck source=lib/common.sh
source "$REPO_DIR/provision/lib/common.sh"
# shellcheck source=lib/ssh.sh
source "$REPO_DIR/provision/lib/ssh.sh"

declare -gA ENV=()
NEEDS_REBOOT=0
# RESTART[core|web|myweblog]=1: the service must be restarted (changed unit file, env file, credential or code).
declare -gA RESTART=()

APP_DIR=/opt/motorvarmare
APP_SERVICES=(core web myweblog)
APP_PROXY=http://127.0.0.1:8080
CONFIG_DIR=/etc/motorvarmare
CREDSTORE_DIR=/etc/credstore.encrypted
TAILSCALE_PY="$REPO_DIR/provision/lib/tailscale.py"
PROVISION_ENV_KEYS=(MQTT_SHELLY_PASSWORD MQTT_CORE_PASSWORD MQTT_WEB_PASSWORD
  WIDGET_PASSWORD_HASH ADMIN_PASSWORD_HASH WEB_SESSION_SECRET
  MYWEBLOG_CLIENT_ID MYWEBLOG_API_KEY MQTT_MYWEBLOG_PASSWORD)

# install_logged SRC DEST MODE OWNER:GROUP: like install_if_changed, but logs when the file was written.
install_logged() {
  local rc=0
  install_if_changed "$@" || rc=$?
  if ((rc == 0)); then
    log_info "Installed $2"
  fi
  return "$rc"
}

# load_provision_env FILE: reads provision.env. An empty value (or a missing key) means "keep what is
# already provisioned"; require_provisioned checks that there is something to keep.
load_provision_env() {
  local key known=" ${PROVISION_ENV_KEYS[*]} "
  local -a env_keys unknown=()
  load_env "$1"
  mapfile -t env_keys < <(printf '%s\n' "${!ENV[@]}" | sort)
  for key in "${env_keys[@]}"; do
    if [[ -n $key && $known != *" $key "* ]]; then
      unknown+=("$key")
    fi
  done
  if ((${#unknown[@]} > 0)); then
    log_warn "provision.env has keys the script does not use, so they are ignored: ${unknown[*]}." \
      "Check the spelling; a misspelled key leaves the real one empty and keeps the old value."
  fi
  for key in "${PROVISION_ENV_KEYS[@]}"; do
    ENV[$key]=${ENV[$key]:-}
  done
}

# existing_client_id: the MYWEBLOG_CLIENT_ID in the service's env file, empty when there is none.
existing_client_id() {
  local file="$CONFIG_DIR/myweblog.env"
  [[ -f $file ]] || return 0
  sed -n 's/^MYWEBLOG_CLIENT_ID=//p' "$file"
}

# key_provisioned KEY: 0 if everything that is provisioned from KEY already exists on the Pi.
key_provisioned() {
  local key=$1 entry service name k found=0
  for entry in "${MQTT_ACCOUNTS[@]}"; do
    [[ ${entry#*:} == "$key" ]] || continue
    found=1
    grep -q "^${entry%%:*}:" "$MQTT_PASSWD" 2> /dev/null || return 1
  done
  for entry in "${APP_CREDENTIALS[@]}"; do
    IFS=: read -r service name k <<< "$entry"
    [[ $k == "$key" ]] || continue
    found=1
    [[ -f $CREDSTORE_DIR/motorvarmare-$service.$name ]] || return 1
  done
  if [[ $key == MYWEBLOG_CLIENT_ID ]]; then
    found=1
    [[ -n $(existing_client_id) ]] || return 1
  fi
  ((found))
}

# require_provisioned: aborts, listing every key that is empty although nothing is provisioned from it yet.
# An empty MYWEBLOG_CLIENT_ID is filled in from the existing env file.
require_provisioned() {
  local key
  local -a missing=()
  for key in "${PROVISION_ENV_KEYS[@]}"; do
    [[ -z ${ENV[$key]:-} ]] || continue
    key_provisioned "$key" || missing+=("$key")
  done
  ((${#missing[@]} == 0)) \
    || die "provision.env has no value for ${missing[*]}, and nothing is provisioned from it yet"
  [[ -n ${ENV[MYWEBLOG_CLIENT_ID]} ]] || ENV[MYWEBLOG_CLIENT_ID]=$(existing_client_id)
}

# warn_values_left: reminds to blank the secrets in provision.env once they are provisioned.
# MYWEBLOG_CLIENT_ID is not a secret (it is written to myweblog.env), so it is left out.
warn_values_left() {
  local key
  local -a left=()
  for key in "${PROVISION_ENV_KEYS[@]}"; do
    [[ $key != MYWEBLOG_CLIENT_ID && -n ${ENV[$key]:-} ]] && left+=("$key")
  done
  if ((${#left[@]} > 0)); then
    log_warn "provision.env still holds values for: ${left[*]}. They are provisioned now;" \
      "blank them (KEY=) so no secret stays in plain text. An empty value keeps what is provisioned."
  fi
  return 0
}

# Step 1: precheck.
step_precheck() {
  [[ $EUID -eq 0 ]] || die "The script must be run as root (sudo)."
  # The units hard-code PYTHONPATH=/opt/motorvarmare/src.
  [[ $REPO_DIR == "$APP_DIR" ]] || die "Run the script from the clone in $APP_DIR, not from $REPO_DIR."
  load_provision_env "$REPO_DIR/provision/provision.env"
  require_provisioned
}

# app_packages: the app's runtime dependencies from deploy/apt-packages.txt, one per line.
app_packages() {
  grep -Ev '^[[:space:]]*(#|$)' "$REPO_DIR/deploy/apt-packages.txt"
}

# Step 2: packages. No full upgrade, so a rerun never pulls in a new kernel.
step_packages() {
  local list
  local -a pkgs
  list=$(app_packages)
  mapfile -t pkgs <<< "$list"
  log_info "Installing packages"
  export DEBIAN_FRONTEND=noninteractive
  dpkg --configure -a
  apt-get update
  apt-get install -y mosquitto mosquitto-clients unattended-upgrades log2ram rsync
  apt-get install -y --no-install-recommends "${pkgs[@]}"
}

# Step 3: timezone and clock.
step_time() {
  if [[ $(timedatectl show -p Timezone --value) != "Europe/Stockholm" ]]; then
    log_info "Setting timezone Europe/Stockholm"
    timedatectl set-timezone Europe/Stockholm
  fi
  systemctl enable systemd-time-wait-sync.service
}

# Step 4: SD card wear protection (journald; log2ram is activated on reboot).
step_logging() {
  install -d -m 755 /etc/systemd/journald.conf.d
  if install_if_changed "$FILES_DIR/journald/90-motorvarmare.conf" \
    /etc/systemd/journald.conf.d/90-motorvarmare.conf 644 root:root; then
    log_info "Installed journald config; restarting systemd-journald"
    systemctl restart systemd-journald
  fi

  if [[ $(findmnt -n -o SOURCE /var/log || true) != "log2ram" ]]; then
    local used_mb
    used_mb=$(du -sm /var/log | cut -f1)
    if ((used_mb >= 100)); then
      log_info "/var/log is ${used_mb} MB (the RAM disk is 128 MB); vacuuming the journal to 40M"
      journalctl --vacuum-size=40M
    fi
    log_warn "log2ram is not active yet; reboot required"
    NEEDS_REBOOT=1
  fi
}

MQTT_STATE_DIR=/var/lib/motorvarmare-provision
MQTT_PASSWD=/etc/mosquitto/passwd

# Mosquitto accounts and the key in provision.env that holds the account's password. Both the fingerprint
# and the password file are built from the list, so a new account always triggers a rebuild.
MQTT_ACCOUNTS=(shelly:MQTT_SHELLY_PASSWORD core:MQTT_CORE_PASSWORD web:MQTT_WEB_PASSWORD
  myweblog:MQTT_MYWEBLOG_PASSWORD)

# mqtt_passwd_content: the plain-text lines (account:password) of the accounts that have a value in
# provision.env. The others keep the hash that is already in the password file.
mqtt_passwd_content() {
  local account key
  for account in "${MQTT_ACCOUNTS[@]}"; do
    key=${account#*:}
    [[ -z ${ENV[$key]:-} ]] || printf '%s:%s\n' "${account%%:*}" "${ENV[$key]}"
  done
}

# _mqtt_account_stale ACCOUNT LINE: 0 if the account's hash must be written (not in the password file,
# or its password has changed since the fingerprint was saved).
_mqtt_account_stale() {
  local account=$1 fp_file="$MQTT_STATE_DIR/mqtt-passwd-$1.sha256" fp
  fp=$(printf '%s\n' "$2" | sha256sum | cut -d' ' -f1)
  grep -q "^$account:" "$MQTT_PASSWD" 2> /dev/null || return 0
  [[ -f $fp_file && $(< "$fp_file") == "$fp" ]] || return 0
  return 1
}

# _mqtt_passwd_update LINE...: hashes the plain-text lines (account:password) and replaces those accounts
# in the password file; the other configured accounts keep their lines and accounts that are no longer in
# MQTT_ACCOUNTS are dropped. Built atomically; passwords never reach an argument list.
_mqtt_passwd_update() {
  local dir tmp new line account accounts dropped
  dir=$(dirname "$MQTT_PASSWD")
  tmp=$(umask 077 && mktemp "$dir/.passwd.XXXXXX")
  new=$(umask 077 && mktemp "$dir/.passwd.XXXXXX")
  printf '%s\n' "$@" > "$new"
  mosquitto_passwd -U "$new"
  if [[ -f $MQTT_PASSWD ]]; then
    accounts=$(printf '%s\n' "${MQTT_ACCOUNTS[@]%%:*}")
    awk -F: -v known=" ${accounts//$'\n'/ } " \
      'NR == FNR { skip[$1] = 1; next } !($1 in skip) && index(known, " " $1 " ")' \
      "$new" "$MQTT_PASSWD" > "$tmp"
    dropped=$(cut -d: -f1 "$MQTT_PASSWD" | grep -vxF "$accounts" || true)
    if [[ -n $dropped ]]; then
      log_info "Removing accounts that are no longer configured: ${dropped//$'\n'/ }"
    fi
  fi
  cat "$new" >> "$tmp"
  rm -f "$new"
  chown mosquitto:mosquitto "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$MQTT_PASSWD"
  for line in "$@"; do
    account=${line%%:*}
    (umask 077 && printf '%s\n' "$line" | sha256sum | cut -d' ' -f1 > "$MQTT_STATE_DIR/mqtt-passwd-$account.sha256")
  done
}

# Step 5: Mosquitto. The password file and the ACL are installed first: the config points to them, and a
# restart without them fails. Mosquitto reads both after dropping its privileges.
step_mosquitto() {
  local account line reload=0
  local -a stale=()
  install -d -m 700 "$MQTT_STATE_DIR"
  rm -f "$MQTT_STATE_DIR/mqtt-passwd.sha256"

  while IFS= read -r line; do
    account=${line%%:*}
    if _mqtt_account_stale "$account" "$line"; then
      stale+=("$line")
    fi
  done < <(mqtt_passwd_content)
  if ((${#stale[@]} > 0)); then
    log_info "Updating the Mosquitto password file ($(printf '%s ' "${stale[@]%%:*}"))"
    _mqtt_passwd_update "${stale[@]}"
    reload=1
  fi
  if [[ -f $MQTT_PASSWD && $(stat -c '%U:%G %a' "$MQTT_PASSWD") != "mosquitto:mosquitto 600" ]]; then
    chown mosquitto:mosquitto "$MQTT_PASSWD"
    chmod 600 "$MQTT_PASSWD"
    reload=1
  fi
  if install_logged "$FILES_DIR/mosquitto/acl" /etc/mosquitto/acl 600 mosquitto:mosquitto; then
    reload=1
  fi

  if install_logged "$FILES_DIR/mosquitto/motorvarmare.conf" \
    /etc/mosquitto/conf.d/motorvarmare.conf 644 root:root; then
    systemctl restart mosquitto
    rm -f /var/log/mosquitto/mosquitto.log*
  elif ((reload)); then
    systemctl reload mosquitto
  fi
}

# Step 6: Tailscale.
step_tailscale() {
  if ! command -v tailscale > /dev/null; then
    local codename base=https://pkgs.tailscale.com/stable/debian tmp
    # shellcheck disable=SC1091
    codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
    log_info "Installing Tailscale ($codename)"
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
    log_info "Tailscale is not logged in; running tailscale up (open the printed link)"
    tailscale up
  fi
  tailscale set --auto-update
}

# tailscale_py SUBCOMMAND [ARG]: provision/lib/tailscale.py with Tailscale JSON on stdin.
tailscale_py() { python3 "$TAILSCALE_PY" "$@"; }

# public_host: the node's public hostname (Self.DNSName without the trailing dot).
public_host() {
  local status
  status=$(tailscale status --json) || return 1
  tailscale_py dns-name <<< "$status"
}

# core_env, web_env URL, myweblog_env: the contents of the services' env files. No secrets; those are credentials.
core_env() { printf 'MQTT_HOST=127.0.0.1\nMQTT_USER=core\n'; }
myweblog_env() { printf 'MQTT_HOST=127.0.0.1\nMQTT_USER=myweblog\nMYWEBLOG_CLIENT_ID=%s\n' "${ENV[MYWEBLOG_CLIENT_ID]}"; }
web_env() { printf 'MQTT_HOST=127.0.0.1\nMQTT_USER=web\nWEB_PUBLIC_URL=%s\n' "$1"; }

# write_app_env SERVICE: writes $CONFIG_DIR/SERVICE.env from stdin; a change triggers a restart.
write_app_env() {
  if write_if_changed "$CONFIG_DIR/$1.env" 644 root:root; then
    log_info "Wrote $CONFIG_DIR/$1.env"
    RESTART[$1]=1
  fi
}

# install_credential SERVICE NAME VALUE: encrypts VALUE to $CREDSTORE_DIR/motorvarmare-SERVICE.NAME.
# The encrypted file differs on every run, so a change is detected with a sha256 of the value.
# The value goes via stdin and never reaches an argument list.
# Returns 0 when it encrypted, 1 when nothing changed and 2 on error.
install_credential() {
  local service=$1 name=$2 value=$3 sum
  local file="$CREDSTORE_DIR/motorvarmare-$service.$name"
  local sum_file="$MQTT_STATE_DIR/cred-$service.$name.sha256"
  sum=$(printf '%s' "$value" | sha256sum | cut -d' ' -f1)
  if [[ -f $file && -f $sum_file && $(< "$sum_file") == "$sum" ]]; then
    return 1
  fi
  if ! printf '%s' "$value" | systemd-creds encrypt --name="$name" - "$file"; then
    log_warn "systemd-creds could not encrypt $file"
    return 2
  fi
  chmod 600 "$file" || return 2
  (umask 077 && printf '%s\n' "$sum" > "$sum_file") || return 2
  return 0
}

# Credentials per service: SERVICE:NAME:KEY in provision.env.
APP_CREDENTIALS=(
  core:mqtt-password:MQTT_CORE_PASSWORD
  web:mqtt-password:MQTT_WEB_PASSWORD
  web:widget-password-hash:WIDGET_PASSWORD_HASH
  web:admin-password-hash:ADMIN_PASSWORD_HASH
  web:session-secret:WEB_SESSION_SECRET
  myweblog:mqtt-password:MQTT_MYWEBLOG_PASSWORD
  myweblog:api-key:MYWEBLOG_API_KEY
)

# app_credentials: encrypts the credentials that have a value in provision.env; a changed credential triggers a restart of the service.
app_credentials() {
  local entry service name key rc
  for entry in "${APP_CREDENTIALS[@]}"; do
    IFS=: read -r service name key <<< "$entry"
    [[ -n ${ENV[$key]:-} ]] || continue
    rc=0
    install_credential "$service" "$name" "${ENV[$key]}" || rc=$?
    case $rc in
      0)
        log_info "Encrypted credential $name for $service"
        RESTART[$service]=1
        ;;
      1) ;;
      *) die "Could not install credential $name for $service" ;;
    esac
  done
}

# Step 7: app foundation (users, env files, credentials).
step_app_base() {
  local svc host
  for svc in "${APP_SERVICES[@]}"; do
    id "motorvarmare-$svc" > /dev/null 2>&1 \
      || useradd --system --no-create-home --shell /usr/sbin/nologin "motorvarmare-$svc"
  done

  host=$(public_host) || die "Could not read the node's DNS name from tailscale status --json"
  install -d -m 755 "$CONFIG_DIR"
  write_app_env core < <(core_env)
  write_app_env web < <(web_env "https://$host")
  write_app_env myweblog < <(myweblog_env)

  install -d -m 700 -o root -g root "$CREDSTORE_DIR"
  if [[ ! -f /var/lib/systemd/credential.secret ]]; then
    log_info "Creating the host key for systemd-creds"
    systemd-creds setup
  fi
  app_credentials

  if id motorvarmare > /dev/null 2>&1; then
    log_info "Removing the old user motorvarmare"
    userdel motorvarmare
  fi
  rm -f "$CONFIG_DIR/motorvarmare.env"
}

# Step 8: the services. Restart when unit file, env file, credential or code has changed.
# A service that was not running is started by enable --now and needs no restart.
step_services() {
  local svc rev rev_file="$MQTT_STATE_DIR/app.rev" reload=0
  local -a units=()
  local -A was_active=()

  for svc in "${APP_SERVICES[@]}"; do
    units+=("motorvarmare-$svc.service")
    if install_logged "$REPO_DIR/deploy/systemd/motorvarmare-$svc.service" \
      "/etc/systemd/system/motorvarmare-$svc.service" 644 root:root; then
      reload=1
      RESTART[$svc]=1
    fi
  done
  if ((reload)); then
    systemctl daemon-reload
  fi

  # The script's only git call, read-only. The repo is owned by mv and the script runs as root.
  rev=$(git -c safe.directory="$APP_DIR" -C "$REPO_DIR" rev-parse HEAD)
  if [[ ! -f $rev_file || $(< "$rev_file") != "$rev" ]]; then
    log_info "The code has changed (${rev:0:12})"
    for svc in "${APP_SERVICES[@]}"; do
      RESTART[$svc]=1
    done
  fi

  for svc in "${APP_SERVICES[@]}"; do
    was_active[$svc]=0
    if systemctl is-active --quiet "motorvarmare-$svc.service"; then
      was_active[$svc]=1
    fi
  done
  systemctl enable --now "${units[@]}"
  for svc in "${APP_SERVICES[@]}"; do
    if ((${RESTART[$svc]:-0} && was_active[$svc])); then
      log_info "Restarting motorvarmare-$svc"
      systemctl restart "motorvarmare-$svc.service"
    fi
  done
  (umask 077 && printf '%s\n' "$rev" > "$rev_file")
}

# funnel_active HOST: 0 if Funnel publishes the app on HOST:443.
funnel_active() {
  local serve
  serve=$(tailscale funnel status --json) || return 1
  tailscale_py funnel-active "$1" <<< "$serve"
}

# Step 9: Funnel. Without the capabilities, tailscale funnel may wait indefinitely for interactive
# activation, so no command is run then; the summary shows FAIL.
step_funnel() {
  local status host
  if ! status=$(tailscale status --json); then
    log_warn "Could not read tailscale status; skipping Funnel"
    return 0
  fi
  if ! tailscale_py caps-ok <<< "$status"; then
    log_warn "The node lacks the Funnel capabilities (https, funnel and port 443). Enable" \
      "HTTPS certificates, MagicDNS and the funnel node attribute in the tailnet admin and run the script again."
    return 0
  fi
  if ! host=$(tailscale_py dns-name <<< "$status"); then
    log_warn "The node has no DNS name; skipping Funnel"
    return 0
  fi
  if funnel_active "$host"; then
    return 0
  fi
  log_info "Enabling Funnel: https://$host -> $APP_PROXY"
  timeout 30 tailscale funnel --bg "$APP_PROXY" \
    || log_warn "tailscale funnel failed or took more than 30 s"
}

# Step 10: automatic updates.
step_upgrades() {
  install_logged "$FILES_DIR/apt/52motorvarmare-upgrades"     /etc/apt/apt.conf.d/52motorvarmare-upgrades 644 root:root || true
}

# Step 11: SSH hardening. The conditions only govern the first installation; an existing file is always kept.
step_ssh() {
  local dest=/etc/ssh/sshd_config.d/00-motorvarmare.conf
  local keys=/home/mv/.ssh/authorized_keys
  local -a missing=()
  local accepted

  if [[ -f $dest ]]; then
    log_info "SSH hardening already exists; keeping $dest"
    return 0
  fi

  authorized_keys_valid "$keys" || missing+=("a valid $keys (every line must be a real key)")
  accepted=$(journalctl -u ssh.service --grep 'Accepted publickey for mv ' -o cat -n 1 2> /dev/null || true)
  [[ -n $accepted ]] || missing+=("a login as mv with a key (no match in the journal)")

  if ((${#missing[@]} > 0)); then
    log_warn "Leaving password login on; missing: $(IFS=';'; echo "${missing[*]}")"
    return 0
  fi

  install_logged "$FILES_DIR/ssh/00-motorvarmare.conf" "$dest" 644 root:root || true
  if sshd -t; then
    systemctl reload ssh
  else
    rm -f "$dest"
    die "sshd -t rejected the configuration; the hardening was reverted"
  fi
}

# mqtt_client_env USER PASS: creates a private directory with client config so that the password
# does not show in the process list. The clients read it via XDG_CONFIG_HOME=<directory>.
# Writes the directory path to stdout.
mqtt_client_env() {
  local user=$1 pass=$2 dir client
  dir=$(umask 077 && mktemp -d)
  chmod 700 "$dir"
  for client in mosquitto_pub mosquitto_sub; do
    (umask 077 && printf -- '-u %s
-P %s
' "$user" "$pass" > "$dir/$client")
  done
  echo "$dir"
}

# --- Checks for the summary (step 12) ---

_mosquitto_listens() {
  local sockets
  systemctl is-active --quiet mosquitto || return 1
  sockets=$(ss -ltn)
  [[ $sockets == *"0.0.0.0:1883"* ]]
}

# _mqtt_pubsub_works CFGDIR: publishes and subscribes with the account in CFGDIR (core).
_mqtt_pubsub_works() {
  local cfg=$1 out pid got
  out=$(mktemp)
  XDG_CONFIG_HOME=$cfg mosquitto_sub -t motorvarmare/provision-test -C 1 -W 5 > "$out" &
  pid=$!
  sleep 1
  XDG_CONFIG_HOME=$cfg mosquitto_pub -t motorvarmare/provision-test -m ok || true
  wait "$pid" || true
  got=$(< "$out")
  rm -f "$out"
  [[ $got == ok ]]
}

_mqtt_anonymous_denied() {
  ! XDG_CONFIG_HOME=/nonexistent mosquitto_pub -t motorvarmare/provision-test -m anon
}

_mosquitto_no_open_log() {
  local pid fds
  pid=$(pidof -s mosquitto) || return 1
  fds=$(ls -l "/proc/$pid/fd")
  [[ $fds != *"/var/log/mosquitto"* ]]
}

_tailscale_auto_update() {
  local prefs
  prefs=$(tailscale debug prefs | tr -d ' 
')
  [[ $prefs == *'"Apply":true'* ]]
}

_log2ram_mounted() { [[ $(findmnt -n -o SOURCE /var/log) == log2ram ]]; }
# log2ram_size_ok VALUE: findmnt pads SIZE with spaces (" 128M"); compare without them.
log2ram_size_ok() {
  local size=${1//[[:space:]]/}
  [[ $size == 128M ]]
}
_log2ram_size() { log2ram_size_ok "$(findmnt -n -o SIZE /var/log)"; }

_journald_ok() {
  local cfg
  [[ -d /var/log/journal ]] || return 1
  cfg=$(systemd-analyze cat-config systemd/journald.conf)
  [[ $(grep -E '^Storage=' <<< "$cfg" | tail -n 1) == "Storage=persistent" ]]     && [[ $(grep -E '^SystemMaxUse=' <<< "$cfg" | tail -n 1) == "SystemMaxUse=50M" ]]
}

_tmp_is_tmpfs() { [[ $(findmnt -n -o FSTYPE /tmp) == tmpfs ]]; }
_clock_synced() { [[ $(timedatectl show -p NTPSynchronized --value) == yes ]]; }

_apt_periodic_ok() {
  local cfg
  cfg=$(apt-config dump)
  [[ $cfg == *'APT::Periodic::Unattended-Upgrade "1"'* ]]     && [[ $cfg == *'Raspberry Pi Foundation'* ]]     && [[ $cfg == *'Automatic-Reboot-Time "22:00"'* ]]
}

_app_services_active() {
  local svc
  for svc in "${APP_SERVICES[@]}"; do
    systemctl is-active --quiet "motorvarmare-$svc.service" || return 1
  done
}

# _core_online CFGDIR: the retained value of motorvarmare/core/online is true.
_core_online() {
  local got
  got=$(XDG_CONFIG_HOME=$1 mosquitto_sub -t motorvarmare/core/online -C 1 -W 5) || return 1
  [[ $got == true ]]
}

# _web_publish_denied CORE_CFG WEB_CFG: core subscribes to test/rpc, then web and then core
# publish. The first message should be core's, meaning web's publish reached no one.
_web_publish_denied() {
  local core=$1 web=$2 out pid got
  out=$(mktemp)
  XDG_CONFIG_HOME=$core mosquitto_sub -t test/rpc -C 1 -W 5 > "$out" &
  pid=$!
  sleep 1
  XDG_CONFIG_HOME=$web mosquitto_pub -t test/rpc -m web || true
  XDG_CONFIG_HOME=$core mosquitto_pub -t test/rpc -m core || true
  wait "$pid" || true
  got=$(< "$out")
  rm -f "$out"
  [[ $got == core ]]
}

# _funnel_on HOST: Funnel active for HOST (empty HOST = unknown address = FAIL).
_funnel_on() { [[ -n $1 ]] && funnel_active "$1"; }

# env_has_no_secrets FILE...: 1 if any file mentions PASSWORD, HASH or SECRET; 2 if a file is missing.
# Handles /proc/<pid>/environ, where entries are separated by NUL.
env_has_no_secrets() {
  local f
  for f in "$@"; do
    [[ -r $f ]] || return 2
    if grep -aqE 'PASSWORD|HASH|SECRET' "$f"; then
      return 1
    fi
  done
}

# _no_secrets_in_env: neither the env files nor the services' process environment contain secrets.
_no_secrets_in_env() {
  local svc pid
  local -a files=("$CONFIG_DIR"/*.env)
  for svc in "${APP_SERVICES[@]}"; do
    pid=$(systemctl show -p MainPID --value "motorvarmare-$svc.service")
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    files+=("/proc/$pid/environ")
  done
  env_has_no_secrets "${files[@]}"
}

# mqtt_password SERVICE KEY: the service's MQTT password for the checks; from provision.env, or else
# decrypted from its credential.
mqtt_password() {
  local service=$1 key=$2
  if [[ -n ${ENV[$key]:-} ]]; then
    printf '%s' "${ENV[$key]}"
  else
    systemd-creds decrypt --name=mqtt-password "$CREDSTORE_DIR/motorvarmare-$service.mqtt-password" -
  fi
}

# Step 12: summary. Each check gives OK/FAIL; FAIL gives a non-zero exit code at the end.
step_summary() {
  local cfg web_cfg host core_pw web_pw unreadable=""
  CHECK_FAILURES=0
  # A password that cannot be decrypted is a failure of its own: with an empty password the web account's
  # publish is also refused, so the ACL check would pass for the wrong reason.
  core_pw=$(mqtt_password core MQTT_CORE_PASSWORD) || { core_pw=""; unreadable+=" core"; }
  web_pw=$(mqtt_password web MQTT_WEB_PASSWORD) || { web_pw=""; unreadable+=" web"; }
  cfg=$(mqtt_client_env core "$core_pw")
  web_cfg=$(mqtt_client_env web "$web_pw")
  host=$(public_host 2> /dev/null) || host=""

  echo
  echo "== Summary =="
  check "The MQTT credentials for the checks can be decrypted" \
    "systemd-creds could not decrypt the credential for:$unreadable; check /etc/credstore.encrypted and the host key, or set the password in provision.env and run the script again" \
    -- test -z "$unreadable"
  check "Mosquitto active and listening on 0.0.0.0:1883"    "sudo systemctl status mosquitto; journalctl -u mosquitto -n 30" -- _mosquitto_listens
  check "Publish/subscribe with the core account" \
    "check the core credential in /etc/credstore.encrypted against /etc/mosquitto/passwd; set a new MQTT_CORE_PASSWORD in provision.env and run the script again to replace both" -- _mqtt_pubsub_works "$cfg"
  check "The web account cannot publish to test/rpc" \
    "check /etc/mosquitto/acl and sudo systemctl reload mosquitto" -- _web_publish_denied "$cfg" "$web_cfg"
  check "Anonymous connection denied"     "check allow_anonymous false in /etc/mosquitto/conf.d/motorvarmare.conf" -- _mqtt_anonymous_denied
  check "Mosquitto has no open log file"     "sudo systemctl restart mosquitto && sudo rm -f /var/log/mosquitto/mosquitto.log*" -- _mosquitto_no_open_log
  check "Tailscale logged in (has an IPv4 address)"     "sudo tailscale up" -- tailscale ip -4
  check "Tailscale auto-update on"     "sudo tailscale set --auto-update" -- _tailscale_auto_update
  check "log2ram mounted on /var/log"     "reboot (sudo reboot) and run the script again" -- _log2ram_mounted
  check "log2ram size 128M"     "reboot (sudo reboot) and run the script again" -- _log2ram_size
  check "journald: persistent storage, cap 50M"     "check /etc/systemd/journald.conf.d/90-motorvarmare.conf and restart systemd-journald" -- _journald_ok
  check "/tmp is tmpfs"     "sudo systemctl enable --now tmp.mount" -- _tmp_is_tmpfs
  check "Clock synchronised"     "check the network and systemd-timesyncd (timedatectl status)" -- _clock_synced
  check "systemd-time-wait-sync enabled"     "sudo systemctl enable systemd-time-wait-sync.service" -- systemctl is-enabled systemd-time-wait-sync
  check "Automatic updates configured"     "check /etc/apt/apt.conf.d/52motorvarmare-upgrades" -- _apt_periodic_ok
  check "apt timers active"     "sudo systemctl enable --now apt-daily.timer apt-daily-upgrade.timer" -- systemctl is-active apt-daily.timer apt-daily-upgrade.timer
  check "Services motorvarmare-core, -web and -myweblog active" \
    "journalctl -u motorvarmare-core -u motorvarmare-web -u motorvarmare-myweblog -n 50" -- _app_services_active
  check "web responds on /healthz" \
    "journalctl -u motorvarmare-web -n 50" -- curl -fsS "$APP_PROXY/healthz"
  check "motorvarmare/core/online is true" \
    "journalctl -u motorvarmare-core -n 50" -- _core_online "$cfg"
  check "Funnel active: https://${host:-unknown address}" \
    "enable HTTPS certificates, MagicDNS and funnel in the tailnet admin and run the script again" -- _funnel_on "$host"
  check "No secrets in the env files or the services' environment" \
    "remove PASSWORD/HASH/SECRET from $CONFIG_DIR/*.env and the services' Environment=" -- _no_secrets_in_env

  echo
  echo "SSH: $(sshd -T 2> /dev/null | grep -i '^passwordauthentication' || echo 'unknown')"
  echo "Tailscale address: $(tailscale ip -4 2> /dev/null | head -n 1 || true)"
  echo "Public address (Funnel): ${host:+https://$host}"
  echo "LAN (use as MQTT server in the plugs): $(ip -4 -o addr show scope global 2> /dev/null | awk '$2 != "tailscale0" {printf "%s=%s ", $2, $4}' || true)"
  if ((NEEDS_REBOOT)); then
    echo "NOTE: the Pi needs a reboot (sudo reboot); then run the script again."
  fi

  warn_values_left

  # Clean up before returning: errexit must not skip removing the client config.
  local rc=0
  checks_result || rc=$?
  rm -rf "$cfg" "$web_cfg"
  return "$rc"
}

main() {
  step_precheck
  step_packages
  step_time
  step_logging
  step_mosquitto
  step_tailscale
  step_app_base
  step_services
  step_funnel
  step_upgrades
  step_ssh
  step_summary
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
