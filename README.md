# Motorvärmare

Styrning av motorvärmare för Trollhättans Flygklubbs flygplan. Bokningar i MyWeblog slår på värmen 5 h före start och av ca 1 h efter start. Två Shelly Outdoor Plug S Gen3 styrs via MQTT från en Raspberry Pi 4 i klubbhuset. Status och manuell styrning finns på en webbsida som exponeras via Tailscale Funnel.

## Struktur

- `docs/overlamning.md` – bakgrund, hårdvara, nätverk och beslut från planeringen.
- `docs/provisionering.md` – checklista från flashat kort till driftklar Pi.
- `provision/` – skript och konfigfiler för provisioneringen (`provision.sh`, `set-static-ip.sh`).

## Status

Under uppstart. Provisioneringsskripten är skrivna och testade i CI; verifiering på en riktig Pi återstår. Därefter kommer applikationen.
