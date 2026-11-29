# Pi-provisionering – design

Datum: 2026-11-29
Status: godkänd i sektioner, reviderad efter oberoende granskning; väntar på granskning av skriven spec

## Bakgrund och mål

Delprojekt 1 av 2 i motorvarmare-repot (delprojekt 2 är applikationen). Se `docs/overlamning.md` för hårdvara, nätverk och tidigare beslut.

Målet är att ta Raspberry Pi 4 (1 GB) från ett nyflashat kort till en driftklar värd för applikationen, på ett sätt som är versionerat och går att återskapa om kortet dör:

- Mosquitto som MQTT-broker för fyra Shelly Outdoor Plug S Gen3 (antalet är konfigurationsstyrt i appen; inget i provisioneringen beror på det).
- Tailscale för fjärradministration (och senare Funnel).
- Grund för appen: tjänsteanvändare, kataloger och konfigfil.
- Låg skrivbelastning på SD-kortet, korrekt klocka och automatiska uppdateringar.

Lyckat resultat: `provision.sh` kan köras på ett nyflashat kort och ger en Pi där alla kontroller i slutsammanfattningen är OK; en andra körning skriver inga filer och startar inte om några tjänster.

## Beslut som styr designen

| Beslut | Motivering |
| --- | --- |
| Appen skrivs i Python | Förinstallerat på Raspberry Pi OS, ingen korskompilering för arm64, litet avtryck. Språkvalet var öppet i överlämningen. |
| Idempotent `provision.sh` + versionerade konfigfiler | Går att köra om och att återskapa på nytt kort; kräver inga verktyg på Windows-datorn. |
| log2ram + journald persistent med tak | Loggen överlever kontrollerade omstarter (inkl. automatisk omstart) med få skrivningar till kortet. |
| Mosquitto: användarnamn/lösenord, inga anonyma, ingen ACL | Rickards val. Medveten risk: klubbens WiFi-lösenord är känt av medlemmar, så `shelly`-lösenordet kan avlyssnas och kontot kan då skicka kommandon till alla pluggar. Mildras med långa slumpade lösenord och lösenordsskyddade pluggar. |
| Statisk IP via netplan, sätts på plats i klubben | Netplan är nätverkskonfigurationens källa i aktuellt Raspberry Pi OS; `netplan try` återställer automatiskt vid fel så att Pi:n inte låses ute. |
| Automatiska uppdateringar med omstart kl. 22:00 | Ingen ska behöva bevaka uppdateringar. En vanlig bokningsstart är 07:00 (värme från 02:00); bokningar med värme kl. 22 är ovanliga. |
| Vanlig sshd över Tailscale, inte Tailscale SSH | En enda SSH-väg med en enda behörighetsmodell (nyckel). |

## Utanför scope

- Applikationen (bokningspollning, schemaläggare, webbapp) inklusive Python-venv och systemd-enhet – delprojekt 2.
- Tailscale Funnel och inbäddning på klubbsidan – app-fasen.
- Konfiguration av CPE210 och EAP110-Outdoor samt fysisk montering – manuellt enligt `docs/overlamning.md`.
- Brandvägg, ACL per plugg och TLS på MQTT – bortvalt (se beslutstabellen).

## Utgångsläge

Kortet är redan flashat med Raspberry Pi Imager:

- Raspberry Pi OS Lite 64-bit
- Värdnamn `motorflygklubb-mv`
- Användare `mv`
- SSH påslaget med lösenordsinloggning (byts mot nyckel när Pi:n är uppe)

Imager konfigurerar via cloud-init, vilket påverkar SSH (`/etc/ssh/sshd_config.d/50-cloud-init.conf`) och nätverk (netplan).

Under uppsättning hemma kör Pi:n DHCP. Fast IP sätts på plats i klubben.

## Repostruktur

```
provision/
  provision.sh                      # idempotent, körs som root
  set-static-ip.sh                  # körs på plats i klubben
  provision.env.example             # mall för hemligheter
  files/
    mosquitto/motorvarmare.conf     # → /etc/mosquitto/conf.d/
    journald/motorvarmare.conf      # → /etc/systemd/journald.conf.d/
    log2ram/log2ram.conf            # → /etc/log2ram.conf
    apt/52motorvarmare-upgrades     # → /etc/apt/apt.conf.d/
    ssh/00-motorvarmare.conf        # → /etc/ssh/sshd_config.d/ (installeras bara när villkoren i steg 9 är uppfyllda)
docs/
  provisionering.md                 # checklista från flashat kort till driftklar Pi
.github/workflows/shellcheck.yml    # shellcheck på provision/*.sh
```

- `provision/provision.env` läggs i `.gitignore`.
- `.gitattributes` kompletteras med `provision/** text eol=lf`. Repots `eol=crlf` tvingar annars CRLF även vid utcheckning på Linux, vilket bryter bash och ger lösenord med avslutande `\r`. Appens katalog får samma regel i app-fasen.
- `.gitignore`: .NET-posterna ersätts med Python-poster (`.venv/`, `__pycache__/`).

## Arbetsflöde (checklistan i `docs/provisionering.md`)

1. Logga in: `ssh mv@motorflygklubb-mv.local`
2. Uppdatera, installera git och starta om (alltid – RPi-kärnpaketen signalerar inte pålitligt att omstart krävs):
   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo apt install -y git
   sudo reboot
   ```
3. Klona repot som `mv` till en förskapad katalog i `/opt`:
   ```bash
   sudo install -d -o mv -g mv /opt/motorvarmare
   git clone https://github.com/nord-/motorvarmare /opt/motorvarmare
   ```
4. Skapa hemligheterna:
   ```bash
   cd /opt/motorvarmare/provision
   install -m 600 provision.env.example provision.env
   openssl rand -hex 24   # kör en gång per lösenord och klistra in
   ```
   Spara innehållet i `provision.env` i en lösenordshanterare – utan det måste alla pluggar konfigureras om om kortet dör.
5. `sudo /opt/motorvarmare/provision/provision.sh`. Första körningen väntar vid Tailscale-inloggningen: öppna länken som skrivs ut och logga in, så fortsätter skriptet.
6. I Tailscales adminkonsol: stäng av nyckelns utgångsdatum ("Disable key expiry") för noden, annars tappas fjärråtkomsten efter 180 dagar.
7. Starta om (log2ram aktiveras vid omstart) och kör `sudo /opt/motorvarmare/provision/provision.sh` igen.
8. Lägg in din publika SSH-nyckel i `~mv/.ssh/authorized_keys`, logga in en gång med nyckeln och kör skriptet igen – då stängs lösenordsinloggning av (se steg 9 nedan).
9. Konfigurera Shelly-pluggarna (avsnittet nedan) och verifiera med `mosquitto_sub`.
10. På plats i klubben: `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` och peka om pluggarna på den nya adressen.
11. När allt fungerar: spara en image av kortet på reservkortet. Imagen innehåller hemligheterna och Tailscale-identiteten – förvara reservkortet säkert och starta **aldrig** båda korten samtidigt (nodkonflikt i Tailscale).

Deploy av ny kod framöver: `git pull` som `mv` i `/opt/motorvarmare`; omstart av appen specas i app-fasen.

## `provision.sh` steg för steg

Allmänt:

- `set -euo pipefail`; avbryter vid första fel i steg 1–9.
- Filer installeras med en hjälpfunktion som jämför mot befintlig fil och bara skriver vid skillnad (oförändrad mtime vid omkörning). Den rapporterar om något ändrades, och tjänster laddas om/startas om, och `systemctl daemon-reload` körs, bara då.
- Skriptet kör inga git-kommandon.

Steg:

1. **Förkontroll.** Avbryt om skriptet inte körs som root. Läs `provision.env` med en egen tolk (inte `source`): rader `NYCKEL=värde`, `#`-kommentarer och tomma rader tillåts, inga citattecken tolkas. Avbryt om filen saknas, inte har mod `600`, inte ägs av `mv` eller root, om ett värde innehåller `\r`, eller om någon obligatorisk nyckel saknas eller är tom.
2. **Paket.** `apt update`; installera `mosquitto`, `mosquitto-clients`, `unattended-upgrades`. Ingen full uppgradering – en omkörning ska aldrig dra in ny kärna oväntat.
3. **Tid.** `timedatectl set-timezone Europe/Stockholm` om den skiljer sig. NTP via `systemd-timesyncd`. Aktivera `systemd-time-wait-sync.service`, så att `time-sync.target` betyder synkad klocka – Pi:n saknar batteriklocka och appen (som i app-fasen beställer `After=time-sync.target`) får inte räkna schema på fel tid efter ett strömavbrott.
4. **SD-skonsamhet.**
   - **log2ram** (enligt `docs/overlamning.md`): `/var/log` ligger i en RAM-disk som skrivs till kortet en gång per dygn och vid kontrollerad avstängning. Loggen överlever planerade omstarter, inklusive den automatiska kl. 22:00. Vid strömavbrott förloras det som loggats sedan senaste synk (högst ett dygn).
   - Installeras från utvecklarens apt-repo (`packages.azlux.fr`) med signeringsnyckel i `/usr/share/keyrings/`, om paketet saknas. Planen ska verifiera att repot har en svit för aktuell Debian-version; annars används projektets installationsskript från GitHub på en fast version.
   - `/etc/log2ram.conf`: `SIZE=128M`. log2ram aktiveras först efter omstart – skriptet skriver ut att omstart krävs om log2ram inte är monterad.
   - journald: `Storage=persistent`, `SystemMaxUse=50M`. Journalen hamnar i `/var/log/journal` inne i RAM-disken och ryms alltid under dess storlek; ett större tak skulle fylla RAM-disken och stoppa loggningen.
   - Alla loggar under `/var/log` (journald, apt, dpkg, unattended-upgrades) hamnar därmed i RAM-disken.
   - `/tmp` är redan tmpfs i Debian 13 – kontrolleras bara (steg 10).
   - Appen sparar själv viktiga händelser i `/var/lib/motorvarmare` – app-fasen.
5. **Mosquitto.**
   - Debians `/etc/mosquitto/mosquitto.conf` lämnas orörd. Att ändra den gör den till en modifierad conffile, och unattended-upgrades håller då tyst tillbaka uppdateringar av Mosquitto som ändrar standardfilen.
   - `/etc/mosquitto/conf.d/motorvarmare.conf` (läses efter Debians fil): `listener 1883` (alla gränssnitt), `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest none` (nollställer Debians fillogg), `log_dest stderr` (till journald), `log_type error`, `log_type warning`, `log_type notice`.
   - Lösenordsfilen byggs om bara när konton eller lösenord ändrats. En sha256 av konton och lösenord sparas i `/var/lib/motorvarmare-provision/mqtt-passwd.sha256` (root, `600`) och jämförs vid varje körning. Ombyggnad: skriv `shelly:<lösenord>` och `motorvarmare:<lösenord>` till en temporär fil (umask 077), kör `mosquitto_passwd -U` på den (inga lösenord i processlistan) och flytta på plats som `/etc/mosquitto/passwd`, ägare `mosquitto:mosquitto`, mod `600`.
   - `systemctl reload mosquitto` om lösenordsfilen ändrats; `systemctl restart mosquitto` om konfigfilen ändrats.
6. **Tailscale.**
   - Installera från Tailscales officiella apt-repo om det saknas.
   - Om noden inte är inloggad: `tailscale up` (väntar tills inloggningen via länken är klar). Ingen `--ssh`.
   - `tailscale set --auto-update`, eftersom Tailscale-repot inte omfattas av unattended-upgrades och noden senare exponeras via Funnel.
   - Funnel rörs inte.
7. **Grund för appen.**
   - Systemanvändare `motorvarmare` (ingen inloggning, inget hem).
   - `/etc/motorvarmare/motorvarmare.env` med `MQTT_HOST=127.0.0.1`, `MQTT_USER=motorvarmare`, `MQTT_PASSWORD=<från provision.env>`; ägare `root:root`, mod `600` (läses av systemd som `EnvironmentFile` innan privilegier sänks).
   - Venv, `requirements.txt`, systemd-enhet och `StateDirectory=/var/lib/motorvarmare` – app-fasen.
8. **Automatiska uppdateringar.** `/etc/apt/apt.conf.d/52motorvarmare-upgrades`:
   - `APT::Periodic::Update-Package-Lists "1"` och `APT::Periodic::Unattended-Upgrade "1"` (explicit, oberoende av paketets standard).
   - `Unattended-Upgrade::Origins-Pattern`: Debians standard (punktutgåvor och säkerhet) plus Raspberry Pi-arkivet (kärna, firmware, RPi-patchade paket). Exakt `origin`/`label` tas fram med `apt-cache policy` under implementationen.
   - `Unattended-Upgrade::Automatic-Reboot "true"`, `Automatic-Reboot-Time "22:00"`. Omstart sker bara när `/run/reboot-required` finns. Om det visar sig att RPi-kärnpaketen inte skapar den filen (testas vid första kärnuppdatering) läggs en dpkg-hook till som gör det när kärnan uppdaterats.
9. **SSH-härdning.** Installera `/etc/ssh/sshd_config.d/00-motorvarmare.conf` med `PasswordAuthentication no` och `KbdInteractiveAuthentication no` bara om alla villkor är uppfyllda:
   - `~mv/.ssh/authorized_keys` finns och varje icke-kommentarrad godkänns av `ssh-keygen -lf`.
   - Journalen innehåller minst en `Accepted publickey for mv` – du har bevisligen loggat in med nyckel.

   Filnamnet börjar på `00-` eftersom sshd använder första värdet den hittar och cloud-inits `50-cloud-init.conf` annars vinner. Före omladdning körs `sshd -t`; misslyckas den tas filen bort igen och skriptet avbryter. Är villkoren inte uppfyllda lämnas lösenordsinloggning på och en varning skrivs ut.
10. **Sammanfattning med kontroller.** Körs utanför `set -e`; varje kontroll ger OK/FEL och skriptet avslutas med felkod om något är FEL.
    - Mosquitto aktiv och lyssnar på `0.0.0.0:1883`.
    - Publicera och prenumerera med kontot `motorvarmare` fungerar.
    - Anonym anslutning nekas.
    - Inga loggfiler i `/var/log/mosquitto/`.
    - Tailscale inloggat (visar tailnet-namn och adress) och automatisk uppdatering på.
    - log2ram aktiv och `/var/log` monterad från log2ram (FEL med texten "starta om" om omstart efter installation inte gjorts).
    - journald: `/var/log/journal` finns och taket är 50 MB.
    - `/tmp` är tmpfs.
    - Klockan synkad (`timedatectl show -p NTPSynchronized`) och `systemd-time-wait-sync` aktiverad.
    - Uppdateringar: `apt-config dump` visar Periodic-inställningarna och ursprungen, `apt-daily.timer` och `apt-daily-upgrade.timer` är aktiva och `unattended-upgrade --dry-run` går igenom.
    - SSH: effektivt värde för `passwordauthentication` enligt `sshd -T` (informativt).
    - Skriver ut Pi:ns IP-adress på LAN – den som pluggarna ska använda som MQTT-server.

## `set-static-ip.sh`

Körs på plats i klubben, som root: `set-static-ip.sh <ip/prefix> <gateway> [dns]` (DNS standard = gateway).

- Validerar argumenten: giltig adress och prefix, och gatewayen ligger i samma subnät.
- Skriver `/etc/netplan/90-motorvarmare-static.yaml` för `eth0` (adress, gateway, DNS, `dhcp4: false`), mod `600`.
- Kör `netplan try`: konfigurationen tillämpas och återställs automatiskt om den inte bekräftas inom tidsgränsen. Bekräftelsen görs från en ny SSH-session mot den nya adressen – fungerar den är nätverket rätt.
- Idempotent: finns filen redan med exakt samma innehåll görs inget.
- Checklistan beskriver hur man tar reda på routerns DHCP-pool i MR200:ns admin (adressen måste ligga utanför den) och att verifiera efter en omstart.

## `provision.env.example`

```
# Generera varje lösenord med: openssl rand -hex 24
MQTT_SHELLY_PASSWORD=
MQTT_APP_PASSWORD=
```

MyWeblog-nyckel och inloggning till styrsidan läggs till i app-fasen.

## Shelly-pluggarna (manuell checklista i `docs/provisionering.md`)

Per plugg, via pluggens webbgränssnitt:

1. Anslut till WiFi (hemma: hemmanätet; i klubben: EAP110:s SSID).
2. Uppdatera firmware.
3. Sätt lösenord på pluggens webbgränssnitt. Stäng av pluggens egen AP, Bluetooth (BLE) och Shelly Cloud.
4. MQTT: på, server `<Pi:ns IP>:1883`, användare `shelly`, lösenord från `provision.env`. `enable_rpc` på, `rpc_ntf` på, `status_ntf` på, `enable_control` av (den äldre kommandokanalen behövs inte).
5. Switch: `initial_state: off` (av efter strömavbrott), `auto_off: true`, `auto_off_delay: 28800` (8 h som hårt tak).
6. Notera pluggens device-id (MQTT-klient-id och topic-prefix; används för koppling plugg ↔ flygplan i appen).

**Öppet testfall för app-fasen:** pluggens status visar en enda timer (`timer_type`). Ett `toggle_after` ersätter därför troligen `auto_off`-timern, så att 8 h-taket inte gäller medan en `toggle_after` är aktiv. Det testas innan schemaläggaren byggs och avgör om fail-safe-resonemanget i `CLAUDE.md` behöver justeras.

## Test och verifiering

- **CI:** GitHub Action kör `shellcheck` på `provision/*.sh` vid push och pull request.
- **På Pi:n:** kör `provision.sh` två gånger efter avslutad installation. Andra körningen ska inte skriva några filer eller starta om några tjänster och ska ge OK på alla kontroller.
- **SSH:** efter härdningen ska `sshd -T` visa `passwordauthentication no` och inloggning med lösenord nekas.
- **Slutkontroll:** en Shelly-plugg ansluten mot brokern; `mosquitto_sub -u motorvarmare -P … -t '#' -v` visar dess status.
