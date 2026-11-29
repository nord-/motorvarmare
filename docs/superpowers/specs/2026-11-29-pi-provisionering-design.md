# Pi-provisionering – design

Datum: 2026-11-29
Status: godkänd i sektioner, reviderad efter två oberoende granskningar; väntar på granskning av skriven spec

## Bakgrund och mål

Delprojekt 1 av 2 i motorvarmare-repot (delprojekt 2 är applikationen). Se `docs/overlamning.md` för hårdvara, nätverk och tidigare beslut.

Målet är att ta Raspberry Pi 4 (1 GB) från ett nyflashat kort till en driftklar värd för applikationen, på ett sätt som är versionerat och går att återskapa om kortet dör:

- Mosquitto som MQTT-broker för fyra Shelly Outdoor Plug S Gen3 (antalet är konfigurationsstyrt i appen; inget i provisioneringen beror på det).
- Tailscale för fjärradministration (och senare Funnel).
- Grund för appen: tjänsteanvändare, kataloger och konfigfil.
- Låg skrivbelastning på SD-kortet, korrekt klocka och automatiska uppdateringar.

Lyckat resultat: `provision.sh` kan köras på ett nyflashat kort och ger en Pi där alla kontroller i slutsammanfattningen är OK; en andra körning installerar eller ändrar inga konfigfiler och startar inte om några tjänster.

## Beslut som styr designen

| Beslut | Motivering |
| --- | --- |
| Appen skrivs i Python | Förinstallerat på Raspberry Pi OS, ingen korskompilering för arm64, litet avtryck. Språkvalet var öppet i överlämningen. |
| Idempotent `provision.sh` + versionerade konfigfiler | Går att köra om och att återskapa på nytt kort; kräver inga verktyg på Windows-datorn. |
| LF-radslut i hela repot | Allt i repot körs eller läses på Pi:n. Medvetet undantag från Rickards globala CRLF-regel. |
| log2ram från Debians eget paket + journald persistent med tak | Loggen överlever kontrollerade omstarter (inkl. automatisk omstart) med få skrivningar till kortet. Debians paket kräver inget tredjepartsrepo och uppdateras automatiskt. |
| Mosquitto: användarnamn/lösenord, inga anonyma, ingen ACL | Rickards val. Medveten risk: klubbens WiFi-lösenord är känt av medlemmar, så `shelly`-lösenordet kan avlyssnas och kontot kan då skicka kommandon till alla pluggar. Mildras med långa slumpade lösenord och lösenordsskyddade pluggar. |
| Debians konfigfiler lämnas orörda; egna inställningar i drop-in-kataloger | En ändrad conffile gör att unattended-upgrades tyst håller tillbaka paketets uppdateringar. |
| Statisk IP via netplan, sätts på plats i klubben | Netplan är nätverkskonfigurationens källa i aktuellt Raspberry Pi OS. `set-static-ip.sh` testar ändringen och återställer den både i körtid och på disk om den inte bekräftas. |
| Automatiska uppdateringar med omstart kl. 22:00 | Ingen ska behöva bevaka uppdateringar. En vanlig bokningsstart är 07:00 (värme från 02:00); bokningar med värme kl. 22 är ovanliga. |
| Vanlig sshd över Tailscale, inte Tailscale SSH | En enda SSH-väg med en enda behörighetsmodell (nyckel). |

## Utanför scope

- Applikationen (bokningspollning, schemaläggare, webbapp) inklusive Python-venv och systemd-enhet – delprojekt 2.
- Tailscale Funnel och inbäddning på klubbsidan – app-fasen.
- Konfiguration av CPE210 och EAP110-Outdoor samt fysisk montering – manuellt enligt `docs/overlamning.md`.
- Brandvägg, ACL per plugg och TLS på MQTT – bortvalt (se beslutstabellen).

## Utgångsläge

Kortet är redan flashat med Raspberry Pi Imager:

- Raspberry Pi OS Lite 64-bit, baserat på Debian 13 (trixie). Flera val nedan (log2ram-paketet, `/tmp` som tmpfs, OpenSSH 10, netplan) förutsätter den versionen.
- Värdnamn `motorflygklubb-mv`
- Användare `mv`
- SSH påslaget med lösenordsinloggning (byts mot nyckel när Pi:n är uppe)

Imager konfigurerar via cloud-init, vilket påverkar SSH (`/etc/ssh/sshd_config.d/50-cloud-init.conf`) och nätverk (netplan-fil från cloud-init, renderad av NetworkManager).

Under uppsättning hemma kör Pi:n DHCP. Fast IP sätts på plats i klubben.

## Repostruktur

```
provision/
  provision.sh                      # idempotent, körs som root
  set-static-ip.sh                  # körs på plats i klubben
  provision.env.example             # mall för hemligheter
  files/
    mosquitto/motorvarmare.conf     # → /etc/mosquitto/conf.d/
    journald/90-motorvarmare.conf   # → /etc/systemd/journald.conf.d/
    apt/52motorvarmare-upgrades     # → /etc/apt/apt.conf.d/
    ssh/00-motorvarmare.conf        # → /etc/ssh/sshd_config.d/ (installeras bara när villkoren i steg 9 är uppfyllda)
docs/
  provisionering.md                 # checklista från flashat kort till driftklar Pi
.github/workflows/shellcheck.yml    # shellcheck och körbit-kontroll på provision/*.sh
```

- `provision/provision.env` läggs i `.gitignore`.
- Repot har LF-radslut (`* text=auto eol=lf`), så skript och konfig fungerar direkt på Pi:n.
- Skripten checkas in som körbara (`git update-index --chmod=+x provision/*.sh`; filer som läggs till från Windows får annars läge 644). CI kontrollerar körbiten.
- `.gitignore`: .NET-posterna ersätts med Python-poster (`.venv/`, `__pycache__/`).

## Arbetsflöde (checklistan i `docs/provisionering.md`)

1. Logga in: `ssh mv@motorflygklubb-mv.local`
2. Uppdatera, installera git och starta om (alltid – firmwareuppdateringar kräver omstart även när ingen kärna uppdaterats):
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
10. På plats i klubben, inloggad via Tailscale-adressen (100.x – den överlever adressbytet på LAN): `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` och peka om pluggarna på den nya adressen. Ta med micro-HDMI-kabel och tangentbord som reserv – Windows kan inte läsa kortets ext4-partition, så en felaktig nätverkskonfiguration går inte att rätta från Windows-datorn.
11. När allt fungerar: spara en image av kortet på reservkortet. Imagen innehåller hemligheterna och Tailscale-identiteten – förvara reservkortet säkert och starta **aldrig** båda korten samtidigt (nodkonflikt i Tailscale).

Deploy av ny kod framöver: `git pull` som `mv` i `/opt/motorvarmare`; omstart av appen specas i app-fasen.

## `provision.sh` steg för steg

Allmänt:

- `set -euo pipefail`; avbryter vid första fel i steg 1–9.
- Filer installeras med en hjälpfunktion som jämför mot befintlig fil och bara skriver vid skillnad (oförändrad mtime vid omkörning). Den rapporterar om något ändrades, och tjänster laddas om/startas om, och `systemctl daemon-reload` körs, bara då.
- Skriptet kör inga git-kommandon.
- Lösenord skickas aldrig som kommandoradsargument (syns i processlistan); de skrivs till temporära filer med umask 077.

Steg:

1. **Förkontroll.** Avbryt om skriptet inte körs som root. Läs `provision.env` med en egen tolk (inte `source`): rader `NYCKEL=värde`, `#`-kommentarer och tomma rader tillåts, inga citattecken tolkas. Avbryt om filen saknas, inte har mod `600`, inte ägs av `mv` eller root, om ett värde innehåller `\r`, eller om någon obligatorisk nyckel saknas eller är tom.
2. **Paket.** `apt update`; installera `mosquitto`, `mosquitto-clients`, `unattended-upgrades`, `log2ram`, `rsync` (används av log2ram för synk). Ingen full uppgradering – en omkörning ska aldrig dra in ny kärna oväntat.
3. **Tid.** `timedatectl set-timezone Europe/Stockholm` om den skiljer sig. NTP via `systemd-timesyncd`. Aktivera `systemd-time-wait-sync.service`, så att `time-sync.target` betyder synkad klocka – Pi:n saknar batteriklocka och appen (som i app-fasen beställer `After=time-sync.target`) får inte räkna schema på fel tid efter ett strömavbrott.
   - **Medvetet val till app-fasen:** `systemd-time-wait-sync` saknar tidsgräns. Utan internet efter ett strömavbrott startar appen inte alls (och kalendertimers som apt-daily och log2rams dagliga synk väntar). Det är att föredra framför schema på fel tid, men app-fasen ska ta ställning till det.
4. **SD-skonsamhet.**
   - **log2ram** från Debians eget paket (installeras i steg 2): `/var/log` ligger i en RAM-disk som skrivs till kortet en gång per dygn och vid kontrollerad avstängning. Loggen överlever planerade omstarter, inklusive den automatiska kl. 22:00. Vid strömavbrott förloras det som loggats sedan senaste synk (högst ett dygn). Känd kosmetisk bugg i Debians paket: log2rams egen logg roteras inte (Debian #1122989).
   - `/etc/log2ram.conf` lämnas orörd; standardstorleken `SIZE=128M` räcker och kontrolleras i steg 10.
   - Före första omstarten med log2ram: kontrollera att `du -s /var/log` är under RAM-diskens storlek; annars rensa gamla loggar (`journalctl --vacuum-size`) och skriv ut vad som gjorts.
   - log2ram aktiveras först efter omstart – skriptet skriver ut att omstart krävs om log2ram inte är monterad.
   - journald: `/etc/systemd/journald.conf.d/90-motorvarmare.conf` med `Storage=persistent`, `SystemMaxUse=50M` (prefixet sorterar filen efter eventuella drop-ins från paket). Journalen hamnar i `/var/log/journal` inne i RAM-disken och ryms alltid under dess storlek; ett större tak skulle fylla RAM-disken och stoppa loggningen.
   - Alla loggar under `/var/log` (journald, apt, dpkg, unattended-upgrades) hamnar därmed i RAM-disken.
   - `/tmp` är redan tmpfs i Debian 13 – kontrolleras bara (steg 10).
   - Appen sparar själv viktiga händelser i `/var/lib/motorvarmare` – app-fasen.
5. **Mosquitto.**
   - Debians `/etc/mosquitto/mosquitto.conf` lämnas orörd (se beslutstabellen).
   - `/etc/mosquitto/conf.d/motorvarmare.conf` (läses efter Debians fil): `listener 1883` (alla gränssnitt), `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest none` (nollställer Debians fillogg), `log_dest stderr` (till journald), `log_type error`, `log_type warning`, `log_type notice`.
   - `apt install` startar Mosquitto med Debians standardkonfig innan vår fil finns, så en loggfil hinner skapas. När konfigfilen installerats första gången och Mosquitto startats om tas `/var/log/mosquitto/mosquitto.log*` bort.
   - Lösenordsfilen byggs om när konton eller lösenord ändrats, eller när `/etc/mosquitto/passwd` saknas eller har fel ägare eller mod. En sha256 av konton och lösenord sparas i `/var/lib/motorvarmare-provision/mqtt-passwd.sha256` (root, `600`) och jämförs vid varje körning. Ombyggnad: skriv `shelly:<lösenord>` och `motorvarmare:<lösenord>` till en temporär fil i `/etc/mosquitto/` (samma filsystem, så att flytten blir atomisk), kör `mosquitto_passwd -U` på den, sätt ägare `mosquitto:mosquitto` och mod `600`, och flytta på plats som `/etc/mosquitto/passwd`.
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
   - `Unattended-Upgrade::Origins-Pattern`: lägger **till** Raspberry Pi-arkivet (kärna, firmware, RPi-patchade paket). Listan adderas till Debians standard i `50unattended-upgrades`, som inte upprepas. Exakt `origin`/`label` tas fram med `apt-cache policy` under implementationen.
   - `Unattended-Upgrade::Automatic-Reboot "true"`, `Automatic-Reboot-Time "22:00"`. Omstart sker bara när `/run/reboot-required` finns; unattended-upgrades i Debian 13 skapar den via sin kernel-hook (`/etc/kernel/postinst.d/unattended-upgrades`) när en kärna installeras. Det bekräftas vid första kärnuppdateringen.
9. **SSH-härdning.** Om `/etc/ssh/sshd_config.d/00-motorvarmare.conf` redan finns behålls den – villkoren nedan styr bara första installationen, så att lösenordsinloggning aldrig tyst slås på igen när journalen roterats. Annars installeras filen (`PasswordAuthentication no`) bara om alla villkor är uppfyllda:
   - `~mv/.ssh/authorized_keys` finns och varje icke-kommentarrad godkänns av `ssh-keygen -lf`.
   - `journalctl -u ssh.service --grep 'Accepted publickey for mv '` ger minst en träff – du har bevisligen loggat in med nyckel. (Från OpenSSH 9.8 loggar `sshd-session` detta, så sökning på identifieraren `sshd` hittar inget.)

   Filnamnet börjar på `00-` eftersom sshd använder första värdet den hittar och cloud-inits `50-cloud-init.conf` annars vinner. Före `systemctl reload ssh` körs `sshd -t`; misslyckas den tas filen bort igen och skriptet avbryter. Är villkoren inte uppfyllda lämnas lösenordsinloggning på och en varning skrivs ut.
10. **Sammanfattning med kontroller.** Körs utanför `set -e`; varje kontroll ger OK/FEL, FEL följs av en åtgärdstext, och skriptet avslutas med felkod om något är FEL.
    - Mosquitto aktiv och lyssnar på `0.0.0.0:1883`.
    - Publicera och prenumerera med kontot `motorvarmare` fungerar (lösenordet läses från en temporär options-fil, inte `-P`).
    - Anonym anslutning nekas.
    - Mosquitto har ingen öppen fil under `/var/log/mosquitto/` (`/proc/<pid>/fd`).
    - Tailscale inloggat (visar tailnet-namn och adress) och automatisk uppdatering på.
    - log2ram aktiv och `/var/log` monterad från log2ram med storlek 128 MB (FEL med åtgärden "starta om" om omstart efter installation inte gjorts).
    - journald: `/var/log/journal` finns och `systemd-analyze cat-config systemd/journald.conf` visar `Storage=persistent` och `SystemMaxUse=50M` som gällande värden.
    - `/tmp` är tmpfs (åtgärd vid FEL: `systemctl enable --now tmp.mount`).
    - Klockan synkad (`timedatectl show -p NTPSynchronized`) och `systemd-time-wait-sync` aktiverad.
    - Uppdateringar: `apt-config dump` visar Periodic-inställningarna, Raspberry Pi-ursprunget och omstartstiden, och `apt-daily.timer` och `apt-daily-upgrade.timer` är aktiva.
    - SSH: effektivt värde för `passwordauthentication` enligt `sshd -T` (informativt).
    - Skriver ut Pi:ns IP-adress på LAN – den som pluggarna ska använda som MQTT-server.

## `set-static-ip.sh`

Körs på plats i klubben, som root, helst från en SSH-session över Tailscale-adressen: `set-static-ip.sh <ip/prefix> <gateway> [dns]` (DNS standard = gateway).

1. **Validering.** Giltig adress och prefix, och gatewayen ligger i samma subnät.
2. **Förkontroll av nätverksstyrningen.** Läs `netplan get ethernets` och `nmcli -f NAME,DEVICE,FILENAME connection show`. Avbryt med förklaring om `eth0` inte är netplan-styrd (t.ex. en fristående NetworkManager-profil som "Wired connection 1") – då skulle två profiler konkurrera.
3. **Idempotens.** Om `eth0` redan har exakt den begärda adressen i körtid (`ip -4 addr show eth0`) och den stabila filen `/etc/netplan/90-motorvarmare-static.yaml` har samma innehåll som kandidaten görs inget.
4. **Kandidat utanför `/etc/netplan`.** Skriv kandidat-YAML till en temporär fil (mod `600`): `renderer: NetworkManager`, `ethernets.eth0` (samma netdef-id som cloud-init använder) med `dhcp4: false`, adress, `routes: [{to: default, via: <gateway>}]` (inte det avvecklade `gateway4`) och DNS.
5. **Test.** `netplan try --config-file <kandidat> --timeout 300`. Med `--config-file` säkerhetskopierar netplan `/etc/netplan` och återställer både körtid och filer om ändringen inte bekräftas. Bekräftelse sker med ENTER i samma terminal (sessionen över Tailscale-adressen överlever bytet); alternativt `sudo pkill -USR1 -f 'netplan try'` från en ny session.
6. **Efter bekräftelse.** Byt namn på filen som netplan lagt i `/etc/netplan` (den får namnet `<kandidatnamn>.<tidsstämpel>.yaml`) till det stabila namnet `90-motorvarmare-static.yaml`, och kontrollera att `ip -4 addr show eth0` visar den nya adressen och att NetworkManagers genererade profil för `netplan-eth0` har `method=manual`.
7. **Utan bekräftelse eller vid fel.** Skriptet säkerställer självt att ingen kandidatfil ligger kvar i `/etc/netplan`, kör `netplan apply` och avslutar med felkod. Detta skyddar även mot den kända buggen där återställning från DHCP till statisk adress inte fungerar i körtid (Launchpad #2083029).

Checklistan beskriver hur man tar reda på routerns DHCP-pool i MR200:ns admin (adressen måste ligga utanför den) och att verifiera med en omstart efteråt.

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
4. MQTT: på, server `<Pi:ns IP>:1883`, användare `shelly`, lösenord från `provision.env`. `enable_rpc` på, `rpc_ntf` på, `status_ntf` på. `enable_control` lämnas på standardvärdet (på); appen använder RPC.
5. Switch: `initial_state: off` (av efter strömavbrott), `auto_off: true`, `auto_off_delay: 28800` (8 h som hårt tak). Fältnamnen kontrolleras mot Shellys Switch-dokumentation när checklistan skrivs.
6. Notera pluggens device-id (MQTT-klient-id och topic-prefix; används för koppling plugg ↔ flygplan i appen).

**Öppet testfall för app-fasen:** pluggens status visar en enda timer (`timer_type`). Ett `toggle_after` ersätter därför troligen `auto_off`-timern, så att 8 h-taket inte gäller medan en `toggle_after` är aktiv. Det testas innan schemaläggaren byggs och avgör om fail-safe-resonemanget i `CLAUDE.md` behöver justeras.

## Test och verifiering

- **CI:** GitHub Action kör `shellcheck` på `provision/*.sh` och kontrollerar att skripten är körbara, vid push och pull request.
- **På Pi:n:** kör `provision.sh` två gånger efter avslutad installation. Andra körningen ska inte installera eller ändra några konfigfiler eller starta om några tjänster och ska ge OK på alla kontroller.
- **SSH:** efter härdningen ska `sshd -T` visa `passwordauthentication no` och inloggning med lösenord nekas.
- **Statisk IP:** efter `set-static-ip.sh` och en omstart ska Pi:n svara på den nya adressen och via Tailscale.
- **Slutkontroll:** en Shelly-plugg ansluten mot brokern; `mosquitto_sub` med kontot `motorvarmare` (lösenord via options-fil) och `-t '#' -v` visar dess status.
