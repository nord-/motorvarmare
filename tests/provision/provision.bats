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

@test "the precheck requires the nine keys and not MQTT_APP_PASSWORD" {
  export ENV_ALLOWED_OWNERS
  ENV_ALLOWED_OWNERS="$(id -un)"
  f="$BATS_TEST_TMPDIR/provision.env"
  keys="MQTT_SHELLY_PASSWORD MQTT_CORE_PASSWORD MQTT_WEB_PASSWORD WIDGET_PASSWORD_HASH ADMIN_PASSWORD_HASH WEB_SESSION_SECRET MYWEBLOG_CLIENT_ID MYWEBLOG_API_KEY MQTT_MYWEBLOG_PASSWORD"
  for k in $keys; do
    printf '%s=fake\n' $keys | grep -v "^$k=" > "$f"
    chmod 600 "$f"
    run bash -c 'source "$1"; load_provision_env "$2"' _ "$PROVISION" "$f"
    [ "$status" -ne 0 ]
    [[ "$output" == *"$k"* ]]
  done
  printf '%s=fake\n' $keys > "$f"
  run bash -c 'source "$1"; load_provision_env "$2"' _ "$PROVISION" "$f"
  [ "$status" -eq 0 ]
}

@test "mqtt_passwd_fingerprint covers shelly, core, web and myweblog" {
  expected=$(printf 'shelly:s1\ncore:c1\nweb:w1\nmyweblog:m1\n' | sha256sum | cut -d' ' -f1)
  fp() {
    bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=$2; ENV[MQTT_CORE_PASSWORD]=$3; ENV[MQTT_WEB_PASSWORD]=$4
      ENV[MQTT_MYWEBLOG_PASSWORD]=$5; mqtt_passwd_fingerprint' _ "$PROVISION" "$@"
  }
  [ "$(fp s1 c1 w1 m1)" = "$expected" ]
  [ "$(fp s1 c1 w2 m1)" != "$expected" ]
  [ "$(fp s1 c2 w1 m1)" != "$expected" ]
  [ "$(fp s2 c1 w1 m1)" != "$expected" ]
  [ "$(fp s1 c1 w1 m2)" != "$expected" ]
}

@test "the password file is built with the same accounts as the fingerprint" {
  run bash -c 'source "$1"; ENV[MQTT_SHELLY_PASSWORD]=s1; ENV[MQTT_CORE_PASSWORD]=c1; ENV[MQTT_WEB_PASSWORD]=w1
    ENV[MQTT_MYWEBLOG_PASSWORD]=m1; mqtt_passwd_content' _ "$PROVISION"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf 'shelly:s1\ncore:c1\nweb:w1\nmyweblog:m1')" ]
}

@test "step_mosquitto installs the ACL with 600 mosquitto:mosquitto and reloads" {
  log="$BATS_TEST_TMPDIR/log"
  run bash -c 'source "$1"; MQTT_STATE_DIR=$2/state; LOG=$3; '"$FAKE_ENV"'
    _mqtt_passwd_stale() { return 1; }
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

@test "log2ram_size_ok tolerates spaces around findmnt's value (' 128M')" {
  run bash -c 'source "$1"; log2ram_size_ok " 128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok "128M"' _ "$PROVISION"
  [ "$status" -eq 0 ]
  run bash -c 'source "$1"; log2ram_size_ok " 40M"' _ "$PROVISION"
  [ "$status" -eq 1 ]
}
