# Recorded Shelly traffic (test data)

Traffic from a real Shelly Outdoor Plug S Gen3 (`S3PL-20112EU`, firmware 2.2.0) towards Mosquitto on the Pi, recorded 2026-11-29. The files are test data for the parsing of Shelly messages and for the simulator (tasks 6 and 10 in the plan for slice 1). Read them with `load_fixture("<name>")` from `tests/helpers.py`.

## Format

One line per message, tab-separated:

```
ISO-time<TAB>retain(0/1)<TAB>topic<TAB>payload
```

This is the format from `mosquitto_sub -t '#' -F '%I\t%r\t%t\t%p'`. The retain flag is 1 only for messages that the broker delivers as retained when the subscription starts. Live messages always have 0 (MQTT 3.1.1).

The plug's topic prefix is `shellyflyg1-e4b063000001` and its device id (`src` in RPC replies) is `shellyoutdoorsg3-e4b063000001`. So they differ. The RPC calls were sent with `src: "rec"`, so the replies arrive on `rec/rpc`.

## Masking

The repo is public. The following is replaced in all files:

| Real value | Replaced with |
| --- | --- |
| the plug's MAC (all notations) | `e4b063000001` / `e4:b0:63:00:00:01` |
| the BLE address | `e4:b0:63:00:00:02` |
| IPv6 link-local (derived from the MAC) | `fe80::e6b0:63ff:fe00:1` |
| the WiFi network's name (`ssid`) | `hangar-ssid` |
| the access points' MAC (`bssid`) | `02:00:00:00:00:01`, `02:00:00:00:00:02` |
| the plug's IP (`sta_ip`) | `192.0.2.10` |

## Files

| File | Scenario |
| --- | --- |
| `on_off_events_only.tsv` | On and off from the plug's web interface with `status_ntf` **off**: only `online` and `NotifyStatus` on `<prefix>/events/rpc` (deltas, no `status/switch:0`). |
| `rpc.tsv` | `Shelly.GetStatus`, `Switch.GetConfig`, `Shelly.GetDeviceInfo`, `Switch.Set` on and off, and `Switch.Set` with an invalid id, which gives an `error` frame (`code` -105). |
| `reboot.tsv` | `MQTT.SetConfig` with `status_ntf: true`, followed by `Shelly.Reboot`: `online` `false` (LWT), then `true` and full status per component on `<prefix>/status/...`. |
| `on_off.tsv` | `Switch.Set` on and off via RPC with `status_ntf` on: `status/switch:0` with and without timer fields. |
| `set_on_when_on.tsv` | `Switch.Set` `on:true` twice with 30 s between, with `Shelly.GetStatus` after each, and then off. |
| `timer_expiry.tsv` | `auto_off_delay` temporarily 60 s: switch on, `Shelly.GetStatus`, the plug turns itself off, `Shelly.GetStatus`. `auto_off_delay` was restored to 28800 afterwards. |
| `retained.tsv` | `mosquitto_sub -t '+/online' --retained-only`. |
| `wifi.tsv` | A little over a minute without touching the plug (cut short, see the answers). |

## Answers

- **Is `online` retained?** Yes. `retained.tsv` and the first line of every recording have retain 1. After a restart of `core` it therefore gets `online` immediately for all plugs, even unadopted ones.
- **Does `Switch.Set` with `on:true` restart the timer?** Yes. In `set_on_when_on.tsv`, `timer_started_at` moves from 1795986521.07 to 1795986552.39 on the second call, and `timer_duration` is 28800 again. The confirmation text "Turns off automatically after 8 h" is therefore correct even when the plug is already on.
- **Does the plug publish `status/wifi`?** Yes on connection (`reboot.tsv`). Whether it is also published when RSSI changes has not been investigated. The recording was cut short, because the answer does not affect the design: `core` fetches `wifi.rssi` with `Shelly.GetStatus` every hour and does not subscribe to `status/wifi`.
- **Reply to `Switch.Set`:** `{"was_on": <bool>}` in `result`. An invalid id gives `{"error":{"code":-105,"message":"Argument 'id', value 5 not found!"}}`.
- **Field names and types:** `timer_started_at` and `timer_duration` are floats in `switch:0` (e.g. `1795986552.39` and `28800.00`), and `timer_type` is `"auto_off"`. The fields are missing in `status/switch:0` when the plug is off (`on_off.tsv`), but in `NotifyStatus` on `events/rpc` they come as `null` when the plug is switched off (`on_off_events_only.tsv`). `sys.unixtime` is an integer. `NotifyStatus.params.ts` is a float.
- **`status_ntf`:** must be on for `<prefix>/status/switch:0` to be published. With it off, only deltas arrive on `events/rpc`. The plug in the recording had it off and it was switched on here, which the checklist in `docs/provisionering.md` already requires.
- **ACL trial (1b):** _not done yet_ (requires `sudo` on the Pi, see below).

## ACL trial against the real plug (1b)

Tests that the plug works with the ACL from task 3, above all that it does not reconnect in a loop when the subscription to `shellies/command` is denied. Run on the Pi as `mv`:

```bash
cd /opt/motorvarmare && git fetch origin skiva-1-webbtjanst
git show origin/skiva-1-webbtjanst:provision/files/mosquitto/acl | sudo install -m 600 -o mosquitto -g mosquitto /dev/stdin /etc/mosquitto/acl
echo 'acl_file /etc/mosquitto/acl' | sudo tee -a /etc/mosquitto/conf.d/motorvarmare.conf
sudo systemctl restart mosquitto
sleep 600; journalctl -u mosquitto --since '-11 min' | grep -E 'New client connected|disconnected'
sudo sed -i '/^acl_file /d' /etc/mosquitto/conf.d/motorvarmare.conf && sudo systemctl restart mosquitto
```

Expected: the plug's client id (`shellyflyg1-…`) connects once and is not disconnected again during the 10 minutes. If it reconnects in a loop, the ACL needs read access on `shellies/command`. That is a decision for Rickard.
