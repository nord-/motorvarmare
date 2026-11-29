# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projektet

Bokningsstyrd motorvärmarstyrning för Trollhättans Flygklubbs hangar. En bokning i MyWeblog ska slå på flygplanets motorvärmare 5 h före start och av ca 1 h efter start. Dessutom ska man kunna se status och effekt, toggla manuellt och slå av/på schemat. Allt detta sker via en webbapp som bäddas in på klubbens Google Sites-sida.

`docs/overlamning.md` är källan för hårdvara, nätverk, beslut och motiveringar samt öppna frågor. Läs den innan du föreslår arkitektur eller hårdvaruändringar. Besluten där (Shelly + WiFi/MQTT, ingen Home Assistant, Pi 4 1 GB, Tailscale Funnel) är redan tagna.

Status: under uppstart, ingen kod ännu. Arbetsordning: Pi-provisionering först, därefter applikationen (bokningspollning, schemaläggare, MQTT-styrning, webbapp). Bygg-/testkommandon läggs till här när de finns.

## Arkitektoniska begränsningar som inte syns i koden

- **Pluggarna sitter bakom CPE210:ns NAT.** Pi:n kan inte nå dem. Shelly-pluggarna ansluter utgående till Mosquitto på Pi:n, och all styrning och status går via MQTT (Shelly Gen2+ RPC: `<device-id>/rpc`, `<device-id>/status/...`, `<device-id>/events/rpc`). Föreslå aldrig HTTP-anrop direkt till pluggarna.
- **Fail-safe ligger i pluggen, inte i Pi:n.** På-kommandon skickas med `toggle_after`, och pluggarna har `auto_off` som hårt tak. Ingen kodväg får lämna en plugg på utan tidsgräns.
- **Schemat räknas om idempotent vid varje pollning.** Värmefönster per bokning (`start − 5 h` till `start + 1 h`) slås ihop per flygplan. Avbokningar och ändringar ska hanteras genom omräkning, inte genom att spåra händelser.
- **SD-kort och 1 GB RAM.** Minimera diskskrivningar (log2ram, ingen Mosquitto-persistens) och håll minnesavtrycket litet.
- **Webbexponering via Tailscale Funnel.** Funnel sköter TLS och appen kör HTTP på localhost. Statussidan ramas in av Google Sites, så `Content-Security-Policy: frame-ancestors` måste tillåta Googles inbäddningsdomäner. Styrsidan (inloggning) öppnas i egen flik, aldrig i iframe, eftersom tredjepartscookies blockeras.

## Konventioner

- Repot är **publikt** (github.com/nord-/motorvarmare). WiFi-lösenord, MQTT-inloggning, Tailscale-nycklar, MyWeblog-nycklar och lösenordshashar får aldrig checkas in. De ska ligga i lokala filer som `.gitignore` utesluter.
- Dokumentation och commit-meddelanden skrivs på svenska.
- Radslut är CRLF (`.gitattributes`). Undantag: skript och konfig som körs på Pi:n (`*.sh`, systemd-enheter, `mosquitto.conf`) måste ha LF och behöver egna `eol=lf`-regler i `.gitattributes` när de läggs till.
