# Pi provisioning – design

Date: 2026-11-29
Status: approved in sections, revised after two independent reviews; awaiting review of the written spec

## Background and goal

Subproject 1 of 2 in the motorvarmare repo (subproject 2 is the application). See `docs/overlamning.md` for hardware, network and earlier decisions.

The goal is to take the Raspberry Pi 4 (1 GB) from a freshly flashed card to a host that is ready for the application, in a way that is versioned and can be recreated if the card dies:

- Mosquitto as MQTT broker for four Shelly Outdoor Plug S Gen3 (the number is configuration-driven in the app; nothing in the provisioning depends on it).
- Tailscale for remote administration (and later Funnel).
- Foundation for the app: service user, directories and config file.
- Low write load on the SD card, correct clock and automatic updates.

Successful result: `provision.sh` can be run on a freshly flashed card and gives a Pi where all checks in the final summary are OK; a second run installs or changes no config files and restarts no services.

## Decisions that govern the design

| Decision | Rationale |
| --- | --- |
| The app is written in Python | Preinstalled on Raspberry Pi OS, no cross-compilation for arm64, small footprint. The language choice was open in the handover. |
| Idempotent `provision.sh` + versioned config files | Can be re-run and recreated on a new card; requires no tools on the Windows computer. |
| LF line endings throughout the repo | Everything in the repo is run or read on the Pi. A deliberate exception to Rickard's global CRLF rule. |
| log2ram from Debian's own package + persistent journald with a cap | The log survives controlled reboots (incl. the automatic one) with few writes to the card. Debian's package needs no third-party repo and is updated automatically. |
| Mosquitto: username/password, no anonymous, no ACL | Rickard's choice. Deliberate risk: the club's WiFi password is known to members, so the `shelly` password can be sniffed and the account can then send commands to all plugs. Mitigated by long random passwords and password-protected plugs. |
| Debian's config files are left untouched; own settings in drop-in directories | A modified conffile makes unattended-upgrades silently hold back the package's updates. |
| Static IP via netplan, set on site at the club | Netplan is the source of network configuration in the current Raspberry Pi OS. `set-static-ip.sh` tests the change and reverts it both at runtime and on disk if it is not confirmed. |
| Automatic updates with reboot at 22:00 | Nobody should have to watch updates. A typical booking start is 07:00 (heating from 02:00); bookings with heating at 22:00 are unusual. |
| Plain sshd over Tailscale, not Tailscale SSH | A single SSH path with a single authorization model (key). |

## Out of scope

- The application (booking polling, scheduler, web app) including the Python venv and systemd unit – subproject 2.
- Tailscale Funnel and embedding on the club site – app phase.
- Configuration of the CPE210 and EAP110-Outdoor and physical mounting – manual according to `docs/overlamning.md`.
- Firewall, ACL per plug and TLS on MQTT – opted out (see the decision table).

## Starting point

The card is already flashed with Raspberry Pi Imager:

- Raspberry Pi OS Lite 64-bit, based on Debian 13 (trixie). Several choices below (the log2ram package, `/tmp` as tmpfs, OpenSSH 10, netplan) presuppose that version.
- Hostname `motorflygklubb-mv`
- User `mv`
- SSH enabled with password login (replaced by a key once the Pi is up)

Imager configures via cloud-init, which affects SSH (`/etc/ssh/sshd_config.d/50-cloud-init.conf`) and network (netplan file from cloud-init, rendered by NetworkManager).

During setup at home the Pi runs DHCP. A fixed IP is set on site at the club.

## Repo structure

```
provision/
  provision.sh                      # idempotent, run as root
  set-static-ip.sh                  # run on site at the club
  provision.env.example             # template for secrets
  files/
    mosquitto/motorvarmare.conf     # → /etc/mosquitto/conf.d/
    journald/90-motorvarmare.conf   # → /etc/systemd/journald.conf.d/
    apt/52motorvarmare-upgrades     # → /etc/apt/apt.conf.d/
    ssh/00-motorvarmare.conf        # → /etc/ssh/sshd_config.d/ (installed only when the conditions in step 9 are met)
docs/
  provisionering.md                 # checklist from flashed card to a Pi ready for operation
.github/workflows/shellcheck.yml    # shellcheck and executable-bit check on provision/*.sh
```

- `provision/provision.env` is added to `.gitignore`.
- The repo has LF line endings (`* text=auto eol=lf`), so scripts and config work directly on the Pi.
- The scripts are committed as executable (`git update-index --chmod=+x provision/*.sh`; files added from Windows otherwise get mode 644). CI checks the executable bit.
- `.gitignore`: the .NET entries are replaced with Python entries (`.venv/`, `__pycache__/`).

## Workflow (the checklist in `docs/provisionering.md`)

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
   Keep the contents of `provision.env` in a password manager – without it, all plugs must be reconfigured if the card dies.
5. `sudo /opt/motorvarmare/provision/provision.sh`. The first run waits at the Tailscale login: open the link that is printed and log in, and the script continues.
6. In the Tailscale admin console: disable the key expiry ("Disable key expiry") for the node, otherwise remote access is lost after 180 days.
7. Reboot (log2ram is activated on reboot) and run `sudo /opt/motorvarmare/provision/provision.sh` again.
8. Add your public SSH key to `~mv/.ssh/authorized_keys`, log in once with the key and run the script again – that turns off password login (see step 9 below).
9. Configure the Shelly plugs (section below) and verify with `mosquitto_sub`.
10. On site at the club, logged in via the Tailscale address (100.x – it survives the address change on the LAN): `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` and point the plugs at the new address. Bring a micro-HDMI cable and a keyboard as a fallback – Windows cannot read the card's ext4 partition, so a faulty network configuration cannot be fixed from the Windows computer.
11. When everything works: save an image of the card to the spare card. The image contains the secrets and the Tailscale identity – store the spare card securely and **never** start both cards at the same time (node conflict in Tailscale).

Deploying new code going forward: `git pull` as `mv` in `/opt/motorvarmare`; restarting the app is specified in the app phase.

## `provision.sh` step by step

In general:

- `set -euo pipefail`; aborts at the first error in steps 1–9.
- Files are installed with a helper function that compares against the existing file and writes only on difference (unchanged mtime on re-run). It reports whether anything changed, and services are reloaded/restarted, and `systemctl daemon-reload` is run, only then.
- The script runs no git commands.
- Passwords are never passed as command-line arguments (visible in the process list); they are written to temporary files with umask 077.

Steps:

1. **Pre-check.** Abort if the script is not run as root. Read `provision.env` with a custom parser (not `source`): lines `KEY=value`, `#` comments and blank lines are allowed, no quotes are interpreted. Abort if the file is missing, does not have mode `600`, is not owned by `mv` or root, if a value contains `\r`, or if any required key is missing or empty.
2. **Packages.** `apt update`; install `mosquitto`, `mosquitto-clients`, `unattended-upgrades`, `log2ram`, `rsync` (used by log2ram for sync). No full upgrade – a re-run must never pull in a new kernel unexpectedly.
3. **Time.** `timedatectl set-timezone Europe/Stockholm` if it differs. NTP via `systemd-timesyncd`. Enable `systemd-time-wait-sync.service`, so that `time-sync.target` means a synchronised clock – the Pi has no battery clock and the app (which in the app phase orders `After=time-sync.target`) must not compute the schedule at the wrong time after a power outage.
   - **Deliberate choice for the app phase:** `systemd-time-wait-sync` has no timeout. Without internet after a power outage the app does not start at all (and calendar timers such as apt-daily and log2ram's daily sync wait). That is preferable to a schedule at the wrong time, but the app phase must take a position on it.
4. **SD card care.**
   - **log2ram** from Debian's own package (installed in step 2): `/var/log` lives in a RAM disk that is written to the card once per day and on controlled shutdown. The log survives planned reboots, including the automatic one at 22:00. On a power outage, what has been logged since the last sync is lost (at most one day). Known cosmetic bug in Debian's package: log2ram's own log is not rotated (Debian #1122989).
   - `/etc/log2ram.conf` is left untouched; the default size `SIZE=128M` is enough and is checked in step 10.
   - Before the first reboot with log2ram: check that `du -s /var/log` is below the RAM disk size; otherwise clean old logs (`journalctl --vacuum-size`) and print what has been done.
   - log2ram is activated only after a reboot – the script prints that a reboot is required if log2ram is not mounted.
   - journald: `/etc/systemd/journald.conf.d/90-motorvarmare.conf` with `Storage=persistent`, `SystemMaxUse=50M` (the prefix sorts the file after any drop-ins from packages). The journal ends up in `/var/log/journal` inside the RAM disk and always fits under its size; a larger cap would fill the RAM disk and stop logging.
   - All logs under `/var/log` (journald, apt, dpkg, unattended-upgrades) therefore end up in the RAM disk.
   - `/tmp` is already tmpfs in Debian 13 – only checked (step 10).
   - The app itself saves important events in `/var/lib/motorvarmare` – app phase.
5. **Mosquitto.**
   - Debian's `/etc/mosquitto/mosquitto.conf` is left untouched (see the decision table).
   - `/etc/mosquitto/conf.d/motorvarmare.conf` (read after Debian's file): `listener 1883` (all interfaces), `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest none` (resets Debian's file log), `log_dest stderr` (to journald), `log_type error`, `log_type warning`, `log_type notice`.
   - `apt install` starts Mosquitto with Debian's default config before our file exists, so a log file has time to be created. When the config file has been installed for the first time and Mosquitto restarted, `/var/log/mosquitto/mosquitto.log*` is removed.
   - The password file is rebuilt when accounts or passwords have changed, or when `/etc/mosquitto/passwd` is missing or has the wrong owner or mode. A sha256 of accounts and passwords is stored in `/var/lib/motorvarmare-provision/mqtt-passwd.sha256` (root, `600`) and compared on every run. Rebuild: write `shelly:<password>` and `motorvarmare:<password>` to a temporary file in `/etc/mosquitto/` (same filesystem, so that the move is atomic), run `mosquitto_passwd -U` on it, set owner `mosquitto:mosquitto` and mode `600`, and move into place as `/etc/mosquitto/passwd`.
   - `systemctl reload mosquitto` if the password file changed; `systemctl restart mosquitto` if the config file changed.
6. **Tailscale.**
   - Install from Tailscale's official apt repo if missing.
   - If the node is not logged in: `tailscale up` (waits until the login via the link is done). No `--ssh`.
   - `tailscale set --auto-update`, because the Tailscale repo is not covered by unattended-upgrades and the node is later exposed via Funnel.
   - Funnel is not touched.
7. **Foundation for the app.**
   - System user `motorvarmare` (no login, no home).
   - `/etc/motorvarmare/motorvarmare.env` with `MQTT_HOST=127.0.0.1`, `MQTT_USER=motorvarmare`, `MQTT_PASSWORD=<from provision.env>`; owner `root:root`, mode `600` (read by systemd as `EnvironmentFile` before privileges are dropped).
   - Venv, `requirements.txt`, systemd unit and `StateDirectory=/var/lib/motorvarmare` – app phase.
8. **Automatic updates.** `/etc/apt/apt.conf.d/52motorvarmare-upgrades`:
   - `APT::Periodic::Update-Package-Lists "1"` and `APT::Periodic::Unattended-Upgrade "1"` (explicit, independent of the package's default).
   - `Unattended-Upgrade::Origins-Pattern`: **adds** the Raspberry Pi archive (kernel, firmware, RPi-patched packages). The list is added to Debian's default in `50unattended-upgrades`, which is not repeated. The exact `origin`/`label` is worked out with `apt-cache policy` during implementation.
   - `Unattended-Upgrade::Automatic-Reboot "true"`, `Automatic-Reboot-Time "22:00"`. A reboot happens only when `/run/reboot-required` exists; unattended-upgrades in Debian 13 creates it via its kernel hook (`/etc/kernel/postinst.d/unattended-upgrades`) when a kernel is installed. This is confirmed at the first kernel update.
9. **SSH hardening.** If `/etc/ssh/sshd_config.d/00-motorvarmare.conf` already exists it is kept – the conditions below govern only the first installation, so that password login is never silently turned back on after the journal has rotated. Otherwise the file (`PasswordAuthentication no`) is installed only if all conditions are met:
   - `~mv/.ssh/authorized_keys` exists and every non-comment line is accepted by `ssh-keygen -lf`.
   - `journalctl -u ssh.service --grep 'Accepted publickey for mv '` gives at least one hit – you have demonstrably logged in with a key. (From OpenSSH 9.8, `sshd-session` logs this, so searching on the identifier `sshd` finds nothing.)

   The file name starts with `00-` because sshd uses the first value it finds and cloud-init's `50-cloud-init.conf` would otherwise win. Before `systemctl reload ssh`, `sshd -t` is run; if it fails, the file is removed again and the script aborts. If the conditions are not met, password login is left on and a warning is printed.
10. **Summary with checks.** Run outside `set -e`; each check gives OK/FAIL, FAIL is followed by an action text, and the script exits with an error code if anything is FAIL.
    - Mosquitto active and listening on `0.0.0.0:1883`.
    - Publish and subscribe with the account `motorvarmare` works (the password is read from a temporary options file, not `-P`).
    - Anonymous connection is denied.
    - Mosquitto has no open file under `/var/log/mosquitto/` (`/proc/<pid>/fd`).
    - Tailscale logged in (shows tailnet name and address) and automatic update on.
    - log2ram active and `/var/log` mounted from log2ram with size 128 MB (FAIL with the action "reboot" if no reboot has been done after installation).
    - journald: `/var/log/journal` exists and `systemd-analyze cat-config systemd/journald.conf` shows `Storage=persistent` and `SystemMaxUse=50M` as the effective values.
    - `/tmp` is tmpfs (action on FAIL: `systemctl enable --now tmp.mount`).
    - Clock synchronised (`timedatectl show -p NTPSynchronized`) and `systemd-time-wait-sync` enabled.
    - Updates: `apt-config dump` shows the Periodic settings, the Raspberry Pi origin and the reboot time, and `apt-daily.timer` and `apt-daily-upgrade.timer` are active.
    - SSH: effective value of `passwordauthentication` according to `sshd -T` (informational).
    - Prints the Pi's IP address on the LAN – the one the plugs should use as MQTT server.

## `set-static-ip.sh`

Run on site at the club, as root, preferably from an SSH session over the Tailscale address: `set-static-ip.sh <ip/prefix> <gateway> [dns]` (DNS default = gateway).

1. **Validation.** Valid address and prefix, and the gateway is in the same subnet.
2. **Pre-check of network control.** Read `netplan get ethernets` and `nmcli -f NAME,DEVICE,FILENAME connection show`. Abort with an explanation if `eth0` is not netplan-controlled (e.g. a standalone NetworkManager profile such as "Wired connection 1") – otherwise two profiles would compete.
3. **Idempotence.** If `eth0` already has exactly the requested address at runtime (`ip -4 addr show eth0`) and the stable file `/etc/netplan/90-motorvarmare-static.yaml` has the same content as the candidate, nothing is done.
4. **Candidate outside `/etc/netplan`.** Write candidate YAML to a temporary file (mode `600`): `renderer: NetworkManager`, `ethernets.eth0` (the same netdef id that cloud-init uses) with `dhcp4: false`, address, `routes: [{to: default, via: <gateway>}]` (not the deprecated `gateway4`) and DNS.
5. **Test.** `netplan try --config-file <candidate> --timeout 300`. With `--config-file`, netplan backs up `/etc/netplan` and restores both runtime and files if the change is not confirmed. Confirmation is done with ENTER in the same terminal (the session over the Tailscale address survives the switch); alternatively `sudo pkill -USR1 -f 'netplan try'` from a new session.
6. **After confirmation.** Rename the file that netplan placed in `/etc/netplan` (it gets the name `<candidate name>.<timestamp>.yaml`) to the stable name `90-motorvarmare-static.yaml`, and check that `ip -4 addr show eth0` shows the new address and that NetworkManager's generated profile for `netplan-eth0` has `method=manual`.
7. **Without confirmation or on error.** The script itself makes sure that no candidate file remains in `/etc/netplan`, runs `netplan apply` and exits with an error code. This also protects against the known bug where reverting from DHCP to a static address does not work at runtime (Launchpad #2083029).

The checklist describes how to find out the router's DHCP pool in the MR200's admin (the address must be outside it) and to verify with a reboot afterwards.

## `provision.env.example`

```
# Generate each password with: openssl rand -hex 24
MQTT_SHELLY_PASSWORD=
MQTT_APP_PASSWORD=
```

The MyWeblog key and login for the control page are added in the app phase.

## The Shelly plugs (manual checklist in `docs/provisionering.md`)

Per plug, via the plug's web interface:

1. Connect to WiFi (at home: the home network; at the club: the EAP110's SSID).
2. Update the firmware.
3. Set a password on the plug's web interface. Turn off the plug's own AP, Bluetooth (BLE) and Shelly Cloud.
4. MQTT: on, server `<the Pi's IP>:1883`, user `shelly`, password from `provision.env`. `enable_rpc` on, `rpc_ntf` on, `status_ntf` on. `enable_control` is left at the default (on); the app uses RPC.
5. Switch: `initial_state: off` (off after a power outage), `auto_off: true`, `auto_off_delay: 28800` (8 h as a hard cap). The field names are checked against Shelly's Switch documentation when the checklist is written.
6. Note the plug's device id (MQTT client id and topic prefix; used for the link plug ↔ aircraft in the app).

**Open test case for the app phase:** the plug's status shows a single timer (`timer_type`). A `toggle_after` therefore probably replaces the `auto_off` timer, so that the 8 h cap does not apply while a `toggle_after` is active. This is tested before the scheduler is built and decides whether the fail-safe reasoning in `CLAUDE.md` needs adjusting.

## Test and verification

- **CI:** a GitHub Action runs `shellcheck` on `provision/*.sh` and checks that the scripts are executable, on push and pull request.
- **On the Pi:** run `provision.sh` twice after the installation is finished. The second run must not install or change any config files or restart any services and must give OK on all checks.
- **SSH:** after hardening, `sshd -T` must show `passwordauthentication no` and login with a password is denied.
- **Static IP:** after `set-static-ip.sh` and a reboot, the Pi must answer on the new address and via Tailscale.
- **Final check:** a Shelly plug connected to the broker; `mosquitto_sub` with the account `motorvarmare` (password via options file) and `-t '#' -v` shows its status.
