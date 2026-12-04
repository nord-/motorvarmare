#!/bin/bash
# Starts Mosquitto for development with the same configuration as on the Pi.
# The passwords are obviously fake and come from dev/mosquitto.env.
set -euo pipefail

src=/app/provision/files/mosquitto
cp "$src/motorvarmare.conf" /etc/mosquitto/conf.d/
[ -f "$src/acl" ] && cp "$src/acl" /etc/mosquitto/acl

passwd=/etc/mosquitto/passwd
: > "$passwd"
declare -A users=([shelly]=MQTT_SHELLY_PASSWORD [core]=MQTT_CORE_PASSWORD [web]=MQTT_WEB_PASSWORD [myweblog]=MQTT_MYWEBLOG_PASSWORD)
for user in "${!users[@]}"; do
    pw=$(grep "^${users[$user]}=" /app/dev/mosquitto.env | cut -d= -f2-)
    echo "$user:$pw" >> "$passwd"
done
mosquitto_passwd -U "$passwd"

chown mosquitto:mosquitto "$passwd"
chmod 600 "$passwd"
if [ -f /etc/mosquitto/acl ]; then
    chown mosquitto:mosquitto /etc/mosquitto/acl
    chmod 600 /etc/mosquitto/acl
fi

exec mosquitto -c /etc/mosquitto/mosquitto.conf
