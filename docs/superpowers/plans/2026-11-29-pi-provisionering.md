# Pi provisioning – implementation plan

> **For agents:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to carry out the plan task by task. The steps use checkboxes (`- [ ]`) for tracking.

**Goal:** Versioned, idempotent scripts and config files that take the Raspberry Pi from a flashed card to a host ready for operation (Mosquitto, Tailscale, log2ram, automatic updates, SSH hardening, static IP), plus a checklist for the human.

**Architecture:** Bash. Pure functions live in `provision/lib/*.sh` and are unit tested with bats in GitHub Actions (Ubuntu). `provision.sh` consists of one function per step in the spec and a `main` that runs only when the script is not sourced. What requires a real Pi is verified in the last task together with Rickard.

**Tech:** bash 5, bats-core 1.11, shellcheck, GitHub Actions (`ubuntu-latest`). On the Pi: Raspberry Pi OS Lite 64-bit (Debian 13 trixie), Mosquitto 2, Tailscale, log2ram (Debian's package), netplan + NetworkManager, unattended-upgrades.

**Spec:** `docs/superpowers/specs/2026-11-29-pi-provisionering-design.md`. Read it. The plan does not repeat the rationale.

## Global requirements

- LF line endings in all files (`* text=auto eol=lf` already exists). Never write CRLF.
- All scripts start with `#!/usr/bin/env bash` and `set -euo pipefail`, and are committed as executable: `git update-index --chmod=+x <file>`.
- Everything must pass `shellcheck` without remarks.
- No passwords as command-line arguments. Temporary files with secrets are created with `umask 077`.
- Debian's conffiles (`/etc/mosquitto/mosquitto.conf`, `/etc/log2ram.conf`, `/etc/systemd/journald.conf`, `/etc/ssh/sshd_config`) must never be modified. Only drop-ins are used.
- Config files are written only when the content changes. Services are reloaded or restarted only when something has changed.
- Output and comments are written in Swedish. Commit messages are written in Swedish without AI attribution. (Historical: superseded by the all-English rule in `CLAUDE.md`.)
- Work is done on the branch `pi-provisionering`.
- Locally there is neither WSL nor Docker, so the bats tests run in CI. The verification step is `git push` followed by `gh run watch --exit-status`. Each step with "push" is preceded by a commit of the changed files. The red step is committed with `Test: …` first in the message.

## Review focus

1. **`provision.env` with values that contain `=`, `$`, space or `#`.** The value must be read literally, and everything after the first `=` belongs to the value. The test is in task 1.
2. **`authorized_keys` with one valid and one broken line.** No hardening should happen, and the script should print a warning. The test is in task 6.
3. **`set-static-ip.sh` with a gateway outside the subnet or a prefix above 32.** The script must reject the arguments before anything is changed. The test is in task 2.
4. **Re-run after an interruption**, for example Ctrl-C at the Tailscale login or a network error during `apt`. The next run must continue without errors. This is verified in task 9.
5. **The summary before the reboot for log2ram.** It must show FAIL with the action "reboot" and not crash. This is verified in task 9.

---

## File structure

| File | Responsibility |
| --- | --- |
| `provision/lib/common.sh` | logging, `die`, env file loading, install-if-changed, check framework for the summary |
| `provision/lib/netplan.sh` | IPv4/CIDR validation, subnet check, rendering of netplan YAML |
| `provision/lib/ssh.sh` | validation of `authorized_keys` |
| `provision/provision.sh` | step functions `step_*` and `main` |
| `provision/set-static-ip.sh` | static IP (and `--remove` to go back to DHCP) |
| `provision/provision.env.example` | template |
| `provision/files/…` | config files according to the spec's repo structure |
| `tests/provision/*.bats` | unit tests for `lib/` |
| `.github/workflows/provision-ci.yml` | shellcheck, executable-bit check, bats |
| `docs/provisionering.md` | checklist for the human |

`provision.sh` and `set-static-ip.sh` source the libraries with `source "$(dirname "$(readlink -f "$0")")/lib/common.sh"`.

---

### Task 1: Base library, CI and gitignore

**Files:**
- Create: `provision/lib/common.sh`, `tests/provision/common.bats`, `.github/workflows/provision-ci.yml`
- Modify: `.gitignore`. Replace the .NET block with `.venv/` and `__pycache__/`, and add `provision/provision.env`.

**Interface (produced):**
- `log_info MSG`, `log_warn MSG`: write to stderr with the prefix `[info]` and `[warning]` respectively.
- `die MSG`: writes `[error] MSG` and exits with code 1.
- `load_env FILE KEY...`: fills the global assoc array `ENV` (must be declared with `declare -gA ENV`) and calls `die` if:
  - the file is missing
  - `stat -c %a` is not `600`
  - the owner (`stat -c %U`) is not in `$ENV_ALLOWED_OWNERS` (default `"mv root"`)
  - a line contains `\r`
  - a line is neither empty, a `#` comment, nor `KEY=value` with a key matching `^[A-Z_][A-Z0-9_]*$`
  - any of KEY... is missing or empty

  The value is everything after the first `=`, literally.
- `install_if_changed SRC DEST MODE OWNER:GROUP`: returns 0 if the file was written and 1 if content, mode and owner already matched. Uses `cmp -s` and `install -m MODE -o OWNER -g GROUP`.
- `write_if_changed DEST MODE OWNER:GROUP`: the same, but the content is read from stdin via a temporary file in DEST's directory.
- `check NAME FIX -- CMD...`: runs CMD and prints `OK   NAME` or `FAIL NAME – fix: FIX`. Increments the global `CHECK_FAILURES` on failure and is never affected by `set -e`.
- `checks_result`: returns 0 if `CHECK_FAILURES` is 0, otherwise 1.

- [ ] **Step 1: Write failing tests** in `tests/provision/common.bats`. Each test creates files in `$BATS_TEST_TMPDIR` and sets `ENV_ALLOWED_OWNERS="$(id -un)"`.
  - `load_env reads values literally`: the line `MQTT_APP_PASSWORD=a=b $c #d e` gives `ENV[MQTT_APP_PASSWORD]` equal to `a=b $c #d e`.
  - `load_env skips comments and blank lines`.
  - `load_env rejects CR`: a file with `printf 'A=x\r\n'` gives `status -ne 0` and output that contains the `\r` error.
  - `load_env rejects mode 644`, `load_env rejects wrong owner` (`ENV_ALLOWED_OWNERS=nobody`), `load_env rejects missing key`, `load_env rejects empty value` and `load_env rejects invalid line` (`foo bar`).
  - `install_if_changed writes a new file` gives return code 0 and mode 640. A second call gives return code 1 and unchanged mtime (`stat -c %Y`).
  - `install_if_changed writes on changed content` gives return code 0.
  - `write_if_changed` is tested in the same three ways with content from stdin.
  - `check counts failures without aborting`: under `set -e`, `check a x -- true` and `check b y -- false` give `CHECK_FAILURES == 1`, output with `OK   a` and `FAIL b – fix: y`, and `checks_result` returns 1.

- [ ] **Step 2: Write `.github/workflows/provision-ci.yml`.** It runs on `push` and `pull_request` and has three steps:
  - `git ls-files -z 'provision/*.sh' | xargs -0 -r shellcheck`. `git ls-files` is used so as not to fail before any top-level scripts exist.
  - executable-bit check that fails if `git ls-files -s 'provision/*.sh'` shows any mode other than `100755` for files directly under `provision/`. The libraries in `lib/` are sourced and need not be executable.
  - `npm i -g bats@1.11.0 && bats tests/provision`

- [ ] **Step 3: Push and check that CI fails.** Run `git push`, then `gh run watch --exit-status`. Expected: FAIL in bats, because `common.sh` is missing.

- [ ] **Step 4: Implement `provision/lib/common.sh`** according to the interface. The library does not set `set -e` itself; it is inherited from the caller.

- [ ] **Step 5: Commit and push, and check that CI passes.** Commit message: `Add base library, tests and CI for the provisioning`. Include `.gitignore`. Expected: all steps green.

---

### Task 2: Network library

**Files:** Create `provision/lib/netplan.sh` and `tests/provision/netplan.bats`.

**Interface (produced):**
- `valid_ipv4 IP`: returns 0 or 1. Requires four octets 0–255 without leading zeros.
- `valid_cidr CIDR`: returns 0 or 1, for `IP/prefix` with prefix 1–32.
- `same_subnet CIDR IP`: returns 0 if IP is in CIDR's network. The computation is done with integer arithmetic in bash.
- `render_netplan_yaml CIDR GATEWAY DNS`: writes YAML to stdout, exactly:
  ```yaml
  network:
    version: 2
    renderer: NetworkManager
    ethernets:
      eth0:
        dhcp4: false
        addresses: [CIDR]
        routes:
          - to: default
            via: GATEWAY
        nameservers:
          addresses: [DNS]
  ```

- [ ] **Step 1: Write failing tests.**
  - `valid_cidr` accepts `192.168.1.50/24` and rejects `192.168.1.50/33`, `192.168.1.256/24`, `192.168.01.5/24` and `192.168.1.50`.
  - `same_subnet 192.168.1.50/24 192.168.1.1` returns 0, while `same_subnet 192.168.1.50/24 192.168.2.1` returns 1. `same_subnet 10.0.0.5/8 10.255.0.1` returns 0.
  - `render_netplan_yaml 192.168.1.50/24 192.168.1.1 192.168.1.1` gives exactly the expected text, compared with a heredoc.

- [ ] **Step 2: Push and check that CI fails.** Expected: FAIL in `netplan.bats`.

- [ ] **Step 3: Implement `provision/lib/netplan.sh`.**

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add network library for static IP`.

---

### Task 3: Config files and env template

**Files:** Create:
- `provision/provision.env.example`, with content exactly according to the spec
- `provision/files/mosquitto/motorvarmare.conf`
- `provision/files/journald/90-motorvarmare.conf`
- `provision/files/apt/52motorvarmare-upgrades`
- `provision/files/ssh/00-motorvarmare.conf`
- `tests/provision/files.bats`

**Content:**
- **`motorvarmare.conf`:** the lines in the order the spec gives: `listener 1883`, `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest none`, `log_dest stderr`, `log_type error`, `log_type warning`, `log_type notice`.
- **`90-motorvarmare.conf`:**
  ```
  [Journal]
  Storage=persistent
  SystemMaxUse=50M
  ```
- **`52motorvarmare-upgrades`:**
  ```
  APT::Periodic::Update-Package-Lists "1";
  APT::Periodic::Unattended-Upgrade "1";
  Unattended-Upgrade::Origins-Pattern {
          "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation";
  };
  Unattended-Upgrade::Automatic-Reboot "true";
  Unattended-Upgrade::Automatic-Reboot-Time "22:00";
  ```
  Origin and label are confirmed against `apt-cache policy` on the Pi in task 9.
- **`00-motorvarmare.conf`:** `PasswordAuthentication no`

- [ ] **Step 1: Write failing tests** in `files.bats`.
  - In the mosquitto file, `log_dest none` comes before `log_dest stderr`. Check with line numbers from `grep -n`.
  - The mosquitto file contains `allow_anonymous false` and `persistence false`.
  - No file under `provision/` contains `\r`.
  - `provision.env.example` contains exactly the keys `MQTT_SHELLY_PASSWORD` and `MQTT_APP_PASSWORD`.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Create the files.**

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add config files and env template for the provisioning`.

---

### Task 4: `provision.sh`, steps 1–4 (pre-check, packages, time, logging)

**Files:** Create `provision/provision.sh` (executable) and `tests/provision/provision.bats`.

**Interface:**
- Uses `load_env`, `install_if_changed`, `log_*` and `die` from task 1, and the files from task 3.
- Produced:
  - `REPO_DIR` (the repo root, derived from the script's path) and `FILES_DIR="$REPO_DIR/provision/files"`.
  - The global assoc array `ENV`.
  - `NEEDS_REBOOT=0|1`.
  - The functions `step_precheck`, `step_packages`, `step_time` and `step_logging`.
  - `main`, which calls the steps in the spec's order and ends with `step_summary`. It runs only when `[[ "${BASH_SOURCE[0]}" == "$0" ]]`.

**What the steps do:**
- **`step_precheck`:** requires `EUID == 0` and runs `load_env "$REPO_DIR/provision/provision.env" MQTT_SHELLY_PASSWORD MQTT_APP_PASSWORD`.
- **`step_packages`:** runs `apt-get update` and `apt-get install -y mosquitto mosquitto-clients unattended-upgrades log2ram rsync`, with `DEBIAN_FRONTEND=noninteractive`.
- **`step_time`:**
  - sets the time zone `Europe/Stockholm` if `timedatectl show -p Timezone --value` differs
  - runs `systemctl enable systemd-time-wait-sync.service`
- **`step_logging`:**
  - installs the journald file to `/etc/systemd/journald.conf.d/90-motorvarmare.conf` with mode 644 and owner `root:root`. On change, `systemctl restart systemd-journald` is run.
  - If `findmnt -n -o SOURCE /var/log` is not `log2ram`: if `du -sm /var/log` is at least 100, `journalctl --vacuum-size=40M` is run, with a log line about what was done. Then `NEEDS_REBOOT=1` is set.

- [ ] **Step 1: Write failing tests** in `provision.bats`. The script is sourced with `source provision/provision.sh` and `main` must not run.
  - `sourcing does not run main`: no side effects, and `declare -F step_precheck` succeeds.
  - `step_precheck requires root`: run with `EUID` not 0, that is as a normal user in CI. Expected: `status -ne 0` and a message about root.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Implement** the steps and `main`. For now `main` contains only steps 1–4 and an empty `step_summary`. Commit the script with `git update-index --chmod=+x provision/provision.sh`.

- [ ] **Step 4: Commit and push, and check that CI passes**, including shellcheck and the executable bit. Commit message: `Add provision.sh: pre-check, packages, time and logging`.

---

### Task 5: `provision.sh`, steps 5–8 (Mosquitto, Tailscale, app foundation, updates)

**Files:** Modify `provision/provision.sh` and `tests/provision/provision.bats`.

**Interface (produced):**
- `mqtt_passwd_fingerprint`: writes the sha256 (hex) of the text `shelly:${ENV[MQTT_SHELLY_PASSWORD]}\nmotorvarmare:${ENV[MQTT_APP_PASSWORD]}\n` to stdout.
- The step functions `step_mosquitto`, `step_tailscale`, `step_app_base` and `step_upgrades`.

**What the steps do:**
- **`step_mosquitto`:**
  - Installs the conf file with mode 644 and owner `root:root`. On change, `systemctl restart mosquitto` is run and then `rm -f /var/log/mosquitto/mosquitto.log*`.
  - The password file is rebuilt if the fingerprint differs from `/var/lib/motorvarmare-provision/mqtt-passwd.sha256`, if `/etc/mosquitto/passwd` is missing, or if `stat -c '%U:%G %a'` is not `mosquitto:mosquitto 600`.
  - The rebuild is done according to the spec: a temporary file in `/etc/mosquitto/`, `mosquitto_passwd -U`, then `chown`, `chmod` and `mv`. The fingerprint is saved with mode 600 and `systemctl reload mosquitto` is run.
- **`step_tailscale`:**
  - If `tailscale` is missing, it is installed from Tailscale's official apt repo. The key is fetched from `https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.noarmor.gpg` to `/usr/share/keyrings/tailscale-archive-keyring.gpg` and the list from `…/${VERSION_CODENAME}.tailscale-keyring.list` to `/etc/apt/sources.list.d/tailscale.list`. `VERSION_CODENAME` is read from `/etc/os-release`.
  - Then `apt-get update && apt-get install -y tailscale`.
  - If `tailscale status` fails, `tailscale up` is run without `--ssh`.
  - Then `tailscale set --auto-update` is always run.
- **`step_app_base`:**
  - Creates the user with `id motorvarmare || useradd --system --no-create-home --shell /usr/sbin/nologin motorvarmare`.
  - Creates the directory with `install -d -m 755 /etc/motorvarmare`.
  - Writes three lines to `/etc/motorvarmare/motorvarmare.env` with `write_if_changed`, mode 600 and owner `root:root`: `MQTT_HOST=127.0.0.1`, `MQTT_USER=motorvarmare` and `MQTT_PASSWORD=…`.
- **`step_upgrades`:** installs `52motorvarmare-upgrades` in `/etc/apt/apt.conf.d/` with mode 644 and owner `root:root`.

- [ ] **Step 1: Write a failing test:** `mqtt_passwd_fingerprint is deterministic and sensitive to passwords`. With `ENV` set to `s1`/`a1` the result equals `printf 'shelly:s1\nmotorvarmare:a1\n' | sha256sum | cut -d' ' -f1`. If `a1` is changed to `a2` the result is different.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Implement** the functions and add them to `main` in the spec's order.

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add Mosquitto, Tailscale, app foundation and updates to provision.sh`.

---

### Task 6: SSH hardening

**Files:** Create `provision/lib/ssh.sh` and `tests/provision/ssh.bats`. Modify `provision/provision.sh`.

**Interface (produced):**
- `authorized_keys_valid FILE`: returns 0 if the file exists, has at least one key line, and every line that is not empty or a comment is accepted by `ssh-keygen -lf <(printf '%s\n' "$line")`. Otherwise 1 is returned.
- `step_ssh`:
  - If `/etc/ssh/sshd_config.d/00-motorvarmare.conf` already exists, it is logged that it is kept and the function returns.
  - Otherwise `authorized_keys_valid /home/mv/.ssh/authorized_keys` must succeed and `journalctl -u ssh.service --grep 'Accepted publickey for mv ' -o cat -n 1 | grep -q .` must find something.
  - When the conditions are met, the file is installed with mode 644 and owner `root:root`, and `sshd -t` is run. If it succeeds, `systemctl reload ssh` is run. If it fails, the file is removed and `die` is called.
  - When the conditions are not met, `log_warn` is written with what is missing.

- [ ] **Step 1: Write failing tests.** The keys are generated in the test with `ssh-keygen -t ed25519 -N '' -f "$BATS_TEST_TMPDIR/k"`.
  - A file with one valid key gives 0.
  - A valid key plus a comment and a blank line gives 0.
  - A valid key plus the line `ssh-ed25519 broken` gives 1.
  - An empty file gives 1, and a missing file gives 1.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Implement** `lib/ssh.sh` and `step_ssh`, and add the step to `main`.

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add SSH hardening with key validation`.

---

### Task 7: The summary with checks

**Files:** Modify `provision/provision.sh` and `tests/provision/common.bats`.

**Interface:**
- Uses `check` and `checks_result` from task 1.
- Produced: `step_summary`, which returns `checks_result`. `main` ends with the same code.
- Produced: `mqtt_client_env USER PASS`, which creates a directory with `mktemp -d` and mode 700, with the files `mosquitto_pub` and `mosquitto_sub`. Each file contains the lines `-u USER` and `-P PASS`. The function writes the directory's path to stdout. The clients read the files via `XDG_CONFIG_HOME=<directory>`, so that the password is not visible in the process list.

**Checks,** one `check` per line in the spec's step 10, in the same order and with the spec's action texts:
- Mosquitto listens: `ss -ltn` contains `0.0.0.0:1883`.
- Pub/sub test:
  - `mosquitto_sub -t motorvarmare/provision-test -C 1 -W 5` is run in the background.
  - After `sleep 1`, `mosquitto_pub -t motorvarmare/provision-test -m ok` is run.
  - The subscriber must receive `ok`.
- Anonymous connection is denied: `mosquitto_pub` without login must fail.
- No open log file: `ls -l /proc/$(pidof mosquitto)/fd` does not contain `/var/log/mosquitto`.
- Tailscale:
  - `tailscale ip -4` succeeds.
  - Automatic update is checked in `tailscale debug prefs`, where `AutoUpdate.Apply` must be `true`. Confirmed on the Pi in task 9.
- log2ram:
  - `findmnt -n -o SOURCE /var/log` is `log2ram`.
  - `findmnt -n -o SIZE /var/log` is `128M`.
  - Action text: `reboot (sudo reboot) and run the script again`.
- journald: the last `Storage=` and `SystemMaxUse=` in `systemd-analyze cat-config systemd/journald.conf` are `persistent` and `50M` respectively.
- `/tmp`: `findmnt -n -o FSTYPE /tmp` is `tmpfs`.
- The clock:
  - `timedatectl show -p NTPSynchronized --value` is `yes`.
  - `systemctl is-enabled systemd-time-wait-sync` succeeds.
- Updates:
  - `apt-config dump` contains `APT::Periodic::Unattended-Upgrade "1"`, `Raspberry Pi Foundation` and `Automatic-Reboot-Time "22:00"`.
  - `systemctl is-active apt-daily.timer apt-daily-upgrade.timer` succeeds.
- Output that is not checks:
  - `sshd -T | grep -i '^passwordauthentication'`
  - `ip -4 -o addr show eth0`, which shows the IP address the plugs should use
  - if `NEEDS_REBOOT=1`: a clear line saying that the Pi needs a reboot

- [ ] **Step 1: Write a failing test:** `mqtt_client_env creates private config files`. The directory has mode 700. The file `mosquitto_sub` contains the lines `-u u1` and `-P p1`. No password is written to stdout, only the path.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Implement** `mqtt_client_env` and `step_summary`. The temporary directory is removed with `trap … RETURN`.

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add summary with checks to provision.sh`.

---

### Task 8: `set-static-ip.sh`

**Files:** Create `provision/set-static-ip.sh` (executable) and `tests/provision/set-static-ip.bats`.

**Interface:**
- Uses `valid_cidr`, `valid_ipv4`, `same_subnet` and `render_netplan_yaml` from task 2, and `die` and `log_*`.
- Call: `set-static-ip.sh <ip/prefix> <gateway> [dns]` or `set-static-ip.sh --remove`. `main` runs only when the script is not sourced.
- Produced: `parse_args "$@"`, which sets `MODE` (`set` or `remove`) as well as `CIDR`, `GATEWAY` and `DNS`. It calls `die` on the wrong number of arguments, invalid CIDR, invalid gateway or DNS, or a gateway outside the subnet.

**Flow for `set`,** which follows the spec point by point:
1. Check that the script is run as root.
2. Pre-check of network control:
   - `netplan get ethernets.eth0` must return something.
   - `nmcli -t -f NAME,DEVICE connection show --active` must not show any profile on `eth0` whose name lacks the prefix `netplan-`.
   - Otherwise `die` with an explanation.
3. Idempotence: if `ip -4 -o addr show eth0` already shows CIDR and `/etc/netplan/90-motorvarmare-static.yaml` has the same content as the candidate, write that and exit with code 0.
4. Write the candidate to `$(mktemp -d)/90-motorvarmare-static.yaml` with mode 600.
5. Run `netplan try --config-file <candidate> --timeout 300`. Save the return code, but do not let it abort the script.
6. After the run: find the newest file matching `/etc/netplan/90-motorvarmare-static*.yaml` that is not the stable name. Rename it to `/etc/netplan/90-motorvarmare-static.yaml` with mode 600.
7. Verify:
   - `ip -4 -o addr show eth0` contains CIDR.
   - `/run/NetworkManager/system-connections/netplan-eth0*.nmconnection` contains `method=manual`.
8. If anything in steps 5–7 failed:
   - remove all files matching `/etc/netplan/90-motorvarmare-static*`
   - run `netplan apply`
   - `die` with the text "The change was reverted – the Pi is running with the previous network settings."

**`--remove`:** remove `/etc/netplan/90-motorvarmare-static*.yaml`, run `netplan apply` and print the new address. The command is used to test the script at home and then go back to DHCP.

- [ ] **Step 1: Write failing tests** for `parse_args`. The script is sourced and `parse_args` is called in `run`.
  - `192.168.1.50/24 192.168.1.1` gives `MODE=set` and `DNS=192.168.1.1`.
  - With a third argument `1.1.1.1`, `DNS=1.1.1.1`.
  - `--remove` gives `MODE=remove`.
  - `192.168.1.50/24 192.168.2.1` gives `status -ne 0` and a message about the subnet.
  - `192.168.1.50/33 192.168.1.1` gives `status -ne 0`.
  - No arguments give `status -ne 0` and the usage text.

- [ ] **Step 2: Push and check that CI fails.**

- [ ] **Step 3: Implement** the script and commit it as executable.

- [ ] **Step 4: Commit and push, and check that CI passes.** Commit message: `Add set-static-ip.sh with netplan try and revert`.

---

### Task 9: Checklist and verification on the Pi (together with Rickard)

**Files:** Create `docs/provisionering.md`. Modify `README.md`: add a link to the checklist under "Structure" and update "Status".

`docs/provisionering.md` contains the spec's workflow (steps 1–11) verbatim as a numbered checklist. In addition:
- The Shelly section with field names, after checking against https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch.
- How to find the DHCP pool in the MR200's web interface: Advanced → Network → DHCP Server.
- **Trial of static IP at home** before the club visit: run `set-static-ip.sh` with an address outside the home router's DHCP pool, confirm, reboot and verify. Then go back with `set-static-ip.sh --remove`.

Rickard performs the following steps on the Pi while the agent guides, reads output and fixes errors. Each error found is fixed in the files of the right task, and CI must pass before the next step is taken.

- [ ] **Step 1: Write `docs/provisionering.md` and update README.** Commit message: `Add checklist for provisioning`.
- [ ] **Step 2: [Pi] Run checklist steps 1–5,** the first run. Expected:
  - The Tailscale login waits and continues after login.
  - The summary shows FAIL only for log2ram, with the action "reboot".
- [ ] **Step 3: [Pi] Confirm the Raspberry Pi origin** with `apt-cache policy | grep -A1 archive.raspberrypi`. Fix `52motorvarmare-upgrades` if origin or label differs.
- [ ] **Step 4: [Pi] Check the Tailscale prefs** with `tailscale debug prefs`. Fix the check in `step_summary` if the field name for automatic update differs.
- [ ] **Step 5: [Pi] Do checklist steps 6–7.** An interruption at the login must be handled: interrupt once with Ctrl-C at the Tailscale login on a new node, or simulate by re-running. Expected: all checks OK.
- [ ] **Step 6: [Pi] Run the script once more.** Expected:
  - No lines about installed files or restarted services.
  - All checks OK.
  - `journalctl -u mosquitto --since -5min` shows no restart.
- [ ] **Step 7: [Pi] Do checklist step 8, the SSH key.** Expected:
  - `sshd -T` shows `passwordauthentication no`.
  - `ssh -o PubkeyAuthentication=no mv@…` is denied.
  - Also try with a broken line in `authorized_keys` on a copy, so that the script shows a warning and does not harden. This is done before the real hardening.
- [ ] **Step 8: [Pi] Configure a Shelly plug** according to the checklist. Expected: `mosquitto_sub` shows `<device-id>/status/switch:0`.
- [ ] **Step 9: [Pi] Try static IP at home** according to the checklist, including a reboot. Then go back with `--remove`.
- [ ] **Step 10: Commit and push all fixes.** CI must pass. Update the checklist with what turned out to be different in reality.
