#!/usr/bin/env bats

setup() {
  ROOT="$BATS_TEST_DIRNAME/../.."
  MOSQ="$ROOT/provision/files/mosquitto/motorvarmare.conf"
}

@test "mosquitto: log_dest none kommer före log_dest stderr" {
  none=$(grep -n '^log_dest none$' "$MOSQ" | cut -d: -f1)
  stderr=$(grep -n '^log_dest stderr$' "$MOSQ" | cut -d: -f1)
  [ -n "$none" ]
  [ -n "$stderr" ]
  [ "$none" -lt "$stderr" ]
}

@test "mosquitto: inga anonyma och ingen persistens" {
  grep -qx 'allow_anonymous false' "$MOSQ"
  grep -qx 'persistence false' "$MOSQ"
}

@test "mosquitto: övriga obligatoriska rader finns" {
  grep -qx 'listener 1883' "$MOSQ"
  grep -qx 'password_file /etc/mosquitto/passwd' "$MOSQ"
  grep -qx 'log_type error' "$MOSQ"
  grep -qx 'log_type warning' "$MOSQ"
  grep -qx 'log_type notice' "$MOSQ"
}

@test "journald: persistent lagring med tak 50M" {
  f="$ROOT/provision/files/journald/90-motorvarmare.conf"
  grep -qx '\[Journal\]' "$f"
  grep -qx 'Storage=persistent' "$f"
  grep -qx 'SystemMaxUse=50M' "$f"
}

@test "apt: uppdateringar med omstart 22:00 och Raspberry Pi-ursprung" {
  f="$ROOT/provision/files/apt/52motorvarmare-upgrades"
  grep -q 'APT::Periodic::Update-Package-Lists "1";' "$f"
  grep -q 'APT::Periodic::Unattended-Upgrade "1";' "$f"
  grep -q 'Raspberry Pi Foundation' "$f"
  grep -q 'Automatic-Reboot "true";' "$f"
  grep -q 'Automatic-Reboot-Time "22:00";' "$f"
}

@test "ssh: stänger av lösenordsinloggning" {
  grep -qx 'PasswordAuthentication no' "$ROOT/provision/files/ssh/00-motorvarmare.conf"
}

@test "ingen fil under provision/ innehåller CR" {
  run grep -rlI $'\r' "$ROOT/provision"
  [ "$status" -eq 1 ]
}

@test "provision.env.example innehåller exakt de två nycklarna" {
  f="$ROOT/provision/provision.env.example"
  run bash -c "grep -E '^[A-Z_]+=' '$f' | cut -d= -f1 | sort | tr '\n' ' '"
  [ "$output" = "MQTT_APP_PASSWORD MQTT_SHELLY_PASSWORD " ]
}
