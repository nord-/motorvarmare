# Engine heaters

Engine heater control for the aircraft of Trollhättans Flygklubb. Bookings in MyWeblog switch on the heat 5 h before takeoff and switch it off about 1 h after takeoff. Two Shelly Outdoor Plug S Gen3 are controlled via MQTT from a Raspberry Pi 4 in the clubhouse. Status and manual control are available on a web page exposed via Tailscale Funnel.

## Structure

- `docs/overlamning.md` – background, hardware, network and decisions from the planning.
- `docs/provisionering.md` – checklist from a flashed card to a Pi ready for operation.
- `provision/` – scripts and config files for the provisioning (`provision.sh`, `set-static-ip.sh`).

## Status

Starting up. The provisioning scripts are written and tested in CI; verification on a real Pi remains. The application follows after that.
