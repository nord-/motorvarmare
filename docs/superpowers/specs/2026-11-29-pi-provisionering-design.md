# Pi-provisionering – design

Datum: 2026-11-29
Status: godkänd i sektioner, väntar på granskning av skriven spec

## Bakgrund och mål

Delprojekt 1 av 2 i motorvarmare-repot (delprojekt 2 är applikationen). Se `docs/overlamning.md` för hårdvara, nätverk och tidigare beslut.

Målet är att ta Raspberry Pi 4 (1 GB) från ett nyflashat kort till en driftklar värd för applikationen, på ett sätt som är versionerat och går att återskapa om kortet dör:

- Mosquitto som MQTT-broker för fyra Shelly Outdoor Plug S Gen3 (antalet är konfigurationsstyrt i appen, inget i provisioneringen beror på det).
- Tailscale för fjärradministration (och senare Funnel).
- Ramverk för appen: tjänsteanvändare, kataloger, Python-venv, systemd-enhet.
- Låg skrivbelastning på SD-kortet och automatiska säkerhetsuppdateringar.

Lyckat resultat: `provision.sh` kan köras på ett nyflashat kort och ger en Pi där alla kontroller i slutsammanfattningen är OK; en andra körning ändrar inget och ger samma resultat.

## Utanför scope

- Applikationen (bokningspollning, schemaläggare, webbapp) – delprojekt 2.
- Tailscale Funnel och inbäddning på klubbsidan – slås på i app-fasen.
- Konfiguration av CPE210 och EAP110-Outdoor samt fysisk montering – manuellt enligt `docs/overlamning.md`.
- Brandvägg, ACL per plugg i Mosquitto, TLS på MQTT – medvetet bortvalt (LAN-trafik, användarnamn/lösenord räcker).

## Utgångsläge

Kortet är redan flashat med Raspberry Pi Imager:

- Raspberry Pi OS Lite 64-bit
- Värdnamn `motorflygklubb-mv`
- Användare `mv`
- SSH påslaget med lösenordsinloggning (byts mot nyckel när Pi:n är uppe)

Under uppsättning hemma kör Pi:n DHCP. Fast IP sätts på plats i klubben.

## Repostruktur

```
provision/
  provision.sh                      # idempotent, körs som root
  set-static-ip.sh                  # körs på plats i klubben
  provision.env.example             # mall för hemligheter
  files/
    mosquitto/mosquitto.conf        # ersätter /etc/mosquitto/mosquitto.conf
    journald/motorvarmare.conf      # → /etc/systemd/journald.conf.d/
    log2ram/log2ram.conf            # → /etc/log2ram.conf
    apt/52motorvarmare-upgrades     # → /etc/apt/apt.conf.d/
    systemd/motorvarmare.service    # appens tjänst
docs/
  provisionering.md                 # checklista från flashat kort till driftklar Pi
.github/workflows/shellcheck.yml    # shellcheck på provision/*.sh
```

`provision/provision.env` läggs i `.gitignore`. `.gitattributes` kompletteras med `eol=lf` för `*.sh`, `*.service` och allt under `provision/files/`, eftersom de körs eller läses på Linux (CRLF bryter bash och kan bryta konfigtolkning).

## Arbetsflöde (checklistan i `docs/provisionering.md`)

1. Logga in: `ssh mv@motorflygklubb-mv.local`
2. Uppdatera och installera git:
   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo apt install -y git
   sudo reboot   # om uppgraderingen tog in ny kärna/firmware
   ```
3. Klona repot till `/opt` (tjänsteanvändaren kan inte läsa `/home/mv`, som har mod `0700`):
   ```bash
   sudo git clone https://github.com/nord-/motorvarmare /opt/motorvarmare
   sudo chown -R mv: /opt/motorvarmare
   ```
4. `cp provision/provision.env.example provision/provision.env` och fyll i lösenorden.
5. `sudo ./provision/provision.sh`
6. Logga in i Tailscale via länken som skriptet skriver ut. Starta om Pi:n om skriptet säger att log2ram kräver det, och kör skriptet igen.
7. Lägg in din publika SSH-nyckel i `~mv/.ssh/authorized_keys` och kör skriptet igen – då stängs lösenordsinloggning av.
8. Anslut en Shelly-plugg mot brokern och verifiera med `mosquitto_sub` (se avsnittet om Shelly nedan).
9. På plats i klubben: `sudo ./provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` och peka om pluggarna på den nya adressen.
10. När allt fungerar: spara en image av kortet på reservkortet.

Deploy av ny kod framöver: `git pull` i `/opt/motorvarmare` och, när appen finns, `sudo systemctl restart motorvarmare`.

## `provision.sh` steg för steg

Varje steg kontrollerar om det redan är gjort, så att skriptet kan köras om. Skriptet kör med `set -euo pipefail` och avbryter vid första fel.

1. **Förkontroll.** Avbryt om skriptet inte körs som root, om `provision.env` saknas eller om något värde i den är tomt.
2. **Paket.** `apt update`; installera `mosquitto`, `mosquitto-clients`, `python3-venv`, `unattended-upgrades`. Ingen full uppgradering – en omkörning ska aldrig dra in ny kärna oväntat.
3. **Tidszon.** `timedatectl set-timezone Europe/Stockholm`. NTP via `systemd-timesyncd` (redan på).
4. **SD-skonsamhet.**
   - **log2ram** (enligt `docs/overlamning.md`): `/var/log` ligger i en RAM-disk som skrivs till kortet en gång per dygn och vid kontrollerad avstängning. Loggen överlever därmed planerade omstarter, inklusive den automatiska kl. 22:00. Vid strömavbrott förloras det som loggats sedan senaste synk (högst ett dygn).
   - Installeras från utvecklarens apt-repo (`packages.azlux.fr`) med signeringsnyckel i `/usr/share/keyrings/`, om paketet saknas. Planen ska verifiera att repot har en svit för Raspberry Pi OS aktuella Debian-version; annars används projektets installationsskript från GitHub på en fast version.
   - `/etc/log2ram.conf`: `SIZE=128M` (standard). log2ram aktiveras först efter omstart – skriptet skriver ut att en omstart krävs om log2ram just installerades.
   - journald: `Storage=persistent`, `SystemMaxUse=50M`, så att journalen hamnar i `/var/log/journal` (inne i log2rams RAM-disk) och alltid ryms under RAM-diskens storlek. Ett för stort tak skulle fylla RAM-disken och stoppa loggningen.
   - `/tmp` som tmpfs (`systemctl enable tmp.mount` om den inte redan är aktiv).
   - Mosquitto och appen loggar till journald; inga egna loggfiler.
   - Appen sparar själv viktiga händelser (påslag/avslag och av vem, misslyckade kommandon, varningar om 0 W) i `/var/lib/motorvarmare`; det är en app-fråga och ingår inte här.
5. **Mosquitto.**
   - Ersätt hela `/etc/mosquitto/mosquitto.conf` med repots version. En fil i `conf.d/` räcker inte, eftersom Debians standardfil sätter persistens och filloggning.
   - Innehåll: `listener 1883` (alla gränssnitt), `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest stderr`, `log_type error`, `log_type warning`, `log_type notice`.
   - Lösenordsfilen byggs om från `provision.env` vid varje körning med `mosquitto_passwd -b`, konton `shelly` och `motorvarmare`; ägare `root:mosquitto`, mod `640`.
   - Starta om Mosquitto bara om konfig eller lösenordsfil har ändrats.
6. **Tailscale.** Installera från Tailscales officiella apt-repo om det saknas. Om noden inte är inloggad: kör `tailscale up --ssh` (skriver ut inloggningslänk). Funnel rörs inte.
7. **Appens ramverk.**
   - Systemanvändare `motorvarmare` (ingen inloggning, inget hem).
   - Venv i `/opt/motorvarmare/.venv` (läggs i `.gitignore`); om `requirements.txt` finns i repot installeras den.
   - `/etc/motorvarmare/motorvarmare.env` med `MQTT_HOST=127.0.0.1`, `MQTT_USER=motorvarmare`, `MQTT_PASSWORD=<från provision.env>`; ägare `root:motorvarmare`, mod `640`.
   - Tillstånd i `/var/lib/motorvarmare` via `StateDirectory=` i systemd-enheten.
   - Installera `motorvarmare.service`. Aktivera och starta den bara om appens startpunkt finns i repot; annars skriv att den väntar på app-fasen.
8. **Automatiska uppdateringar.** `unattended-upgrades` med standardursprung (Debians säkerhetsuppdateringar), `Automatic-Reboot "true"`, `Automatic-Reboot-Time "22:00"`. Omstart sker bara när en uppdatering kräver det. 22:00 är valt eftersom en vanlig bokningsstart är 07:00 (värme från 02:00) och bokningar som kräver värme kl. 22 är ovanliga; pågående värme fortsätter ändå via `toggle_after` under omstarten.
9. **SSH-härdning.** Om `~mv/.ssh/authorized_keys` finns och inte är tom: lägg `PasswordAuthentication no` i `/etc/ssh/sshd_config.d/motorvarmare.conf` och ladda om sshd. Annars lämna lösenordsinloggning på och skriv en varning.
10. **Sammanfattning med kontroller** (OK/FEL per rad, skriptet avslutas med felkod om något är FEL):
    - Mosquitto aktiv och lyssnar på `0.0.0.0:1883`.
    - Publicera och prenumerera med kontot `motorvarmare` fungerar.
    - Anonym anslutning nekas.
    - Tailscale inloggat (visar tailnet-namn och adress).
    - log2ram aktiv och `/var/log` monterad i RAM (FEL om omstart efter installation inte gjorts).
    - journald skriver till `/var/log/journal` med tak 50 MB.
    - unattended-upgrades aktiv.
    - Lösenordsinloggning med SSH: av/på (informativt).
    - Skriver ut Pi:ns IP-adress på LAN – den som pluggarna ska använda som MQTT-server.

## `set-static-ip.sh`

Körs på plats i klubben, som root: `set-static-ip.sh <ip/prefix> <gateway> [dns]` (DNS standard = gateway).

- Hittar NetworkManager-anslutningen för `eth0` och sätter `ipv4.method manual` med angiven adress, gateway och DNS via `nmcli`, och aktiverar om anslutningen.
- Adressen måste ligga utanför routerns DHCP-pool – checklistan beskriver hur man tar reda på poolen i MR200:ns admin.
- Är idempotent: om anslutningen redan har exakt dessa värden görs inget.
- Varnar att SSH-sessionen kan brytas om den gick över den gamla adressen.

## `provision.env.example`

```
MQTT_SHELLY_PASSWORD=
MQTT_APP_PASSWORD=
```

MyWeblog-nyckel och inloggning till styrsidan läggs till i app-fasen.

## Shelly-pluggarna (manuell checklista i `docs/provisionering.md`)

Per plugg, via pluggens webbgränssnitt:

1. Anslut till WiFi (hemma: hemmanätet; i klubben: EAP110:s SSID).
2. Uppdatera firmware.
3. MQTT: på, server `<Pi:ns IP>:1883`, användare `shelly`, lösenord från `provision.env`. Slå på RPC över MQTT och statusnotiser.
4. Sätt `auto_off` med `auto_off_delay` = 8 h som hårt tak.
5. Notera pluggens device-id (används för koppling plugg ↔ flygplan i appen).

## Test och verifiering

- **CI:** GitHub Action kör `shellcheck` på `provision/*.sh` vid push och pull request.
- **På Pi:n:** kör `provision.sh` två gånger. Andra körningen ska inte starta om något och ska ge OK på alla kontroller (bevis för idempotens).
- **Slutkontroll:** en Shelly-plugg ansluten mot brokern; `mosquitto_sub -u motorvarmare -P … -t '#' -v` visar dess status.
