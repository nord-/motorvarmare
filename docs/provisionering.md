# Provisioning the Pi

Checklist from a flashed card to a Pi that is ready for operation. Background and rationale are in `docs/superpowers/specs/2026-11-29-pi-provisionering-design.md`.

Prerequisite: the card is flashed with Raspberry Pi Imager (Raspberry Pi OS Lite 64-bit, Debian 13), hostname `motorflygklubb-mv`, user `mv`, SSH enabled with a password.

## Checklist

1. Log in: `ssh mv@motorflygklubb-mv.local`
2. Update, install git and reboot (always – firmware updates require a reboot even when no kernel was updated):
   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo apt install -y git
   sudo reboot
   ```
3. Clone the repo as `mv` into a pre-created directory in `/opt`:
   ```bash
   sudo install -d -o mv -g mv /opt/motorvarmare
   git clone https://github.com/nord-/motorvarmare /opt/motorvarmare
   ```
4. Create the secrets:
   ```bash
   cd /opt/motorvarmare/provision
   install -m 600 provision.env.example provision.env
   openssl rand -hex 24   # run once per password and paste in
   ```
   Keys in `provision.env`. An empty value means "keep what is already provisioned"; a value creates or changes the secret. On a new Pi every key needs a value, and the script aborts listing the keys that are empty although nothing is provisioned from them yet:
   - `MQTT_SHELLY_PASSWORD`, `MQTT_CORE_PASSWORD`, `MQTT_WEB_PASSWORD`: MQTT passwords for the plugs and the `core` and `web` services. Generated with `openssl rand -hex 24`. They must exist in plain text, because Mosquitto's password file is built from them.
   - `WIDGET_PASSWORD_HASH`, `ADMIN_PASSWORD_HASH`: argon2 hashes of the widget password (shared with the members) and the admin password. See the next paragraph.
   - `WEB_SESSION_SECRET`: key for the session cookies, `openssl rand -hex 24`.
   - `MQTT_MYWEBLOG_PASSWORD`: MQTT password for the `myweblog` service, generated with `openssl rand -hex 24`. It must exist in plain text too, because Mosquitto's password file is built from it.
   - `MYWEBLOG_CLIENT_ID`, `MYWEBLOG_API_KEY`: the club's MyWeblog client id and API key.

   `MQTT_APP_PASSWORD` from the earlier provisioning is dropped. The script removes the old user `motorvarmare` and `/etc/motorvarmare/motorvarmare.env`.

   **Create the hashes on the development computer, not on the Pi** (the plain-text passwords must never exist there). Run once per password:
   ```powershell
   docker compose run --rm test python3 -m motorvarmare.web.auth hash
   ```
   - Run it in PowerShell or Windows Terminal. There the container gets a TTY and asks for the password without echoing it.
   - In Git Bash (mintty) stdin is not a TTY, and the password is then visible on screen. Do not use Git Bash for this.
   - Paste the hash into `provision.env`. `$` in the hashes needs no quotes, because `load_env` reads the values literally.
   - Keep the plain-text passwords only in the password manager.

   Keep the contents of `provision.env` in a password manager – without it, all plugs must be reconfigured if the card dies. After a successful run, blank the values (`KEY=`): the script has put the passwords in Mosquitto (hashed) and in `/etc/credstore.encrypted/`, and it warns about every value that is left. The file then stays as a template, and later you only set the key that is new or should change.
5. `sudo /opt/motorvarmare/provision/provision.sh`. The first run waits at the Tailscale login: open the link that is printed and log in, and the script continues. The summary shows FAIL for log2ram until the Pi has been rebooted (step 7), and FAIL for Funnel until step 6 is done.
6. In the Tailscale admin console:
   - Disable the key expiry ("Disable key expiry") for the node, otherwise remote access is lost after 180 days.
   - Enable Funnel for the node: enable HTTPS certificates and MagicDNS for the tailnet, and give the node the `funnel` attribute in the access policy. Port 443 must be allowed for Funnel. Without this the script runs no `tailscale funnel` command (which could otherwise wait indefinitely for interactive activation), but prints what is missing and continues.
   - Then run `sudo /opt/motorvarmare/provision/provision.sh` again. It enables Funnel and prints the public address (`https://<node>.<tailnet>.ts.net`). The address is embedded in Google Sites; `WEB_PUBLIC_URL` is set automatically by the script from the node's DNS name.
7. Reboot (log2ram is activated on reboot) and run `sudo /opt/motorvarmare/provision/provision.sh` again.
8. Add your public SSH key to `~mv/.ssh/authorized_keys`, log in once with the key and run the script again – that turns off password login. The script hardens only if every line in `authorized_keys` is a valid key and the journal shows a key login as `mv`; otherwise it prints a warning and leaves password login on.
9. Configure the Shelly plugs (section below) and verify with `mosquitto_sub`.
10. On site at the club, logged in via the Tailscale address (100.x – it survives the address change on the LAN): `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` and point the plugs at the new address (see "Setting the static IP"). Bring a micro-HDMI cable and a keyboard as a fallback – Windows cannot read the card's ext4 partition, so a faulty network configuration cannot be fixed from the Windows computer.
11. When everything works: save an image of the card to the spare card. The image contains the secrets and the Tailscale identity – store the spare card securely and **never** start both cards at the same time (node conflict in Tailscale).

## Deploying new code

As `mv` in `/opt/motorvarmare`:

```bash
git pull
sudo provision/provision.sh
```

The script restarts `motorvarmare-core`, `motorvarmare-web` and `motorvarmare-myweblog` when the code, a unit file or an env file has changed (a code change is detected by comparing `git rev-parse HEAD` against `/var/lib/motorvarmare-provision/app.rev`). The summary shows whether the services are running and whether Funnel is active.

The script must be run from the clone in `/opt/motorvarmare`; it refuses to run from anywhere else, because the units hard-code `PYTHONPATH=/opt/motorvarmare/src`.

The script is idempotent: a second run must not install or change any files or restart any services, and all checks must be OK.

After the run:

1. Check that all three services started cleanly: `journalctl -u motorvarmare-core -u motorvarmare-web -u motorvarmare-myweblog -n 50`. There should be no warnings or errors, and `core` should log `has contact` for each adopted plug.
2. Switch a plug on and off from admin and from the widget. The web log shows `Plug <name> switched <on|off> from <widget|admin> by <address>`.

`core` configures a plug only on adopt and rename, so a deploy never changes the configuration of plugs that are already adopted. To apply a changed desired configuration to an adopted plug, rename it in admin to a temporary name and back (admin does not send a rename to the same name) and look for `configuration changed: …` in the `core` log. A warning `no reply to Shelly.GetConfig, configuration check will be retried` means the check is still pending; `core` retries every 30 s while the plug is reachable.

**Slice 2 deploy step:** after deploying slice 2, rename each adopted plug in admin to a temporary name and back, as above. Then check on the Pi that `Switch.GetConfig` shows `initial_state: restore_last` and `Sys.GetConfig` shows `location.tz: Europe/Stockholm`. `core` refuses to start if `PLUG_AUTO_OFF_SECONDS` is below 21600 (one 6 h window); the default 28800 is fine.

**Slice 3 deploy step:** in this order:

1. Set `MYWEBLOG_CLIENT_ID`, `MYWEBLOG_API_KEY` and `MQTT_MYWEBLOG_PASSWORD` (`openssl rand -hex 24`) in `/opt/motorvarmare/provision/provision.env` **before** running the script (add the lines if the file lacks them). `provision.sh` refuses to run while they are empty and nothing is provisioned from them. Blank them again afterwards.
2. `git pull`, then `sudo /opt/motorvarmare/provision/provision.sh`.
3. In admin, check that the MyWeblog system row shows a successful fetch.
4. In admin, link each plug to its aircraft.
5. Check that `Sys.GetConfig` shows `location.tz: Europe/Stockholm` on each plug. The jobs are written in Swedish local time, so a plug in another time zone heats at the wrong hour.

Development smoke test for slice 3: `docker compose up -d mosquitto sim myweblog-fake myweblog core web`. Bookings are changed by editing `dev/myweblog-fake.json`; the fake MyWeblog reads that file on every request.

`master` history is linear (PRs are rebase-merged), so `git pull` fast-forwards. If the clone has diverged because a branch was force-pushed, `git fetch origin && git reset --hard origin/master` is correct, since nothing on the Pi is committed.

## Secrets and configuration on the Pi

- **Encrypted secrets** (systemd credentials) are in `/etc/credstore.encrypted/` (root, 700, files mode 600), one file per secret: `motorvarmare-core.mqtt-password`, `motorvarmare-web.mqtt-password`, `motorvarmare-web.widget-password-hash`, `motorvarmare-web.admin-password-hash`, `motorvarmare-web.session-secret`, `motorvarmare-myweblog.mqtt-password` and `motorvarmare-myweblog.api-key`. The services get them as files in `$CREDENTIALS_DIRECTORY`; they are not visible in the process environment.
- The encryption uses the host key (`systemd-creds setup`). The Pi 4 has no TPM, so this does not protect against someone who has the whole SD card. A copy of `/etc` without the host key cannot be decrypted.
- Provisioning re-encrypts a secret only when the file is missing or the value in `provision.env` has changed (a sha256 per value is stored in `/var/lib/motorvarmare-provision/`), and then restarts the service. An empty value is skipped. Change a password by setting it in `provision.env`, running the script and blanking it again. Mosquitto's password file is updated per account in the same way (one fingerprint per account); the accounts without a value keep their hash.
- If `ADMIN_PASSWORD_HASH` is changed, all admin sessions become invalid.
- **Non-secret configuration:** `/etc/motorvarmare/core.env` and `/etc/motorvarmare/web.env` (including `MQTT_HOST` and `WEB_PUBLIC_URL`), and `/etc/motorvarmare/myweblog.env` (`MQTT_HOST`, `MQTT_USER` and `MYWEBLOG_CLIENT_ID`). The plug configuration (`config.json`) is in `/var/lib/motorvarmare/` and is written by `core`. Thresholds in `config.json` are changed over SSH: stop `core`, edit the file with `sudo` (the directory is owned by `motorvarmare-core`, mode 0700) and start `core`, otherwise `core` may overwrite the change.

## The Shelly plugs

Per plug, via the plug's web interface. The field names have been checked against Shelly's documentation for [Switch](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch) and [MQTT](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Mqtt) (2026-11-29).

1. Connect to WiFi (at home: the home network; at the club: the EAP110's SSID).
2. Update the firmware.
3. Set a password on the plug's web interface.
4. MQTT (`MQTT.SetConfig`):
   - `enable`: on
   - `server`: `<the Pi's IP>:1883`
   - `user`: `shelly`
   - `pass`: the password `MQTT_SHELLY_PASSWORD` from `provision.env` (written but never shown by `MQTT.GetConfig`)
   - `enable_rpc`: on (mentioned in the documentation but not in the configuration table; check that the option exists in the web interface)
5. Note the plug's **topic prefix** (the field `topic_prefix`; the default is the device id but it may have been changed, e.g. `shellyflyg1-e4b063000001`). It is the prefix used in all MQTT topics and that links plug ↔ aircraft in the app. The device id is shown as `src` in RPC replies and may differ. The topic prefix must **not** contain `/` (the app does not handle that) and must not start with `motorvarmare`.

The rest is set by `core` itself when the plug is adopted (the notifications `status_ntf` and `rpc_ntf`, `auto_off` with `PLUG_AUTO_OFF_SECONDS`, `initial_state: restore_last`, `location.tz: Europe/Stockholm`, Shelly Cloud, BLE and own AP off, name). Later deviations are shown in admin but not corrected.

Verify on the Pi with the account `core` (which may read and write all topics; `shelly` and `web` are restricted by the ACL). The password is read from an options file so that it is not visible in the process list:

```bash
mkdir -p ~/.config && umask 077
printf -- '-u core\n-P %s\n' '<MQTT_CORE_PASSWORD>' > ~/.config/mosquitto_sub
mosquitto_sub -t '#' -v
```

The plug should show `<prefix>/online true`. When `core` has switched on `status_ntf`, the plug sends `<prefix>/status/switch:0` on every change. RPC can be tried like this (the password is then visible in the process list for a short while; use only on the Pi during a trial run): publish `{"id":1,"src":"provtest","method":"Switch.GetStatus","params":{"id":0}}` on `<prefix>/rpc` and listen on `provtest/rpc`. Verified 2026-11-29 against an Outdoor Plug S Gen3. After a reboot the output is restored to its state before the reboot (`initial_state: restore_last`, set by `core` in slice 2) and a fresh `auto_off` timer starts. Delete `~/.config/mosquitto_sub` afterwards.

If the plug is already adopted in the app, `core` publishes its own RPC calls with `src: "motorvarmare-core"`; they are also visible in `mosquitto_sub -t '#' -v`.

**Scheduling (slice 2), tested 2026-12-01 against an Outdoor Plug S Gen3 (`S3PL-20112EU`, firmware 2.2.0):** the plug has one timer. `toggle_after` replaces the `auto_off` timer and is not capped by it (`auto_off_delay` 60 and `toggle_after` 120 stayed on for 120 s), so `core` caps every `toggle_after` at `PLUG_AUTO_OFF_SECONDS`. A plug holds at most 20 schedule jobs. `core` only creates and deletes jobs whose `timespec` has a year field and leaves the plug's own jobs alone.

## Network bench test (done 2026-12-06)

Installation order steps 2–4 in `docs/overlamning.md` were run at home, with an IoT network standing in for the MR200 (the Pi is on that network):

- **CPE210:** operation mode AP Client Router (WISP), WAN client towards the upstream WiFi (DHCP), LAN `192.168.0.254`, DHCP pool `192.168.0.100–199`. A computer behind it reached the Pi on port 1883.
- **EAP110-Outdoor:** AP with the SSID `FlygklubbenHangar` (2.4 GHz, WPA2-PSK, client isolation off), DHCP reservation outside the pool in the CPE (`192.168.0.222`). It comes back with the reserved address after a reboot.
- **Wiring:** the two passive PoE injectors are connected LAN to LAN, with no switch. The CPE's gateway has no free port in that chain, so the CPE's web interface is reached over the EAP's WiFi (`http://192.168.0.254`). Configure the EAP on its own first, before connecting the two.
- **Plugs:** all four are on `FlygklubbenHangar`, have reservations outside the pool, and show `has contact` in `core`. The plugs' web interfaces are reachable only from a device on `FlygklubbenHangar`, because the CPE does NAT.
- **Subnets:** the CPE's LAN must not use the same subnet as the router upstream of it, or traffic to the Pi goes out on the wrong side. Read the MR200's LAN address (`http://tplinkmodem.net`) before connecting the CPE; if it is `192.168.0.x`, move the CPE's LAN to another subnet and redo the reservations.

The installation at the club was done on 2026-12-12, see "Installation at the club" below.

## Finding the router's DHCP pool (before static IP)

The static address must be **outside** the router's DHCP pool. In the MR200's web interface: **Advanced → Network → DHCP Server**. The pool is shown as a start and end address. Pick an address outside the range, in the same subnet as the gateway.

Without the router's password, look at which addresses the devices on the network have (`ip neigh show dev eth0` on the Pi) and check that the candidate does not answer `ping`.

## Installation at the club (done 2026-12-12)

- **Network:** the MR200 is `192.168.1.1/24`. The CPE210's WAN client is connected to `TP-Link_07AF` and has a `192.168.1.x` address by DHCP; its LAN (`192.168.0.x`) is unchanged from the bench test, so the subnets do not collide.
- **The Pi:** static `192.168.1.50/24`, gateway and DNS `192.168.1.1`. The router's password is unknown, so the DHCP pool was not read. The devices on the network had `.107`–`.114`, which matches TP-Link's default pool `192.168.1.100–199`, and `.50` did not answer `ping`. Ask the club for the router's password and check the pool when possible.
- **Plugs:** three plugs are in operation and connect to `192.168.1.50:1883`; Mosquitto sees them all coming from the CPE's WAN address, because the CPE does NAT. The fourth plug is a spare.
- Mounting, the Funnel checks (points 5–6 of the hardware checklist) and the ACL trial 1b are done. Embedding in Google Sites (point 4) remains.

### Setting the static IP

On Raspberry Pi OS, NetworkManager runs `eth0` with the profile `netplan-eth0` and stores it as `/etc/netplan/90-NM-<uuid>.yaml`. `set-static-ip.sh` therefore changes the profile with `nmcli`, which persists through a reboot. The first version of the script added its own netplan file and ran `netplan try`; on the Pi that merged the address into NetworkManager's file but never activated it, because NetworkManager kept the DHCP address under a generated in-memory profile after its restart, and the script then rolled back.

Bring a micro-HDMI cable and a keyboard as a fallback. Windows cannot read the card's ext4 partition, so a faulty network configuration cannot be fixed from there.

1. Log in over the Tailscale address (`ssh mv@motorflygklubb-mv`), which survives the address change on the LAN.
2. Run `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]`. The script first schedules a rollback to DHCP in 5 minutes (`motorvarmare-ip-rollback.timer`), then switches the address. Press ENTER within 4 minutes to keep it. If the SSH session is lost, log in again via Tailscale and run `sudo systemctl stop motorvarmare-ip-rollback.timer`.
3. If the script says that `eth0` is not run by `netplan-eth0` (`nmcli device` shows `connected (externally)`), reboot the Pi and run it again.
4. Check with `ip -4 addr show eth0`, reboot the Pi and verify that it answers on the new address and via Tailscale.
5. Point the plugs at the new address (MQTT server `<ip>:1883`).
6. `sudo /opt/motorvarmare/provision/set-static-ip.sh --remove` goes back to DHCP.

## Hardware verification of slice 1

Run when slice 1 is deployed (the admin and widget passwords are in the password manager).

Note: recorded traffic from a real plug is in `tests/fixtures/shelly/` (see the README there). `<prefix>/online` is retained, so `core` sees all connected plugs immediately after a restart.

1. Discovery, adopt, rename, order and removal from admin (`/login`, then `/admin`).
2. Control from the widget and from admin. Check that the plug turns off after `auto_off_delay`.
3. Temporarily turn off `auto_off` on a plug: within a few seconds admin warns, and the widget's confirmation box says "Does not turn off automatically". `core` does not turn it back on; turn it on again in the plug's web interface, rename the plug in admin (a rename reapplies the whole desired configuration), or remove and adopt it.
4. Embed the widget in Google Sites ("Embed" → URL). Deferred until installation at the club after slice 3 (2026-11-30):
   - Read the whole chain of frames and their origins in the browser's developer tools. If it deviates from the default list in `WEB_FRAME_ANCESTORS` (see the spec), report it as a change to the spec, and put the new value in `web_env()` in `provision.sh`. `/etc/motorvarmare/web.env` is rewritten on every run, so a hand-edited line disappears.
   - Read the iframe's `sandbox` attribute. If `allow-same-origin` is missing, the widget's origin becomes `null`, and CORS is then required for `fetch` against `/api/`. In that case it is a change to the spec.
   - Test in Chrome, Safari (macOS/iOS) and Android, including whether the password manager fills in the field in the iframe.
5. The Funnel address from a mobile network: widget, login and admin. Check in journald (`journalctl -u motorvarmare-web`) that the lockout logs the visitor's IP, not `127.0.0.1`.
6. Admin login and an admin command (e.g. rename a plug) succeed over the Funnel address, with no 403. This verifies that `Host` matches `Origin` behind Funnel.
7. Unplug a plug: "No contact" within 90 s.
