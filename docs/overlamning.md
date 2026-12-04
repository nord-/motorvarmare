# Engine heater control – handover

Handover from the planning session (claude.ai) to Claude Code. The hardware has been delivered; the next steps are configuration and code.

Hardware spec (Claude Doc): https://claude.ai/artifact/6uH2nUAiyaS6bjW4FWjrcx

## Purpose

Control engine heaters (classic block heaters, resistive load under 2,500 W per plug) for the club's aircraft in an unheated sheet-metal hangar in western Sweden (Trollhättans Flygklubb, flygklubben.nu).

- A booking in MyWeblog should switch on the engine heater **5 h before the booking's start** and switch it off **about 1 h after start**.
- In addition to the schedule:
  - See the status of the plugs (off/on) and the power (W) through them.
  - Toggle the plugs manually.
  - Enable/disable scheduling remotely.
  - Show status on the club's website and be able to control from there (password protected).

## Physical environment

- The clubhouse is heated. The 4G router sits in the window facing the hangar.
- Distance router → hangar wall: 27 m. The hangar wall facing the clubhouse is **sheet metal** (blocks WiFi).
- Inside the hangar: open hall, about 20 m from the wall to the plugs.
- The WiFi signal from the router has been measured at the hangar wall and is acceptable.
- Power in the hangar is solved with outdoor-rated extension cables.

## Decisions and rationale

| Decision | Why |
| --- | --- |
| Shelly Outdoor Plug S Gen3 instead of IKEA GRILLPLATS | GRILLPLATS is specified for 0–40 °C, dry spaces only, and requires Thread. Shelly handles −25 to +51 °C, IP44, power metering, local API. |
| WiFi + MQTT, not Matter/Thread/Zigbee | No hub or border router needed. Matter is no longer required. |
| CPE210 outside + EAP110-Outdoor inside the wall | The sheet-metal wall blocks WiFi, so the signal must pass through the wall by cable. The CPE210 has a directional antenna and client mode towards any router; the EAP110 has omnidirectional antennas for the hall. Both handle cold. |
| No switch | Two passive PoE injectors are connected LAN to LAN; only two network endpoints. |
| Pi in the clubhouse, not the hangar | Warm and dry, no IP enclosure needed for the Pi. |
| Pi 4 **1 GB**, custom build, **not Home Assistant** | The status page/control must be built anyway for embedding on the club site. HA requires 2 GB. |
| Tailscale Funnel for external access | Free, no DNS move. The domain is at Loopia with DNSSEC; Cloudflare Tunnel would require a DNS move. Funnel makes the CGNAT question irrelevant. |
| No extra 4G router in the hangar | Ruled out for cost reasons. |
| Lexar 633x 64 GB (A1) as system card | The Pi sits in a warm place and writes little; a high-endurance card is not justified. The kit's unmarked db-tronic card becomes the spare card with an image. |

## Hardware (ordered and delivered)

| Component | Qty | Price (SEK) |
| --- | --- | --- |
| TP-Link CPE210 (passive PoE injector included) | 1 | 499.00 |
| TP-Link EAP110-Outdoor (passive PoE injector included) | 1 | 686.00 |
| deleyCON 1.5 m CAT 8.1 outdoor cable | 2 | 182.58 |
| DIGITUS Cat 6, 1 m (CCA – not for PoE) | 2 | 20.00 |
| Shelly Outdoor Plug S Gen3 (2-pack) | 2 | 539.99 |
| db-tronic Raspberry Pi 4 1 GB Starter Kit | 1 | 899.99 |
| Lexar 633x microSDXC 64 GB | 1 | 115.00 |

**Not yet bought:** IP65 enclosure with cable glands (for the two injectors), sealed cable feed-through for the sheet-metal wall, wall bracket/short mast for the CPE210, desiccant bags, outdoor-rated extension cable (rubber cable, IP44).

## Network

```
Pi 4 (clubhouse) ──Ethernet── 4G router (TP-Link Archer MR200 v4)
                                   │ WiFi 2.4 GHz, 27 m
                               CPE210 (outside hangar wall, WISP mode)
                                   │ outdoor cable through the wall
                               Injector A ⇄ (LAN–LAN) ⇄ Injector B   [IP65 enclosure, inside]
                                                            │
                                                     EAP110-Outdoor (AP, inside the wall)
                                                            │ WiFi, about 20 m
                                                     4 × Shelly plugs → engine heaters
```

| Device | Mode | Configuration |
| --- | --- | --- |
| 4G router | Unchanged | TP-Link Archer MR200 v4. 2.4 GHz SSID `TP-Link_07AF` (separate `_5G`). LAN1–3 free. Admin: `http://tplinkmodem.net`. |
| CPE210 | AP Client Router (WISP) | Client towards `TP-Link_07AF`. NAT + DHCP on the LAN side. Aim at the clubhouse window. |
| EAP110-Outdoor | AP | Own SSID for the hangar, 2.4 GHz. Gets its address from the CPE. |
| Shelly plugs | WiFi client + MQTT | Connect to the EAP's SSID. MQTT server = the Pi's address on the router's network. DHCP reservation in the CPE. |
| Raspberry Pi 4 | Raspberry Pi OS Lite 64-bit | Ethernet to the router's LAN port. Fixed IP/DHCP reservation in the router. |

**Important:** the plugs sit behind the CPE's NAT. The Pi cannot initiate connections to them; the plugs connect **outbound** to the MQTT broker on the Pi. All control goes through MQTT.

## Software to build

### Components on the Pi
- **Mosquitto** – MQTT broker. No persistence, minimal logging (SD card).
- **Booking service** – polls the MyWeblog API (https://api.myweblog.se/) every 5–10 minutes and computes heating windows.
- **Scheduler** – sends on/off commands to the plugs via MQTT.
- **Web app** – status page (open, embeddable) + control page (login).
- **Tailscale** with Funnel – exposes the web app publicly at `https://<name>.<tailnet>.ts.net`. Tailscale handles TLS/certificates; the app can run HTTP on localhost.
- **log2ram** – minimise SD writes.

Platform/language for the services has not been decided. Rickard is a .NET developer; ASP.NET Core on arm64 works well on 1 GB.

### Schedule logic
- Heating window per booking: `start − 5 h` to `start + 1 h`.
- Merge overlapping windows per aircraft (and windows that lie close together).
- Recompute on every poll (idempotent) so that changed/cancelled bookings are handled.
- Scheduling must be possible to turn off globally (flag controlled from the web app).
- Manual toggling from the web app must work regardless of the schedule.

### Robustness (recommendation)
- Send on-commands with a duration: `Switch.Set` with `toggle_after` (seconds), so that the plug turns itself off even if the Pi or the network goes down.
- Set `auto_off` / `auto_off_delay` in the plug's own configuration as a hard cap (e.g. 8 h).
- Monitor the power: if the plug is on but draws ~0 W → notification (broken heater, not plugged in).

### Shelly Gen3 over MQTT
- The plugs run Shelly's RPC API (Gen2+). Commands are sent as JSON-RPC over MQTT to `<device-id>/rpc`; status is published under `<device-id>/status/...` and `<device-id>/events/rpc`.
- Check the exact topics and payloads against Shelly's API documentation (Gen2+/Gen3) before implementation.
- Relevant methods: `Switch.Set`, `Switch.GetStatus`, `Switch.SetConfig` (auto_off), `Shelly.GetStatus`.

### The website
- flygklubben.nu is built in **Google Sites**. The domain is at Loopia (`ns1/ns2.loopia.se`), DNSSEC enabled – must not be touched.
- The **status page** is embedded via Google Sites "Embed" (iframe). Set `Content-Security-Policy: frame-ancestors` so that Google Sites may frame the page (Google Sites places embeds on its own domains – test which ones are needed).
- The **control page** is opened in a new tab via a link, not in an iframe (third-party cookies are blocked in iframes, especially Safari).
- Login is built in the app: HTTPS (via Funnel), hashed passwords, limiting of login attempts.

## Scheduling: accepted behaviour

Decided with Rickard while designing slice 2 (2026-12-01) and slice 3 (2026-12-03 and 2026-12-04). These are deliberate and not defects.

- **Every primary MyWeblog booking heats, whatever its booking type.** A maintenance booking usually means flying to the workshop. A booking queued behind another (`is_primary: false`) does not heat until it moves up.
- **Only overlapping or touching windows merge.** A gap between two windows is not bridged: the aircraft is not necessarily back in the hangar, and its engine is warm anyway.
- **MyWeblog is fetched every 30 minutes.** A booking made less than 5 h ahead can start heating up to 30 minutes late, and a cancellation can be picked up 30 minutes late. "Fetch now" in admin covers the case right after booking.
- **A failed fetch keeps the last fetched bookings in force, with no age limit.** Losing the heat for a real booking is worse than heating for a cancelled one, and admin shows the error all the time. The bookings are kept in memory only.
- **While the bookings are unknown, `core` only creates jobs.** That is from a `core` start until a fetch has succeeded, which lasts as long as MyWeblog cannot be reached or rejects the key. On a linked plug that follows MyWeblog, the job of a manual booking that is cancelled or moved in that state stays in the plug and fires once, for 6 h at most. Jobs whose start has passed are still deleted, so they do not fill the plug's schedule.
- **The first bookings known after a `core` start are not a change.** The change rule does not run for them. A plug that is on for a booking cancelled meanwhile runs to the end of its timer, and a plug that reads off inside a running window is switched on by the start guard, with its warning in admin.
- **A booking that disappears switches the plug off when no other window covers the moment**, even if a member switched the plug on by hand inside the window. The booking is the reason the plug is on.
- **A block that only shrinks keeps the plug's timer.** When a later overlapping booking is cancelled while an earlier window still runs, the plug heats on to the old end at most.
- **A change that cannot reach the plug is not retried as a command.** A window that should start is started by the guard on regained contact; a window that should end runs on to its `toggle_after`.
- **In a block of overlapping windows, a later window is confirmed by the output being on.** If that window's own job is missing from the plug, the plug switches off at the earlier window's end and the guard does not act. Admin shows "plug schedule out of step – retrying" while the sync fails.
- **A manual switch-on followed within 6 h by a window's job ends 6 h after that job**, so up to 2 h earlier than the manual switch-on alone. No plug is on for more than 8 h from a single command.
- **The widget shows the next booking's time per plug and never a name.** Names and booking types are shown in admin only, are never logged or written to disk, and are not in `/api/status`.

## Installation order (proposal)

1. Flash the Lexar card with Raspberry Pi OS Lite 64-bit. Configure SSH, fixed IP, log2ram. Install Mosquitto and Tailscale.
2. Configure the CPE210 (WISP client towards `TP-Link_07AF`) and the EAP110 (AP) on the bench before mounting.
3. Connect the Shelly plugs to the EAP's SSID, update the firmware, enable MQTT towards the Pi, set `auto_off`.
4. Verify the whole chain on the bench: Pi ⇄ router ⇄ CPE ⇄ EAP ⇄ Shelly.
5. Mount in the hangar: CPE outside, EAP inside, injectors in the enclosure, cable feed-through.
6. Save an image of the Pi's card to the spare card when everything works.
7. Build the booking service, scheduler and web app.
8. Enable Funnel and embed the status page on the club site.

## Open questions

- The MyWeblog API has not been investigated: authentication, format of bookings, how aircraft are identified.
- Link plug ↔ aircraft (four plugs – which aircraft has which?). The number of plugs must be configuration-driven, not hard-coded.
- Choice of language/framework for the services.
- Who should have login to the control page, and how accounts are managed.
- Notification channel on failure (e-mail, push, other).
