#!/usr/bin/env bats

PROVISION="$BATS_TEST_DIRNAME/../../provision/provision.sh"

# not_grep ARGS...: succeeds only if grep finds nothing (a bare "!" does not stop a bats test).
not_grep() { ! grep "$@"; }

# Obviously fake test values.
FAKE_ENV='ENV[MQTT_SHELLY_PASSWORD]=fake-shelly; ENV[MQTT_CORE_PASSWORD]=fake-core
  ENV[MQTT_WEB_PASSWORD]=fake-web; ENV[WIDGET_PASSWORD_HASH]=fake-widget-hash
  ENV[ADMIN_PASSWORD_HASH]=fake-admin-hash; ENV[WEB_SESSION_SECRET]=fake-session-key
  ENV[MQTT_MYWEBLOG_PASSWORD]=fake-myweblog; ENV[MYWEBLOG_API_KEY]=fake-api-key; ENV[MYWEBLOG_CLIENT_ID]=1'

# stub_creds: a systemd-creds first in PATH that logs its arguments and writes stdin to the target file.
stub_creds() {
  mkdir -p "$BATS_TEST_TMPDIR/bin"
  cat > "$BATS_TEST_TMPDIR/bin/systemd-creds" << 'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$CREDS_LOG"
[[ ${CREDS_FAIL:-0} == 1 ]] && exit 1
target=${!#}
cat > "$target"
EOF
  chmod +x "$BATS_TEST_TMPDIR/bin/systemd-creds"
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
  export CREDS_LOG="$BATS_TEST_TMPDIR/creds.log"
  export STORE="$BATS_TEST_TMPDIR/credstore" STATE="$BATS_TEST_TMPDIR/state"
  mkdir -p "$STORE" "$STATE"
  : > "$CREDS_LOG"
}

# cred SERVICE NAME VALUE: runs install_credential against the test directories.
cred() {
  bash -c 'source "$1"; CREDSTORE_DIR=$STORE; MQTT_STATE_DIR=$STATE; install_credential "$2" "$3" "$4"' \
    _ "$PROVISION" "$@"
}

@test "sourcing does not run main" {
  run bash -c 'source "$1" && declare -F step_precheck' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "step_precheck" ]
}

@test "step_precheck requires root" {
  [ "$EUID" -ne 0 ] || skip "running as root"
  run bash -c 'source "$1" && step_precheck' _ "$PROVISION"
  [ "$status" -ne 0 ]
  [[ "$output" == *root* ]]
}

# envfile CONTENT: writes a provision.env with mode 600 owned by the test user and loads it.
load_env_file() {
  export ENV_ALLOWED_OWNERS
  ENV_ALLOWED_OWNERS="$(id -un)"
  f="$BATS_TEST_TMPDIR/provision.env"
  printf '%s\n' "$1" > "$f"
  chmod 600 "$f"
}

@test "load_provision_env accepts empty and missing keys and leaves every known key set" {
  load_env_file "MQTT_CORE_PASSWORD=
WEB_SESSION_SECRET=fake-key"
  run bash -c 'source "$1"; load_provision_env "$2"
    for k in "${PROVISION_ENV_KEYS[@]}"; do printf "%s=[%s]\n" "$k" "${ENV[$k]}"; done' _ "$PROVISION" "$f"
  [ "$status" -eq 0 ]
  [[ "$output" == *"MQTT_CORE_PASSWORD=[]"* ]]
  [[ "$output" == *"MQTT_SHELLY_PASSWORD=[]"* ]]
  [[ "$output" == *"WEB_SESSION_SECRET=[fake-key]"* ]]
}

@test "load_provision_env warns about keys it does not use, without printing their values" {
  load_env_file "MQTT_CORE_PASWORD=fake-typo
MQTT_APP_PASSWORD=fake-legacy
MQTT_CORE_PASSWORD=fake-core"
  run bash -c 'source "$1"; load_provision_env "$2"' _ "$PROVISION" "$f"
  [ "$status" -eq 0 ]
  [[ "$output" == *"[warning] provision.env has keys the script does not use, so they are ignored: MQTT_APP_PASSWORD MQTT_CORE_PASWORD."* ]]
  [[ "$output" != *fake* ]]
  load_env_file "MQTT_CORE_PASSWORD=fake-core"
  run bash -c 'source "$1"; load_provision_env "$2"' _ "$PROVISION" "$f"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

# prov KEYS_WITH_VALUES: runs require_provisioned in a sandbox where nothing is provisioned yet; the keys
# given (space separated) have a value, the rest are empty. EXISTING lists what already exists on the Pi.
prov() {
  bash -c 'source "$1"; D=$2; CREDSTORE_DIR=$D/cred; CONFIG_DIR=$D/etc; MQTT_PASSWD=$D/passwd
    mkdir -p "$CREDSTORE_DIR" "$CONFIG_DIR"; : > "$MQTT_PASSWD"
    for k in "${PROVISION_ENV_KEYS[@]}"; do ENV[$k]=; done
    for k in $3; do ENV[$k]=fake; done
    eval "$4"
    require_provisioned; echo "client=${ENV[MYWEBLOG_CLIENT_ID]}"' _ "$PROVISION" "$BATS_TEST_TMPDIR" "$1" "${2:-:}"
}

ALL_KEYS="MQTT_SHELLY_PASSWORD MQTT_CORE_PASSWORD MQTT_WEB_PASSWORD WIDGET_PASSWORD_HASH ADMIN_PASSWORD_HASH WEB_SESSION_SECRET MYWEBLOG_CLIENT_ID MYWEBLOG_API_KEY MQTT_MYWEBLOG_PASSWORD"

# existing_everything: shell code that creates everything the script provisions from provision.env.
existing_everything='
  printf "%s\n" shelly:h core:h web:h myweblog:h > "$MQTT_PASSWD"
  for c in core.mqtt-password web.mqtt-password web.widget-password-hash web.admin-password-hash \
    web.session-secret myweblog.mqtt-password myweblog.api-key; do : > "$CREDSTORE_DIR/motorvarmare-$c"; done
  printf "MQTT_HOST=127.0.0.1\nMYWEBLOG_CLIENT_ID=42\n" > "$CONFIG_DIR/myweblog.env"'

@test "require_provisioned: all values set passes on a fresh Pi" {
  run prov "$ALL_KEYS"
  [ "$status" -eq 0 ]
}

@test "require_provisioned: every key is required while nothing is provisioned, and all are listed" {
  for k in $ALL_KEYS; do
    run prov "${ALL_KEYS/$k/}"
    [ "$status" -ne 0 ]
    [[ "$output" == *"no value for $k,"* ]]
  done
  run prov ""
  [ "$status" -ne 0 ]
  for k in $ALL_KEYS; do [[ "$output" == *"$k"* ]]; done
}

@test "require_provisioned: all values empty passes when everything is provisioned, client id is kept" {
  run prov "" "$existing_everything"
  [ "$status" -eq 0 ]
  [ "$output" = "client=42" ]
}

@test "require_provisioned: a value in the file wins over the existing client id" {
  run prov "MYWEBLOG_CLIENT_ID" "$existing_everything"
  [ "$status" -eq 0 ]
  [ "$output" = "client=fake" ]
}

@test "require_provisioned: an account without a hash or a credential without a file needs a value" {
  run prov "" "$existing_everything; : > \"\$MQTT_PASSWD\""
  [ "$status" -ne 0 ]
  [[ "$output" == *MQTT_SHELLY_PASSWORD* && "$output" == *MQTT_CORE_PASSWORD* ]]
  [[ "$output" != *WEB_SESSION_SECRET* ]]
  run prov "" "$existing_everything; rm \"\$CREDSTORE_DIR/motorvarmare-myweblog.api-key\""
  [ "$status" -ne 0 ]
  [[ "$output" == *MYWEBLOG_API_KEY* && "$output" != *MQTT_MYWEBLOG_PASSWORD* ]]
  run prov "" "$existing_everything; rm \"\$CONFIG_DIR/myweblog.env\""
  [ "$status" -ne 0 ]
  [[ "$output" == *MYWEBLOG_CLIENT_ID* ]]
}

@test "warn_values_left names the keys that still hold a value, not the client id" {
  run bash -c 'source "$1"; for k in "${PROVISION_ENV_KEYS[@]}"; do ENV[$k]=; done
    warn_values_left' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  run bash -c 'source "$1"; for k in "${PROVISION_ENV_KEYS[@]}"; do ENV[$k]=; done
    ENV[MQTT_CORE_PASSWORD]=fake-core; ENV[MYWEBLOG_API_KEY]=fake-api; ENV[MYWEBLOG_CLIENT_ID]=1
    warn_values_left' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [[ "$output" == *"[warning] provision.env still holds values for: MQTT_CORE_PASSWORD MYWEBLOG_API_KEY."* ]]
  [[ "$output" != *MYWEBLOG_CLIENT_ID* && "$output" != *fake* ]]
}

@test "mqtt_passwd_content lists only the accounts that have a value" {
  run bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=s1; ENV[MQTT_CORE_PASSWORD]=c1; ENV[MQTT_WEB_PASSWORD]=w1
    ENV[MQTT_MYWEBLOG_PASSWORD]=m1; mqtt_passwd_content' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf 'shelly:s1\ncore:c1\nweb:w1\nmyweblog:m1')" ]
  run bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=; ENV[MQTT_CORE_PASSWORD]=c1; ENV[MQTT_WEB_PASSWORD]=
    ENV[MQTT_MYWEBLOG_PASSWORD]=m1; mqtt_passwd_content' _ "$PROVISION"
  [ "$output" = "$(printf 'core:c1\nmyweblog:m1')" ]
}

# mosq: runs shell code with the password file and state directory in the test directory and stubs for
# chown and mosquitto_passwd (-U replaces each password with HASH(<password>)).
mosq() {
  bash -c 'source "$1"; MQTT_PASSWD=$2/passwd; MQTT_STATE_DIR=$2/state; mkdir -p "$MQTT_STATE_DIR"
    chown() { :; }
    mosquitto_passwd() { sed -i "s/^\([^:]*\):\(.*\)\$/\1:HASH(\2)/" "$2"; }
    eval "$3"' _ "$PROVISION" "$BATS_TEST_TMPDIR" "$1"
}

@test "_mqtt_account_stale: missing account, changed password and unchanged password" {
  run mosq '_mqtt_account_stale core core:c1'
  [ "$status" -eq 0 ]
  mosq '_mqtt_passwd_update core:c1'
  run mosq '_mqtt_account_stale core core:c1'
  [ "$status" -eq 1 ]
  run mosq '_mqtt_account_stale core core:c2'
  [ "$status" -eq 0 ]
}

@test "_mqtt_passwd_update hashes the given accounts and keeps the others" {
  mosq '_mqtt_passwd_update shelly:s1 core:c1 web:w1'
  [ "$(stat -c %a "$BATS_TEST_TMPDIR/passwd")" = 600 ]
  mosq '_mqtt_passwd_update core:c2'
  run sort "$BATS_TEST_TMPDIR/passwd"
  [ "$output" = "$(printf 'core:HASH(c2)\nshelly:HASH(s1)\nweb:HASH(w1)')" ]
  run bash -c 'compgen -G "$1/.passwd.*"' _ "$BATS_TEST_TMPDIR"
  [ "$status" -ne 0 ]
  grep -q . "$BATS_TEST_TMPDIR/state/mqtt-passwd-core.sha256"
}

@test "_mqtt_passwd_update drops accounts that are no longer configured and says so" {
  printf 'legacy:HASH(x)\ncore:HASH(c1)\n' > "$BATS_TEST_TMPDIR/passwd"
  run mosq '_mqtt_passwd_update web:w1'
  [ "$status" -eq 0 ]
  [[ "$output" == *"Removing accounts that are no longer configured: legacy"* ]]
  run sort "$BATS_TEST_TMPDIR/passwd"
  [ "$output" = "$(printf 'core:HASH(c1)\nweb:HASH(w1)')" ]
}

@test "step_mosquitto updates only the accounts that are stale and leaves the old fingerprint file out" {
  log="$BATS_TEST_TMPDIR/log"
  : > "$log"
  run bash -c 'source "$1"; MQTT_STATE_DIR=$2/state; LOG=$3
    ENV[MQTT_SHELLY_PASSWORD]=; ENV[MQTT_CORE_PASSWORD]=c1; ENV[MQTT_WEB_PASSWORD]=w1; ENV[MQTT_MYWEBLOG_PASSWORD]=
    mkdir -p "$MQTT_STATE_DIR"; : > "$MQTT_STATE_DIR/mqtt-passwd.sha256"
    _mqtt_account_stale() { [[ $1 == core ]]; }
    _mqtt_passwd_update() { echo "update $*" >> "$LOG"; }
    install_logged() { return 1; }
    systemctl() { echo "systemctl $*" >> "$LOG"; }
    step_mosquitto 2> /dev/null; [[ ! -e $MQTT_STATE_DIR/mqtt-passwd.sha256 ]]' _ "$PROVISION" "$BATS_TEST_TMPDIR" "$log"
  [ "$status" -eq 0 ]
  grep -qx "update core:c1" "$log"
  grep -qx "systemctl reload mosquitto" "$log"
}

@test "step_mosquitto installs the ACL with 600 mosquitto:mosquitto and reloads" {
  log="$BATS_TEST_TMPDIR/log"
  run bash -c 'source "$1"; MQTT_STATE_DIR=$2/state; MQTT_PASSWD=$2/none; LOG=$3; '"$FAKE_ENV"'
    _mqtt_account_stale() { return 1; }
    install_logged() { echo "install $*" >> "$LOG"; [[ $2 == /etc/mosquitto/acl ]]; }
    systemctl() { echo "systemctl $*" >> "$LOG"; }
    step_mosquitto' _ "$PROVISION" "$BATS_TEST_TMPDIR" "$log"
  [ "$status" -eq 0 ]
  grep -qx "install .*/provision/files/mosquitto/acl /etc/mosquitto/acl 600 mosquitto:mosquitto" "$log"
  grep -qx "systemctl reload mosquitto" "$log"
  not_grep -q "systemctl restart" "$log"
}

@test "app_packages reads deploy/apt-packages.txt and step_packages installs without recommends" {
  run bash -c 'source "$1"; app_packages' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [[ "$output" == *python3-starlette* ]]
  [[ "$output" == *python3-python-multipart* ]]
  log="$BATS_TEST_TMPDIR/log"
  run bash -c 'source "$1"; LOG=$2
    dpkg() { :; }
    apt-get() { echo "apt-get $*" >> "$LOG"; }
    step_packages' _ "$PROVISION" "$log"
  [ "$status" -eq 0 ]
  grep -q '^apt-get install -y --no-install-recommends .*python3-starlette.*python3-python-multipart' "$log"
}

@test "install_credential encrypts the first time, not on an unchanged value, and again on change" {
  stub_creds
  run cred core mqtt-password fake-v1
  [ "$status" -eq 0 ]
  f="$STORE/motorvarmare-core.mqtt-password"
  [ "$(cat "$f")" = "fake-v1" ]
  [ "$(stat -c %a "$f")" = 600 ]
  [ "$(stat -c %a "$STATE/cred-core.mqtt-password.sha256")" = 600 ]
  grep -qx -- "encrypt --name=mqtt-password - $f" "$CREDS_LOG"
  [ "$(wc -l < "$CREDS_LOG")" -eq 1 ]

  run cred core mqtt-password fake-v1
  [ "$status" -eq 1 ]
  [ "$(wc -l < "$CREDS_LOG")" -eq 1 ]

  run cred core mqtt-password fake-v2
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$CREDS_LOG")" -eq 2 ]
  [ "$(cat "$f")" = "fake-v2" ]
}

@test "install_credential re-encrypts when the encrypted file is missing" {
  stub_creds
  run cred web session-secret fake-key
  [ "$status" -eq 0 ]
  rm "$STORE/motorvarmare-web.session-secret"
  run cred web session-secret fake-key
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$CREDS_LOG")" -eq 2 ]
}

@test "install_credential never puts the value among the arguments" {
  stub_creds
  run cred web admin-password-hash 'fake$argon2id$hush'
  [ "$status" -eq 0 ]
  not_grep -q 'hush' "$CREDS_LOG"
}

@test "install_credential aborts and saves no hash when the encryption fails" {
  stub_creds
  export CREDS_FAIL=1
  run cred core mqtt-password fake-v1
  [ "$status" -ne 0 ]
  [ "$status" -ne 1 ]
  [ ! -f "$STATE/cred-core.mqtt-password.sha256" ]
}

@test "app_credentials encrypts the seven credentials and marks the services for restart" {
  log="$BATS_TEST_TMPDIR/log"
  run bash -c 'source "$1"; LOG=$2; '"$FAKE_ENV"'
    install_credential() { echo "$1 $2 $3" >> "$LOG"; return 0; }
    app_credentials 2> /dev/null; echo "core=${RESTART[core]:-0} web=${RESTART[web]:-0} myweblog=${RESTART[myweblog]:-0}"' _ "$PROVISION" "$log"
  [ "$status" -eq 0 ]
  [ "$output" = "core=1 web=1 myweblog=1" ]
  [ "$(cat "$log")" = "$(printf '%s\n' 'core mqtt-password fake-core' 'web mqtt-password fake-web' \
    'web widget-password-hash fake-widget-hash' 'web admin-password-hash fake-admin-hash' \
    'web session-secret fake-session-key' 'myweblog mqtt-password fake-myweblog'     'myweblog api-key fake-api-key')" ]
  run bash -c 'source "$1"; '"$FAKE_ENV"'
    install_credential() { return 1; }
    app_credentials 2> /dev/null; echo "core=${RESTART[core]:-0} web=${RESTART[web]:-0} myweblog=${RESTART[myweblog]:-0}"' _ "$PROVISION"
  [ "$output" = "core=0 web=0 myweblog=0" ]
}

@test "app_credentials skips the keys that are empty in provision.env" {
  log="$BATS_TEST_TMPDIR/log"
  run bash -c 'source "$1"; LOG=$2; '"$FAKE_ENV"'; ENV[WEB_SESSION_SECRET]=; ENV[MQTT_CORE_PASSWORD]=
    install_credential() { echo "$1 $2" >> "$LOG"; return 0; }
    app_credentials 2> /dev/null' _ "$PROVISION" "$log"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$log")" -eq 5 ]
  not_grep -q "session-secret" "$log"
  not_grep -q "^core " "$log"
}

@test "mqtt_password prefers provision.env and decrypts the credential when the value is empty" {
  run bash -c 'source "$1"; ENV[MQTT_CORE_PASSWORD]=fake-core
    systemd-creds() { echo should-not-run; }; mqtt_password core MQTT_CORE_PASSWORD' _ "$PROVISION"
  [ "$output" = "fake-core" ]
  run bash -c 'source "$1"; ENV[MQTT_CORE_PASSWORD]=; CREDSTORE_DIR=/store
    systemd-creds() { echo "$*"; }; mqtt_password core MQTT_CORE_PASSWORD' _ "$PROVISION"
  [ "$output" = "decrypt --name=mqtt-password /store/motorvarmare-core.mqtt-password -" ]
}

@test "myweblog_env prints the broker, the account and the client id" {
  run bash -c 'source "$1"; '"$FAKE_ENV"'; myweblog_env' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf 'MQTT_HOST=127.0.0.1
MQTT_USER=myweblog
MYWEBLOG_CLIENT_ID=1')" ]
  [[ "$output" != *fake-api-key* && "$output" != *fake-myweblog* ]]
}

@test "core.env and web.env contain no secrets" {
  run bash -c 'source "$1"; '"$FAKE_ENV"'; core_env' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf 'MQTT_HOST=127.0.0.1\nMQTT_USER=core')" ]
  run bash -c 'source "$1"; '"$FAKE_ENV"'; web_env https://pi.example-tailnet.ts.net' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf 'MQTT_HOST=127.0.0.1\nMQTT_USER=web\nWEB_PUBLIC_URL=https://pi.example-tailnet.ts.net')" ]
  out=$(bash -c 'source "$1"; '"$FAKE_ENV"'; core_env; web_env https://x' _ "$PROVISION")
  [[ "$out" != *PASSWORD* && "$out" != *HASH* && "$out" != *SECRET* && "$out" != *fake* ]]
}

@test "env_has_no_secrets rejects PASSWORD, HASH and SECRET also in /proc environ format" {
  ok="$BATS_TEST_TMPDIR/ok" bad="$BATS_TEST_TMPDIR/bad"
  printf 'MQTT_HOST=127.0.0.1\0MQTT_USER=core\0CREDENTIALS_DIRECTORY=/run/credentials/x\0' > "$ok"
  run bash -c 'source "$1"; env_has_no_secrets "$2"' _ "$PROVISION" "$ok"
  [ "$status" -eq 0 ]
  for word in PASSWORD HASH SECRET; do
    printf 'MQTT_HOST=127.0.0.1\0MQTT_%s=x\0' "$word" > "$bad"
    run bash -c 'source "$1"; env_has_no_secrets "$2" "$3"' _ "$PROVISION" "$ok" "$bad"
    [ "$status" -eq 1 ]
  done
  run bash -c 'source "$1"; env_has_no_secrets "$2"' _ "$PROVISION" "$BATS_TEST_TMPDIR/missing"
  [ "$status" -ne 0 ]
}

# services SVC_ACTIVE REV: runs step_services with stubs; logs systemctl calls.
services() {
  bash -c 'source "$1"; MQTT_STATE_DIR=$2; LOG=$3; ACTIVE=$4; REV=$5; RESTART[web]=${6:-}
    install_logged() { return 1; }
    git() { echo "git $*" >> "$LOG"; echo "$REV"; }
    systemctl() { echo "systemctl $*" >> "$LOG"; [[ $1 != is-active ]] || ((ACTIVE)); }
    step_services' _ "$PROVISION" "$BATS_TEST_TMPDIR" "$BATS_TEST_TMPDIR/log" "$@"
}

@test "step_services restarts both services when the code has changed" {
  : > "$BATS_TEST_TMPDIR/log"
  run services 1 aaa111
  [ "$status" -eq 0 ]
  grep -qx "git -c safe.directory=/opt/motorvarmare -C $(cd "$BATS_TEST_DIRNAME/../.." && pwd) rev-parse HEAD" "$BATS_TEST_TMPDIR/log"
  grep -qx "systemctl enable --now motorvarmare-core.service motorvarmare-web.service motorvarmare-myweblog.service" "$BATS_TEST_TMPDIR/log"
  grep -qx "systemctl restart motorvarmare-core.service" "$BATS_TEST_TMPDIR/log"
  grep -qx "systemctl restart motorvarmare-web.service" "$BATS_TEST_TMPDIR/log"
  [ "$(cat "$BATS_TEST_TMPDIR/app.rev")" = aaa111 ]

  : > "$BATS_TEST_TMPDIR/log"
  run services 1 aaa111
  [ "$status" -eq 0 ]
  not_grep -q "restart" "$BATS_TEST_TMPDIR/log"

  : > "$BATS_TEST_TMPDIR/log"
  run services 1 aaa111 1
  grep -qx "systemctl restart motorvarmare-web.service" "$BATS_TEST_TMPDIR/log"
  not_grep -q "restart motorvarmare-core" "$BATS_TEST_TMPDIR/log"
}

@test "step_services does not restart a service that enable --now just started" {
  : > "$BATS_TEST_TMPDIR/log"
  run services 0 bbb222
  [ "$status" -eq 0 ]
  grep -qx "systemctl enable --now motorvarmare-core.service motorvarmare-web.service motorvarmare-myweblog.service" "$BATS_TEST_TMPDIR/log"
  not_grep -q "restart" "$BATS_TEST_TMPDIR/log"
  [ "$(cat "$BATS_TEST_TMPDIR/app.rev")" = bbb222 ]
}

# funnel STATUS SERVE: runs step_funnel with stubbed tailscale/timeout; logs commands.
funnel() {
  bash -c 'source "$1"; LOG=$2; STATUS=$3; SERVE=$4
    tailscale() {
      case "$*" in
        "status --json") echo "$STATUS" ;;
        "funnel status --json") echo "$SERVE" ;;
        *) echo "tailscale $*" >> "$LOG" ;;
      esac
    }
    timeout() { echo "timeout $*" >> "$LOG"; }
    step_funnel' _ "$PROVISION" "$BATS_TEST_TMPDIR/log" "$@"
}

CAPS_OK='{"Self":{"DNSName":"pi.example-tailnet.ts.net.","CapMap":{"https":null,"funnel":null,"https://tailscale.com/cap/funnel-ports?ports=443,8443,10000":null}}}'
SERVE_ACTIVE='{"Web":{"pi.example-tailnet.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8080"}}}},"AllowFunnel":{"pi.example-tailnet.ts.net:443":true}}'

@test "step_funnel enables Funnel with timeout when the capabilities exist and Funnel is not active" {
  : > "$BATS_TEST_TMPDIR/log"
  run funnel "$CAPS_OK" '{}'
  [ "$status" -eq 0 ]
  [ "$(cat "$BATS_TEST_TMPDIR/log")" = "timeout 30 tailscale funnel --bg http://127.0.0.1:8080" ]
}

@test "step_funnel does nothing when Funnel is already active" {
  : > "$BATS_TEST_TMPDIR/log"
  run funnel "$CAPS_OK" "$SERVE_ACTIVE"
  [ "$status" -eq 0 ]
  [ ! -s "$BATS_TEST_TMPDIR/log" ]
}

@test "step_funnel runs no command and explains when the capabilities are missing" {
  : > "$BATS_TEST_TMPDIR/log"
  run funnel '{"Self":{"DNSName":"pi.example-tailnet.ts.net.","CapMap":{"https":null}}}' '{}'
  [ "$status" -eq 0 ]
  [ ! -s "$BATS_TEST_TMPDIR/log" ]
  [[ "$output" == *funnel* ]]
  [[ "$output" == *admin* ]]
}

@test "mqtt_client_env creates private config files" {
  run bash -c 'source "$1"; mqtt_client_env u1 p1' _ "$PROVISION"
  [ "$status" -eq 0 ]
  dir="$output"
  [ -d "$dir" ]
  [ "$(stat -c %a "$dir")" = "700" ]
  grep -qx -e '-u u1' "$dir/mosquitto_sub"
  grep -qx -e '-P p1' "$dir/mosquitto_sub"
  grep -qx -e '-u u1' "$dir/mosquitto_pub"
  grep -qx -e '-P p1' "$dir/mosquitto_pub"
  [[ "$output" != *"-P"* ]]
  rm -rf "$dir"
}

@test "step_summary cleans up the client config for core and web and returns 1 on FAIL" {
  d=$(mktemp -d)
  run bash -c 'source "$1"; D=$2; '"$FAKE_ENV"'
    mqtt_client_env() { mkdir -p "$D/$1"; echo "$D/$1"; }
    check() { CHECK_FAILURES=$((CHECK_FAILURES + 1)); }
    step_summary' _ "$PROVISION" "$d"
  [ "$status" -eq 1 ]
  [ ! -d "$d/core" ]
  [ ! -d "$d/web" ]
  rm -rf "$d"
}

@test "step_summary uses the core account for publish/subscribe" {
  d=$(mktemp -d)
  run bash -c 'source "$1"; D=$2; '"$FAKE_ENV"'
    mqtt_client_env() { mkdir -p "$D/$1"; echo "$D/$1"; }
    check() { printf "%s|%s\n" "$1" "$*"; }
    step_summary' _ "$PROVISION" "$d"
  [[ "$output" == *"the core account|"*"_mqtt_pubsub_works $d/core"* ]]
  [[ "$output" != *"the motorvarmare account"* ]]
  rm -rf "$d"
}

# summary_creds ENV_CODE CREDS_CODE: runs step_summary with every check stubbed except the one that
# says whether the credentials for the checks could be decrypted, and prints that check's result.
summary_creds() {
  d=$(mktemp -d)
  bash -c 'source "$1"; D=$2; CREDSTORE_DIR=/store; '"$FAKE_ENV"'; eval "$3"; eval "$4"
    mqtt_client_env() { mkdir -p "$D/$1"; echo "$D/$1"; }
    check() { if [[ $1 == *decrypted* ]]; then shift 3; if "$@"; then echo "creds OK"; else echo "creds FAIL"; fi; fi; }
    step_summary 2> /dev/null' _ "$PROVISION" "$d" "$1" "$2"
  rm -rf "$d"
}

@test "step_summary fails the credentials check when a password cannot be decrypted" {
  run summary_creds 'ENV[MQTT_WEB_PASSWORD]=' 'systemd-creds() { return 1; }'
  [[ "$output" == *"creds FAIL"* ]]
  run summary_creds 'ENV[MQTT_CORE_PASSWORD]=' 'systemd-creds() { return 1; }'
  [[ "$output" == *"creds FAIL"* ]]
}

@test "step_summary passes the credentials check when passwords come from provision.env or decrypt" {
  run summary_creds ':' 'systemd-creds() { return 1; }'
  [[ "$output" == *"creds OK"* ]]
  run summary_creds 'ENV[MQTT_CORE_PASSWORD]=; ENV[MQTT_WEB_PASSWORD]=' 'systemd-creds() { echo decrypted-pw; }'
  [[ "$output" == *"creds OK"* ]]
}

@test "log2ram_size_ok tolerates spaces around findmnt's value (' 128M')" {
  run bash -c 'source "$1"; log2ram_size_ok " 128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok "128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok " 40M"' _ "$PROVISION"
  [ "$status" -eq 1 ]
}
