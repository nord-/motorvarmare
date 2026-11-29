# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projektet

Bokningsstyrd motorvärmarstyrning för Trollhättans Flygklubbs hangar. En bokning i MyWeblog ska slå på flygplanets motorvärmare 5 h före start och av ca 1 h efter start. Dessutom ska man kunna se status och effekt, toggla manuellt och slå av/på schemat. Allt detta sker via en webbapp som bäddas in på klubbens Google Sites-sida.

`docs/overlamning.md` är källan för hårdvara, nätverk, beslut och motiveringar samt öppna frågor. Läs den innan du föreslår arkitektur eller hårdvaruändringar. Besluten där (Shelly + WiFi/MQTT, ingen Home Assistant, Pi 4 1 GB, Tailscale Funnel) är redan tagna.

Appen skrivs i **Python** (beslutat; överlämningen listar språket som öppen fråga). Fyra Shelly-pluggar, men antalet ska vara konfigurationsstyrt.

Status: provisioneringen av Pi:n är klar och körd på riktig hårdvara (`provision/`, checklista i `docs/provisionering.md`). Kvar där: första provet av `set-static-ip.sh` på plats i klubben (overifierat mot riktig netplan/NetworkManager). Nästa steg är applikationen (bokningspollning, schemaläggare, MQTT-styrning, webbapp), som specas och planeras först.

## Bygg och test

- Skripten är Bash (`provision/provision.sh`, `provision/set-static-ip.sh`, bibliotek i `provision/lib/`). Enhetstester med bats ligger i `tests/provision/*.bats`.
- Utvecklingsmaskinen är Windows utan WSL/Docker, så **bats och shellcheck körs i CI** (`.github/workflows/provision-ci.yml`: `shellcheck -x -P SCRIPTDIR`, körbit 100755 på `provision/*.sh`, `bats tests/provision`). Verifiera med `git push` följt av `gh run list` och `gh run watch <id> --exit-status`.
- Skript som körs direkt ska checkas in som körbara: `git update-index --chmod=+x <fil>`.
- Python-appen är inte påbörjad; testkommandon läggs till här när den finns.

## Arkitektoniska begränsningar som inte syns i koden

- **Pluggarna sitter bakom CPE210:ns NAT.** Pi:n kan inte nå dem. Shelly-pluggarna ansluter utgående till Mosquitto på Pi:n, och all styrning och status går via MQTT (Shelly Gen2+ RPC: `<device-id>/rpc`, `<device-id>/status/...`, `<device-id>/events/rpc`). Föreslå aldrig HTTP-anrop direkt till pluggarna.
- **Fail-safe ligger i pluggen, inte i Pi:n.** På-kommandon skickas med `toggle_after`, och pluggarna har `auto_off` som hårt tak. Ingen kodväg får lämna en plugg på utan tidsgräns. Overifierat: `toggle_after` ersätter troligen `auto_off`-timern medan den är aktiv – testa innan schemaläggaren byggs.
- **Schemat räknas om idempotent vid varje pollning.** Värmefönster per bokning (`start − 5 h` till `start + 1 h`) slås ihop per flygplan. Avbokningar och ändringar ska hanteras genom omräkning, inte genom att spåra händelser.
- **SD-kort och 1 GB RAM.** Minimera diskskrivningar (log2ram, ingen Mosquitto-persistens) och håll minnesavtrycket litet.
- **Webbexponering via Tailscale Funnel.** Funnel sköter TLS och appen kör HTTP på localhost. Statussidan ramas in av Google Sites, så `Content-Security-Policy: frame-ancestors` måste tillåta Googles inbäddningsdomäner. Styrsidan (inloggning) öppnas i egen flik, aldrig i iframe, eftersom tredjepartscookies blockeras.

## Konventioner

- Repot är **publikt** (github.com/nord-/motorvarmare). WiFi-lösenord, MQTT-inloggning, Tailscale-nycklar, MyWeblog-nycklar och lösenordshashar får aldrig checkas in. De ska ligga i lokala filer som `.gitignore` utesluter.
- Dokumentation och commit-meddelanden skrivs på svenska.
- Radslut är **LF** i hela repot (`* text=auto eol=lf`), medvetet undantag från den globala CRLF-regeln: allt i repot körs eller läses på Pi:n (Linux), där CRLF bryter skript och ger `\r` i värden. Skriv nya filer med LF och lägg inte till CRLF-regler.
