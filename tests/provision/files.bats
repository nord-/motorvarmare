#!/usr/bin/env bats

# not_grep ARGS...: succeeds only if grep finds nothing (a bare "!" does not stop a bats test).
not_grep() { ! grep "$@"; }

setup() {
  ROOT="$BATS_TEST_DIRNAME/../.."
  MOSQ="$ROOT/provision/files/mosquitto/motorvarmare.conf"
}

@test "mosquitto: log_dest none comes before log_dest stderr" {
  none=$(grep -n '^log_dest none$' "$MOSQ" | cut -d: -f1)
  stderr=$(grep -n '^log_dest stderr$' "$MOSQ" | cut -d: -f1)
  [ -n "$none" ]
  [ -n "$stderr" ]
  [ "$none" -lt "$stderr" ]
}

@test "mosquitto: no anonymous and no persistence" {
  grep -qx 'allow_anonymous false' "$MOSQ"
  grep -qx 'persistence false' "$MOSQ"
}

@test "mosquitto: other required lines are present" {
  grep -qx 'listener 1883' "$MOSQ"
  grep -qx 'password_file /etc/mosquitto/passwd' "$MOSQ"
  grep -qx 'log_type error' "$MOSQ"
  grep -qx 'log_type warning' "$MOSQ"
  grep -qx 'log_type notice' "$MOSQ"
}

@test "journald: persistent storage with cap 50M" {
  f="$ROOT/provision/files/journald/90-motorvarmare.conf"
  grep -qx '\[Journal\]' "$f"
  grep -qx 'Storage=persistent' "$f"
  grep -qx 'SystemMaxUse=50M' "$f"
}

@test "apt: updates with reboot 22:00 and Raspberry Pi origin" {
  f="$ROOT/provision/files/apt/52motorvarmare-upgrades"
  grep -q 'APT::Periodic::Update-Package-Lists "1";' "$f"
  grep -q 'APT::Periodic::Unattended-Upgrade "1";' "$f"
  grep -q 'Raspberry Pi Foundation' "$f"
  grep -q 'Automatic-Reboot "true";' "$f"
  grep -q 'Automatic-Reboot-Time "22:00";' "$f"
}

@test "ssh: disables password login" {
  grep -qx 'PasswordAuthentication no' "$ROOT/provision/files/ssh/00-motorvarmare.conf"
}

@test "no file under provision/ contains CR" {
  run grep -rlI $'\r' "$ROOT/provision"
  [ "$status" -eq 1 ]
}

@test "provision.env.example contains exactly the nine keys, without values" {
  f="$ROOT/provision/provision.env.example"
  run bash -c "grep -E '^[A-Z_]+=' '$f' | cut -d= -f1 | sort | tr '\n' ' '"
  [ "$output" = "ADMIN_PASSWORD_HASH MQTT_CORE_PASSWORD MQTT_MYWEBLOG_PASSWORD MQTT_SHELLY_PASSWORD MQTT_WEB_PASSWORD MYWEBLOG_API_KEY MYWEBLOG_CLIENT_ID WEB_SESSION_SECRET WIDGET_PASSWORD_HASH " ]
  run grep -E '^[A-Z_]+=.' "$f"
  [ "$status" -eq 1 ]
}

@test "mosquitto: the ACL is enabled" {
  grep -qx 'acl_file /etc/mosquitto/acl' "$MOSQ"
}

systemd_unit() { printf '%s/deploy/systemd/motorvarmare-%s.service' "$ROOT" "$1"; }

declare -gA MEMORY_MAX=([core]=150M [web]=150M [myweblog]=100M)

@test "systemd: common lines in all three units" {
  for svc in core web myweblog; do
    f=$(systemd_unit "$svc")
    grep -qx "ExecStart=/usr/bin/python3 -m motorvarmare.$svc" "$f"
    grep -qx 'Environment=PYTHONPATH=/opt/motorvarmare/src' "$f"
    grep -qx "User=motorvarmare-$svc" "$f"
    grep -qx "EnvironmentFile=/etc/motorvarmare/$svc.env" "$f"
    grep -qx 'After=mosquitto.service network-online.target' "$f"
    grep -qx 'Wants=network-online.target' "$f"
    grep -qx 'Restart=on-failure' "$f"
    grep -qx 'RestartSec=5' "$f"
    grep -qx 'ProtectSystem=strict' "$f"
    grep -qx 'ProtectHome=yes' "$f"
    grep -qx 'PrivateTmp=yes' "$f"
    grep -qx 'NoNewPrivileges=yes' "$f"
    grep -qx "MemoryMax=${MEMORY_MAX[$svc]}" "$f"
    grep -qx 'WantedBy=multi-user.target' "$f"
    not_grep -q 'time-sync.target' "$f"
  done
}

@test "systemd: core has StateDirectory and its credential" {
  f=$(systemd_unit core)
  grep -qx 'StateDirectory=motorvarmare' "$f"
  grep -qx 'StateDirectoryMode=0700' "$f"
  run grep -c '^LoadCredentialEncrypted=' "$f"
  [ "$output" = 1 ]
  grep -qx 'LoadCredentialEncrypted=mqtt-password:/etc/credstore.encrypted/motorvarmare-core.mqtt-password' "$f"
}

@test "systemd: web has its four credentials and no StateDirectory" {
  f=$(systemd_unit web)
  not_grep -q '^StateDirectory' "$f"
  run grep -c '^LoadCredentialEncrypted=' "$f"
  [ "$output" = 4 ]
  for name in mqtt-password widget-password-hash admin-password-hash session-secret; do
    grep -qx "LoadCredentialEncrypted=$name:/etc/credstore.encrypted/motorvarmare-web.$name" "$f"
  done
}

@test "systemd: myweblog has its two credentials and no StateDirectory" {
  f=$(systemd_unit myweblog)
  not_grep -q '^StateDirectory' "$f"
  run grep -c '^LoadCredentialEncrypted=' "$f"
  [ "$output" = 2 ]
  for name in mqtt-password api-key; do
    grep -qx "LoadCredentialEncrypted=$name:/etc/credstore.encrypted/motorvarmare-myweblog.$name" "$f"
  done
}

@test "no file under deploy/ contains CR" {
  run grep -rlI $'\r' "$ROOT/deploy"
  [ "$status" -eq 1 ]
}
