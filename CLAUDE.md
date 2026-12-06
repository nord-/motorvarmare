# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## The project

Booking-driven engine heater control for the hangar of Trollhättans Flygklubb. A booking in MyWeblog should switch on the aircraft's engine heater 5 h before takeoff and switch it off about 1 h after takeoff. It should also be possible to see status and power, toggle manually, and enable/disable the schedule. All of this happens through a web app embedded in the club's Google Sites page.

`docs/overlamning.md` is the source for hardware, network, decisions and their rationale, and open questions. Read it before proposing architecture or hardware changes. The decisions there (Shelly + WiFi/MQTT, no Home Assistant, Pi 4 1 GB, Tailscale Funnel) are already made.

The app is written in **Python** (decided; the handover lists the language as an open question). Four Shelly plugs, but the number must be configuration-driven.

Deploying new code to the Pi: see "Deploying new code" in `docs/provisionering.md`.

Status: provisioning of the Pi is done and has been run on real hardware (`provision/`, checklist in `docs/provisionering.md`). Remaining there: the first trial of `set-static-ip.sh` on site at the club (unverified against real netplan/NetworkManager).

The application is built in three slices (#1 web service with plug status and manual control, #2 schedule, #3 MyWeblog). Slice 1 is deployed on the Pi and verified against a real plug (2026-11-30). Slices 2 (scheduled control) and 3 (MyWeblog) are built and verified in Rickard's home environment (2026-12-06). The network chain CPE210 (WISP) → EAP110 → plugs → Pi was bench-tested at home the same day, see "Network bench test" in `docs/provisionering.md`. Remaining is the work on site at the club: the CPE's WAN client towards `TP-Link_07AF`, the Pi's static IP and repointing the plugs' MQTT server, mounting, point 4 of the hardware checklist (embedding in Google Sites), and the ACL test 1b on the real Pi (needs sudo, see `tests/fixtures/shelly/README.md`).

## Build and test

- **The development environment is Docker Desktop** (Debian trixie image with the same package versions as on the Pi, see `Dockerfile` and `deploy/apt-packages.txt`). The code is mounted as a volume.
  - Whole suite (pytest): `docker compose run --rm test`
  - One path: `docker compose run --rm test pytest <path> -v`
  - Bats for the provisioning scripts: `docker compose run --rm test bats tests/provision`
  - Smoke test: `docker compose up -d mosquitto sim myweblog-fake myweblog core web`, then open `http://localhost:8080/widget` and `http://localhost:8080/admin`.
  - In Git Bash, paths that start with `/` may need `MSYS_NO_PATHCONV=1`.
- The scripts are Bash (`provision/provision.sh`, `provision/set-static-ip.sh`, libraries in `provision/lib/`). Bats unit tests are in `tests/provision/*.bats`.
- CI (`.github/workflows/app-ci.yml` and `provision-ci.yml`) builds the same image and runs the suite, `shellcheck -x -P SCRIPTDIR`, the executable bit 100755 on `provision/*.sh` and `bats tests/provision`. Bats runs as non-root via `dev/run-as-host-user.sh` (some tests require it). Verify with `git push` followed by `gh run list` and `gh run watch <id> --exit-status`.
- Scripts that are run directly must be committed as executable: `git update-index --chmod=+x <file>`.
- The app uses only the standard library and the packages in `deploy/apt-packages.txt` (no pip on the Pi). Test helpers are in `tests/helpers.py`.

## Architectural constraints that are not visible in the code

- **The plugs sit behind the CPE210's NAT.** The Pi cannot reach them. The Shelly plugs connect outbound to Mosquitto on the Pi, and all control and status goes through MQTT (Shelly Gen2+ RPC: `<prefix>/rpc`, `<prefix>/status/...`, `<prefix>/events/rpc`). `<prefix>` is the plug's topic prefix, which can differ from the device id and must not contain `/`. Never propose HTTP calls directly to the plugs.
- **Fail-safe lives in the plug, not in the Pi.** The plugs have `auto_off` as a hard cap. `core` sets it only on adopt and rename (retrying until the check has completed) and never corrects it afterwards (decided 2026-11-30); a disabled `auto_off` is shown as a warning in admin, detected via the plug's `config_changed` event. Automatic control (the schedule, #2) must never leave a plug on without a time limit and sends on-commands with `toggle_after`. Manual switch-on (slice 1) is sent without `toggle_after` and applies until someone switches off or the plug's `auto_off` fires; this is a deliberate decision. The plug has one timer: `toggle_after` replaces the `auto_off` timer and is not capped by it (verified 2026-12-01), so `core` caps every `toggle_after` at `PLUG_AUTO_OFF_SECONDS` and refuses to start if that is below 21600 s.
- **Scheduling (slices 2 and 3) syncs one-off jobs into the plug's own schedule.** Departures are the manual booking plus the MyWeblog bookings of the aircraft linked to the plug; the window is `departure − 5 h` to `departure + 1 h`, and overlapping windows form a block. `core` keeps one `Switch.Set` job with `toggle_after` per window that starts within 48 h, at most 10 per plug, in the plug's own schedule (`Schedule.*`); the manual booking's job is synced as soon as it is booked (up to 7 days ahead) and always counts among them. Syncs run on booking, linking, a changed MyWeblog `data` message, regained contact and `core` start/reconnect; jobs are recognised by their year field. A booking changed while its window runs follows the change rule, and a start guard per window switches the plug on (with `toggle_after`) if it is still off 60 s into the window. Until a `data` message with bookings has arrived since `core` started, the MyWeblog bookings are unknown and sync is create-only: it creates missing jobs and deletes only jobs whose start has passed. The accepted edge cases are listed under "Scheduling: accepted behaviour" in `docs/overlamning.md`.
- **MyWeblog runs as its own process and account.** `motorvarmare-myweblog` (`python3 -m motorvarmare.myweblog`, system user `motorvarmare-myweblog`, MQTT account `myweblog`) is the only process that talks to MyWeblog and the only one that holds the API key, as a systemd credential. It publishes bookings on `motorvarmare/myweblog/data` and has no write access to plug topics; `core` turns the bookings into plug jobs.
- **SD card and 1 GB RAM.** Minimise disk writes (log2ram, no Mosquitto persistence) and keep the memory footprint small.
- **Web exposure via Tailscale Funnel.** Funnel handles TLS and the app runs HTTP on localhost. The widget (`/widget`, status and control) is framed by Google Sites, so `Content-Security-Policy: frame-ancestors` must allow Google's embedding domains. The widget controls with a password per action and without a session, because third-party cookies are blocked. Admin (`/admin`, login with session) is opened in its own tab, never in an iframe.
- **MQTT ACL without `pattern` rules.** The client chooses its own client id, so `%c` rules grant write access to other clients' topics. The accounts `core`, `web`, `shelly` and `myweblog` have explicit rules (`provision/files/mosquitto/acl`). Do not widen the ACL to get rid of denied publishes from the plugs.
- **Secrets via systemd credentials.** They are stored encrypted in `/etc/credstore.encrypted/` and read by the services as files in `$CREDENTIALS_DIRECTORY`, never as environment variables. Widget and admin passwords exist on the Pi only as argon2 hashes. `/etc/motorvarmare/*.env` contains no secrets.

## Conventions

- The repo is **public** (github.com/nord-/motorvarmare). WiFi passwords, MQTT logins, Tailscale keys, MyWeblog keys and password hashes must never be committed, except the fake development credentials under `dev/`. They must live in local files that `.gitignore` excludes.
- Everything in the repository is in English: code, comments, logs, UI and documentation. Conversation with Rickard may be in Swedish.
- Commit messages are semantic commits in English: `<type>(<scope>): <subject>`, where type is one of feat, fix, docs, style, refactor, test, chore, perf, build, ci. The last line is `Closes #<issue>` when the change completes the issue, otherwise `Refs #<issue>` (`Refs` only links; it does not close the issue). Never add AI attribution.
- Line endings are **LF** throughout the repo (`* text=auto eol=lf`), a deliberate exception to the global CRLF rule: everything in the repo is run or read on the Pi (Linux), where CRLF breaks scripts and puts `\r` in values. Write new files with LF and do not add CRLF rules.
