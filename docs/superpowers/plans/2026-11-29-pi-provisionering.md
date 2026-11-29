# Pi-provisionering – implementationsplan

> **För agenter:** OBLIGATORISK UNDERSKILL: använd superpowers:subagent-driven-development (rekommenderas) eller superpowers:executing-plans för att genomföra planen uppgift för uppgift. Stegen använder kryssrutor (`- [ ]`) för uppföljning.

**Mål:** Versionerade, idempotenta skript och konfigfiler som tar Raspberry Pi:n från flashat kort till driftklar värd (Mosquitto, Tailscale, log2ram, automatiska uppdateringar, SSH-härdning, statisk IP), plus en checklista för människan.

**Arkitektur:** Bash. Rena funktioner ligger i `provision/lib/*.sh` och enhetstestas med bats i GitHub Actions (Ubuntu). `provision.sh` består av en funktion per steg i specen och en `main` som bara körs när skriptet inte sourcas. Det som kräver en riktig Pi verifieras i sista uppgiften tillsammans med Rickard.

**Teknik:** bash 5, bats-core 1.11, shellcheck, GitHub Actions (`ubuntu-latest`). På Pi:n: Raspberry Pi OS Lite 64-bit (Debian 13 trixie), Mosquitto 2, Tailscale, log2ram (Debians paket), netplan + NetworkManager, unattended-upgrades.

**Spec:** `docs/superpowers/specs/2026-11-29-pi-provisionering-design.md`. Läs den. Planen upprepar inte motiveringar.

## Globala krav

- LF-radslut i alla filer (`* text=auto eol=lf` finns redan). Skriv aldrig CRLF.
- Alla skript börjar med `#!/usr/bin/env bash` och `set -euo pipefail`, och checkas in som körbara: `git update-index --chmod=+x <fil>`.
- Allt ska klara `shellcheck` utan anmärkningar.
- Inga lösenord som kommandoradsargument. Temporära filer med hemligheter skapas med `umask 077`.
- Debians conffiles (`/etc/mosquitto/mosquitto.conf`, `/etc/log2ram.conf`, `/etc/systemd/journald.conf`, `/etc/ssh/sshd_config`) får aldrig ändras. Bara drop-ins används.
- Konfigfiler skrivs bara vid ändrat innehåll. Tjänster laddas om eller startas om bara när något ändrats.
- Utskrifter och kommentarer skrivs på svenska. Commit-meddelanden skrivs på svenska utan AI-attribution.
- Arbetet sker på branchen `pi-provisionering`.
- Lokalt finns varken WSL eller Docker, så bats-testerna körs i CI. Verifieringssteget är `git push` följt av `gh run watch --exit-status`. Varje steg med "pusha" föregås av en commit av de ändrade filerna. Det röda steget committas med `Test: …` först i meddelandet.

## Granskningsfokus

1. **`provision.env` med värden som innehåller `=`, `$`, mellanslag eller `#`.** Värdet ska läsas bokstavligt, och allt efter första `=` hör till värdet. Test finns i uppgift 1.
2. **`authorized_keys` med en giltig och en trasig rad.** Ingen härdning ska ske, och skriptet ska skriva en varning. Test finns i uppgift 6.
3. **`set-static-ip.sh` med en gateway utanför subnätet eller ett prefix över 32.** Skriptet ska avvisa argumenten innan något ändras. Test finns i uppgift 2.
4. **Omkörning efter avbrott**, till exempel Ctrl-C vid Tailscale-inloggningen eller nätfel under `apt`. Nästa körning ska fortsätta utan fel. Det verifieras i uppgift 9.
5. **Sammanfattningen före omstarten för log2ram.** Den ska visa FEL med åtgärden "starta om" och inte krascha. Det verifieras i uppgift 9.

---

## Filstruktur

| Fil | Ansvar |
| --- | --- |
| `provision/lib/common.sh` | loggning, `die`, inläsning av env-fil, installera-om-ändrad, kontrollramverk för sammanfattningen |
| `provision/lib/netplan.sh` | IPv4/CIDR-validering, subnätskontroll, rendering av netplan-YAML |
| `provision/lib/ssh.sh` | validering av `authorized_keys` |
| `provision/provision.sh` | stegfunktioner `step_*` och `main` |
| `provision/set-static-ip.sh` | statisk IP (och `--remove` för att gå tillbaka till DHCP) |
| `provision/provision.env.example` | mall |
| `provision/files/…` | konfigfiler enligt specens repostruktur |
| `tests/provision/*.bats` | enhetstester för `lib/` |
| `.github/workflows/provision-ci.yml` | shellcheck, kontroll av körbit, bats |
| `docs/provisionering.md` | checklista för människan |

`provision.sh` och `set-static-ip.sh` sourcar biblioteken med `source "$(dirname "$(readlink -f "$0")")/lib/common.sh"`.

---

### Uppgift 1: Grundbibliotek, CI och gitignore

**Filer:**
- Skapa: `provision/lib/common.sh`, `tests/provision/common.bats`, `.github/workflows/provision-ci.yml`
- Ändra: `.gitignore`. Byt .NET-blocket mot `.venv/` och `__pycache__/`, och lägg till `provision/provision.env`.

**Gränssnitt (produceras):**
- `log_info MSG`, `log_warn MSG`: skriver till stderr med prefixet `[info]` respektive `[varning]`.
- `die MSG`: skriver `[fel] MSG` och avslutar med kod 1.
- `load_env FILE KEY...`: fyller den globala assoc-arrayen `ENV` (måste vara deklarerad med `declare -gA ENV`) och anropar `die` om:
  - filen saknas
  - `stat -c %a` inte är `600`
  - ägaren (`stat -c %U`) inte finns i `$ENV_ALLOWED_OWNERS` (standard `"mv root"`)
  - en rad innehåller `\r`
  - en rad varken är tom, en `#`-kommentar eller `NYCKEL=värde` med nyckel som matchar `^[A-Z_][A-Z0-9_]*$`
  - någon av KEY... saknas eller är tom

  Värdet är allt efter första `=`, bokstavligt.
- `install_if_changed SRC DEST MODE OWNER:GROUP`: returnerar 0 om filen skrevs och 1 om innehåll, mod och ägare redan stämde. Använder `cmp -s` och `install -m MODE -o OWNER -g GROUP`.
- `write_if_changed DEST MODE OWNER:GROUP`: samma sak, men innehållet läses från stdin via en temporär fil i DEST:s katalog.
- `check NAME FIX -- CMD...`: kör CMD och skriver `OK   NAME` eller `FEL  NAME – åtgärd: FIX`. Räknar upp den globala `CHECK_FAILURES` vid fel och påverkas aldrig av `set -e`.
- `checks_result`: returnerar 0 om `CHECK_FAILURES` är 0, annars 1.

- [ ] **Steg 1: Skriv tester som fallerar** i `tests/provision/common.bats`. Varje test skapar filer i `$BATS_TEST_TMPDIR` och sätter `ENV_ALLOWED_OWNERS="$(id -un)"`.
  - `load_env läser värden bokstavligt`: raden `MQTT_APP_PASSWORD=a=b $c #d e` ger `ENV[MQTT_APP_PASSWORD]` lika med `a=b $c #d e`.
  - `load_env hoppar över kommentarer och tomma rader`.
  - `load_env avvisar CR`: en fil med `printf 'A=x\r\n'` ger `status -ne 0` och utdata som innehåller `\r`-felet.
  - `load_env avvisar mod 644`, `load_env avvisar fel ägare` (`ENV_ALLOWED_OWNERS=nobody`), `load_env avvisar saknad nyckel`, `load_env avvisar tomt värde` och `load_env avvisar ogiltig rad` (`foo bar`).
  - `install_if_changed skriver ny fil` ger returkod 0 och mod 640. Ett andra anrop ger returkod 1 och oförändrad mtime (`stat -c %Y`).
  - `install_if_changed skriver vid ändrat innehåll` ger returkod 0.
  - `write_if_changed` testas på samma tre sätt med innehåll från stdin.
  - `check räknar fel utan att avbryta`: under `set -e` ger `check a x -- true` och `check b y -- false` `CHECK_FAILURES == 1`, utdata med `OK   a` och `FEL  b – åtgärd: y`, och `checks_result` returnerar 1.

- [ ] **Steg 2: Skriv `.github/workflows/provision-ci.yml`.** Den körs vid `push` och `pull_request` och har tre steg:
  - `git ls-files -z 'provision/*.sh' | xargs -0 -r shellcheck`. `git ls-files` används för att inte fallera innan några toppnivåskript finns.
  - körbit-kontroll som misslyckas om `git ls-files -s 'provision/*.sh'` visar något läge annat än `100755` för filer direkt under `provision/`. Biblioteken i `lib/` sourcas och behöver inte vara körbara.
  - `npm i -g bats@1.11.0 && bats tests/provision`

- [ ] **Steg 3: Pusha och kontrollera att CI fallerar.** Kör `git push`, sedan `gh run watch --exit-status`. Förväntat: FAIL i bats, eftersom `common.sh` saknas.

- [ ] **Steg 4: Implementera `provision/lib/common.sh`** enligt gränssnittet. Biblioteket sätter inte `set -e` självt, det ärvs från anroparen.

- [ ] **Steg 5: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till grundbibliotek, tester och CI för provisioneringen`. Ta med `.gitignore`. Förväntat: alla steg gröna.

---

### Uppgift 2: Nätverksbibliotek

**Filer:** Skapa `provision/lib/netplan.sh` och `tests/provision/netplan.bats`.

**Gränssnitt (produceras):**
- `valid_ipv4 IP`: returnerar 0 eller 1. Kräver fyra oktetter 0–255 utan inledande nollor.
- `valid_cidr CIDR`: returnerar 0 eller 1, för `IP/prefix` med prefix 1–32.
- `same_subnet CIDR IP`: returnerar 0 om IP ligger i CIDR:s nät. Beräkningen görs med heltalsaritmetik i bash.
- `render_netplan_yaml CIDR GATEWAY DNS`: skriver YAML på stdout, exakt:
  ```yaml
  network:
    version: 2
    renderer: NetworkManager
    ethernets:
      eth0:
        dhcp4: false
        addresses: [CIDR]
        routes:
          - to: default
            via: GATEWAY
        nameservers:
          addresses: [DNS]
  ```

- [ ] **Steg 1: Skriv tester som fallerar.**
  - `valid_cidr` godtar `192.168.1.50/24` och avvisar `192.168.1.50/33`, `192.168.1.256/24`, `192.168.01.5/24` och `192.168.1.50`.
  - `same_subnet 192.168.1.50/24 192.168.1.1` returnerar 0, medan `same_subnet 192.168.1.50/24 192.168.2.1` returnerar 1. `same_subnet 10.0.0.5/8 10.255.0.1` returnerar 0.
  - `render_netplan_yaml 192.168.1.50/24 192.168.1.1 192.168.1.1` ger exakt den förväntade texten, jämförd med en heredoc.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.** Förväntat: FAIL i `netplan.bats`.

- [ ] **Steg 3: Implementera `provision/lib/netplan.sh`.**

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till nätverksbibliotek för statisk IP`.

---

### Uppgift 3: Konfigfiler och env-mall

**Filer:** Skapa:
- `provision/provision.env.example`, med innehåll exakt enligt specen
- `provision/files/mosquitto/motorvarmare.conf`
- `provision/files/journald/90-motorvarmare.conf`
- `provision/files/apt/52motorvarmare-upgrades`
- `provision/files/ssh/00-motorvarmare.conf`
- `tests/provision/files.bats`

**Innehåll:**
- **`motorvarmare.conf`:** raderna i den ordning specen anger: `listener 1883`, `allow_anonymous false`, `password_file /etc/mosquitto/passwd`, `persistence false`, `log_dest none`, `log_dest stderr`, `log_type error`, `log_type warning`, `log_type notice`.
- **`90-motorvarmare.conf`:**
  ```
  [Journal]
  Storage=persistent
  SystemMaxUse=50M
  ```
- **`52motorvarmare-upgrades`:**
  ```
  APT::Periodic::Update-Package-Lists "1";
  APT::Periodic::Unattended-Upgrade "1";
  Unattended-Upgrade::Origins-Pattern {
          "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation";
  };
  Unattended-Upgrade::Automatic-Reboot "true";
  Unattended-Upgrade::Automatic-Reboot-Time "22:00";
  ```
  Origin och label bekräftas mot `apt-cache policy` på Pi:n i uppgift 9.
- **`00-motorvarmare.conf`:** `PasswordAuthentication no`

- [ ] **Steg 1: Skriv tester som fallerar** i `files.bats`.
  - I mosquitto-filen kommer `log_dest none` före `log_dest stderr`. Kontrollera med radnummer från `grep -n`.
  - Mosquitto-filen innehåller `allow_anonymous false` och `persistence false`.
  - Ingen fil under `provision/` innehåller `\r`.
  - `provision.env.example` innehåller exakt nycklarna `MQTT_SHELLY_PASSWORD` och `MQTT_APP_PASSWORD`.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Skapa filerna.**

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till konfigfiler och env-mall för provisioneringen`.

---

### Uppgift 4: `provision.sh`, steg 1–4 (förkontroll, paket, tid, loggning)

**Filer:** Skapa `provision/provision.sh` (körbar) och `tests/provision/provision.bats`.

**Gränssnitt:**
- Använder `load_env`, `install_if_changed`, `log_*` och `die` från uppgift 1, samt filerna från uppgift 3.
- Produceras:
  - `REPO_DIR` (repots rot, härledd från skriptets sökväg) och `FILES_DIR="$REPO_DIR/provision/files"`.
  - Den globala assoc-arrayen `ENV`.
  - `NEEDS_REBOOT=0|1`.
  - Funktionerna `step_precheck`, `step_packages`, `step_time` och `step_logging`.
  - `main`, som anropar stegen i specens ordning och avslutas med `step_summary`. Den körs bara när `[[ "${BASH_SOURCE[0]}" == "$0" ]]`.

**Vad stegen gör:**
- **`step_precheck`:** kräver `EUID == 0` och kör `load_env "$REPO_DIR/provision/provision.env" MQTT_SHELLY_PASSWORD MQTT_APP_PASSWORD`.
- **`step_packages`:** kör `apt-get update` och `apt-get install -y mosquitto mosquitto-clients unattended-upgrades log2ram rsync`, med `DEBIAN_FRONTEND=noninteractive`.
- **`step_time`:**
  - sätter tidszonen `Europe/Stockholm` om `timedatectl show -p Timezone --value` skiljer sig
  - kör `systemctl enable systemd-time-wait-sync.service`
- **`step_logging`:**
  - installerar journald-filen till `/etc/systemd/journald.conf.d/90-motorvarmare.conf` med mod 644 och ägare `root:root`. Vid ändring körs `systemctl restart systemd-journald`.
  - Om `findmnt -n -o SOURCE /var/log` inte är `log2ram`: om `du -sm /var/log` är minst 100 körs `journalctl --vacuum-size=40M`, med en loggrad om vad som gjordes. Därefter sätts `NEEDS_REBOOT=1`.

- [ ] **Steg 1: Skriv tester som fallerar** i `provision.bats`. Skriptet sourcas med `source provision/provision.sh` och `main` får inte köras.
  - `sourcing kör inte main`: inga sidoeffekter, och `declare -F step_precheck` lyckas.
  - `step_precheck kräver root`: körs med `EUID` som inte är 0, det vill säga som vanlig användare i CI. Förväntat: `status -ne 0` och ett meddelande om root.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Implementera** stegen och `main`. `main` innehåller tills vidare bara steg 1–4 och en tom `step_summary`. Checka in skriptet med `git update-index --chmod=+x provision/provision.sh`.

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom**, inklusive shellcheck och körbit. Commit-meddelande: `Lägg till provision.sh: förkontroll, paket, tid och loggning`.

---

### Uppgift 5: `provision.sh`, steg 5–8 (Mosquitto, Tailscale, appens grund, uppdateringar)

**Filer:** Ändra `provision/provision.sh` och `tests/provision/provision.bats`.

**Gränssnitt (produceras):**
- `mqtt_passwd_fingerprint`: skriver sha256 (hex) av texten `shelly:${ENV[MQTT_SHELLY_PASSWORD]}\nmotorvarmare:${ENV[MQTT_APP_PASSWORD]}\n` på stdout.
- Stegfunktionerna `step_mosquitto`, `step_tailscale`, `step_app_base` och `step_upgrades`.

**Vad stegen gör:**
- **`step_mosquitto`:**
  - Installerar conf-filen med mod 644 och ägare `root:root`. Vid ändring körs `systemctl restart mosquitto` och därefter `rm -f /var/log/mosquitto/mosquitto.log*`.
  - Lösenordsfilen byggs om om fingeravtrycket skiljer sig från `/var/lib/motorvarmare-provision/mqtt-passwd.sha256`, om `/etc/mosquitto/passwd` saknas, eller om `stat -c '%U:%G %a'` inte är `mosquitto:mosquitto 600`.
  - Ombyggnaden görs enligt specen: en temporär fil i `/etc/mosquitto/`, `mosquitto_passwd -U`, sedan `chown`, `chmod` och `mv`. Fingeravtrycket sparas med mod 600 och `systemctl reload mosquitto` körs.
- **`step_tailscale`:**
  - Om `tailscale` saknas installeras det från Tailscales officiella apt-repo. Nyckeln hämtas från `https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.noarmor.gpg` till `/usr/share/keyrings/tailscale-archive-keyring.gpg` och listan från `…/${VERSION_CODENAME}.tailscale-keyring.list` till `/etc/apt/sources.list.d/tailscale.list`. `VERSION_CODENAME` läses från `/etc/os-release`.
  - Därefter `apt-get update && apt-get install -y tailscale`.
  - Om `tailscale status` misslyckas körs `tailscale up` utan `--ssh`.
  - Sedan körs alltid `tailscale set --auto-update`.
- **`step_app_base`:**
  - Skapar användaren med `id motorvarmare || useradd --system --no-create-home --shell /usr/sbin/nologin motorvarmare`.
  - Skapar katalogen med `install -d -m 755 /etc/motorvarmare`.
  - Skriver tre rader till `/etc/motorvarmare/motorvarmare.env` med `write_if_changed`, mod 600 och ägare `root:root`: `MQTT_HOST=127.0.0.1`, `MQTT_USER=motorvarmare` och `MQTT_PASSWORD=…`.
- **`step_upgrades`:** installerar `52motorvarmare-upgrades` i `/etc/apt/apt.conf.d/` med mod 644 och ägare `root:root`.

- [ ] **Steg 1: Skriv test som fallerar:** `mqtt_passwd_fingerprint är deterministisk och känslig för lösenord`. Med `ENV` satt till `s1`/`a1` blir resultatet lika med `printf 'shelly:s1\nmotorvarmare:a1\n' | sha256sum | cut -d' ' -f1`. Om `a1` byts mot `a2` blir resultatet ett annat.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Implementera** funktionerna och lägg till dem i `main` i specens ordning.

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till Mosquitto, Tailscale, appens grund och uppdateringar i provision.sh`.

---

### Uppgift 6: SSH-härdning

**Filer:** Skapa `provision/lib/ssh.sh` och `tests/provision/ssh.bats`. Ändra `provision/provision.sh`.

**Gränssnitt (produceras):**
- `authorized_keys_valid FILE`: returnerar 0 om filen finns, har minst en nyckelrad och varje rad som inte är tom eller en kommentar godkänns av `ssh-keygen -lf <(printf '%s\n' "$rad")`. Annars returneras 1.
- `step_ssh`:
  - Om `/etc/ssh/sshd_config.d/00-motorvarmare.conf` redan finns loggas att den behålls och funktionen returnerar.
  - Annars krävs att `authorized_keys_valid /home/mv/.ssh/authorized_keys` lyckas och att `journalctl -u ssh.service --grep 'Accepted publickey for mv ' -o cat -n 1 | grep -q .` hittar något.
  - När villkoren är uppfyllda installeras filen med mod 644 och ägare `root:root`, och `sshd -t` körs. Lyckas den körs `systemctl reload ssh`. Misslyckas den tas filen bort och `die` anropas.
  - När villkoren inte är uppfyllda skrivs `log_warn` med vad som saknas.

- [ ] **Steg 1: Skriv tester som fallerar.** Nycklarna genereras i testet med `ssh-keygen -t ed25519 -N '' -f "$BATS_TEST_TMPDIR/k"`.
  - En fil med en giltig nyckel ger 0.
  - En giltig nyckel plus en kommentar och en tom rad ger 0.
  - En giltig nyckel plus raden `ssh-ed25519 trasig` ger 1.
  - En tom fil ger 1, och en fil som saknas ger 1.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Implementera** `lib/ssh.sh` och `step_ssh`, och lägg till steget i `main`.

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till SSH-härdning med nyckelvalidering`.

---

### Uppgift 7: Sammanfattningen med kontroller

**Filer:** Ändra `provision/provision.sh` och `tests/provision/common.bats`.

**Gränssnitt:**
- Använder `check` och `checks_result` från uppgift 1.
- Produceras: `step_summary`, som returnerar `checks_result`. `main` avslutas med samma kod.
- Produceras: `mqtt_client_env USER PASS`, som skapar en katalog med `mktemp -d` och mod 700, med filerna `mosquitto_pub` och `mosquitto_sub`. Varje fil innehåller raderna `-u USER` och `-P PASS`. Funktionen skriver katalogens sökväg på stdout. Klienterna läser filerna via `XDG_CONFIG_HOME=<katalog>`, så att lösenordet inte syns i processlistan.

**Kontroller,** en `check` per rad i specens steg 10, i samma ordning och med specens åtgärdstexter:
- Mosquitto lyssnar: `ss -ltn` innehåller `0.0.0.0:1883`.
- Pub/sub-test:
  - `mosquitto_sub -t motorvarmare/provision-test -C 1 -W 5` körs i bakgrunden.
  - Efter `sleep 1` körs `mosquitto_pub -t motorvarmare/provision-test -m ok`.
  - Prenumeranten ska ta emot `ok`.
- Anonym anslutning nekas: `mosquitto_pub` utan inloggning ska misslyckas.
- Ingen öppen loggfil: `ls -l /proc/$(pidof mosquitto)/fd` innehåller inte `/var/log/mosquitto`.
- Tailscale:
  - `tailscale ip -4` lyckas.
  - Automatisk uppdatering kontrolleras i `tailscale debug prefs`, där `AutoUpdate.Apply` ska vara `true`. Bekräftas på Pi:n i uppgift 9.
- log2ram:
  - `findmnt -n -o SOURCE /var/log` är `log2ram`.
  - `findmnt -n -o SIZE /var/log` är `128M`.
  - Åtgärdstext: `starta om (sudo reboot) och kör skriptet igen`.
- journald: det sista `Storage=` och `SystemMaxUse=` i `systemd-analyze cat-config systemd/journald.conf` är `persistent` respektive `50M`.
- `/tmp`: `findmnt -n -o FSTYPE /tmp` är `tmpfs`.
- Klockan:
  - `timedatectl show -p NTPSynchronized --value` är `yes`.
  - `systemctl is-enabled systemd-time-wait-sync` lyckas.
- Uppdateringar:
  - `apt-config dump` innehåller `APT::Periodic::Unattended-Upgrade "1"`, `Raspberry Pi Foundation` och `Automatic-Reboot-Time "22:00"`.
  - `systemctl is-active apt-daily.timer apt-daily-upgrade.timer` lyckas.
- Utskrifter som inte är kontroller:
  - `sshd -T | grep -i '^passwordauthentication'`
  - `ip -4 -o addr show eth0`, som visar IP-adressen pluggarna ska använda
  - om `NEEDS_REBOOT=1`: en tydlig rad om att Pi:n behöver startas om

- [ ] **Steg 1: Skriv test som fallerar:** `mqtt_client_env skapar privata konfigfiler`. Katalogen har mod 700. Filen `mosquitto_sub` innehåller raderna `-u u1` och `-P p1`. Inget lösenord skrivs på stdout, bara sökvägen.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Implementera** `mqtt_client_env` och `step_summary`. Den temporära katalogen tas bort med `trap … RETURN`.

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till sammanfattning med kontroller i provision.sh`.

---

### Uppgift 8: `set-static-ip.sh`

**Filer:** Skapa `provision/set-static-ip.sh` (körbar) och `tests/provision/set-static-ip.bats`.

**Gränssnitt:**
- Använder `valid_cidr`, `valid_ipv4`, `same_subnet` och `render_netplan_yaml` från uppgift 2, samt `die` och `log_*`.
- Anrop: `set-static-ip.sh <ip/prefix> <gateway> [dns]` eller `set-static-ip.sh --remove`. `main` körs bara när skriptet inte sourcas.
- Produceras: `parse_args "$@"`, som sätter `MODE` (`set` eller `remove`) samt `CIDR`, `GATEWAY` och `DNS`. Den anropar `die` vid fel antal argument, ogiltig CIDR, ogiltig gateway eller DNS, eller en gateway utanför subnätet.

**Flöde för `set`,** som följer specen punkt för punkt:
1. Kontrollera att skriptet körs som root.
2. Förkontroll av nätverksstyrningen:
   - `netplan get ethernets.eth0` ska returnera något.
   - `nmcli -t -f NAME,DEVICE connection show --active` får inte visa någon profil på `eth0` vars namn saknar prefixet `netplan-`.
   - Annars `die` med en förklaring.
3. Idempotens: om `ip -4 -o addr show eth0` redan visar CIDR och `/etc/netplan/90-motorvarmare-static.yaml` har samma innehåll som kandidaten, skriv det och avsluta med kod 0.
4. Skriv kandidaten till `$(mktemp -d)/90-motorvarmare-static.yaml` med mod 600.
5. Kör `netplan try --config-file <kandidat> --timeout 300`. Spara returkoden, men låt den inte avbryta skriptet.
6. Efter körningen: hitta den nyaste filen som matchar `/etc/netplan/90-motorvarmare-static*.yaml` men inte är det stabila namnet. Byt namn på den till `/etc/netplan/90-motorvarmare-static.yaml` med mod 600.
7. Verifiera:
   - `ip -4 -o addr show eth0` innehåller CIDR.
   - `/run/NetworkManager/system-connections/netplan-eth0*.nmconnection` innehåller `method=manual`.
8. Om något i steg 5–7 misslyckades:
   - ta bort alla filer som matchar `/etc/netplan/90-motorvarmare-static*`
   - kör `netplan apply`
   - `die` med texten "Ändringen återställdes – Pi:n kör med tidigare nätverksinställning."

**`--remove`:** ta bort `/etc/netplan/90-motorvarmare-static*.yaml`, kör `netplan apply` och skriv den nya adressen. Kommandot används för att testa skriptet hemma och sedan gå tillbaka till DHCP.

- [ ] **Steg 1: Skriv tester som fallerar** för `parse_args`. Skriptet sourcas och `parse_args` anropas i `run`.
  - `192.168.1.50/24 192.168.1.1` ger `MODE=set` och `DNS=192.168.1.1`.
  - Med ett tredje argument `1.1.1.1` blir `DNS=1.1.1.1`.
  - `--remove` ger `MODE=remove`.
  - `192.168.1.50/24 192.168.2.1` ger `status -ne 0` och ett meddelande om subnätet.
  - `192.168.1.50/33 192.168.1.1` ger `status -ne 0`.
  - Inga argument ger `status -ne 0` och användningstexten.

- [ ] **Steg 2: Pusha och kontrollera att CI fallerar.**

- [ ] **Steg 3: Implementera** skriptet och checka in det som körbart.

- [ ] **Steg 4: Commit och pusha, och kontrollera att CI går igenom.** Commit-meddelande: `Lägg till set-static-ip.sh med netplan try och återställning`.

---

### Uppgift 9: Checklista och verifiering på Pi:n (tillsammans med Rickard)

**Filer:** Skapa `docs/provisionering.md`. Ändra `README.md`: lägg till länk till checklistan under "Struktur" och uppdatera "Status".

`docs/provisionering.md` innehåller specens arbetsflöde (steg 1–11) ordagrant som numrerad checklista. Därtill:
- Shelly-avsnittet med fältnamn, efter kontroll mot https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch.
- Hur man hittar DHCP-poolen i MR200:ns webbgränssnitt: Advanced → Network → DHCP Server.
- **Provtest av statisk IP hemma** innan klubbesöket: kör `set-static-ip.sh` med en adress utanför hemrouterns DHCP-pool, bekräfta, starta om och verifiera. Gå sedan tillbaka med `set-static-ip.sh --remove`.

Följande steg utför Rickard på Pi:n medan agenten vägleder, läser utdata och rättar fel. Varje fel som hittas rättas i rätt uppgifts filer, och CI ska gå igenom innan nästa steg tas.

- [ ] **Steg 1: Skriv `docs/provisionering.md` och uppdatera README.** Commit-meddelande: `Lägg till checklista för provisionering`.
- [ ] **Steg 2: [Pi] Kör checklistans steg 1–5,** första körningen. Förväntat:
  - Tailscale-inloggningen väntar och fortsätter efter inloggning.
  - Sammanfattningen visar FEL bara för log2ram, med åtgärden "starta om".
- [ ] **Steg 3: [Pi] Bekräfta Raspberry Pi-ursprunget** med `apt-cache policy | grep -A1 archive.raspberrypi`. Rätta `52motorvarmare-upgrades` om origin eller label skiljer sig.
- [ ] **Steg 4: [Pi] Kontrollera Tailscale-prefs** med `tailscale debug prefs`. Rätta kontrollen i `step_summary` om fältnamnet för automatisk uppdatering skiljer sig.
- [ ] **Steg 5: [Pi] Gör checklistans steg 6–7.** Avbrott vid inloggningen ska klaras: avbryt en gång med Ctrl-C vid Tailscale-inloggningen på en ny nod, eller simulera genom att köra om. Förväntat: alla kontroller OK.
- [ ] **Steg 6: [Pi] Kör skriptet en gång till.** Förväntat:
  - Inga rader om installerade filer eller omstartade tjänster.
  - Alla kontroller OK.
  - `journalctl -u mosquitto --since -5min` visar ingen omstart.
- [ ] **Steg 7: [Pi] Gör checklistans steg 8, SSH-nyckeln.** Förväntat:
  - `sshd -T` visar `passwordauthentication no`.
  - `ssh -o PubkeyAuthentication=no mv@…` nekas.
  - Gör också ett försök med en trasig rad i `authorized_keys` på en kopia, så att skriptet visar en varning och inte härdar. Det görs före den riktiga härdningen.
- [ ] **Steg 8: [Pi] Konfigurera en Shelly-plugg** enligt checklistan. Förväntat: `mosquitto_sub` visar `<device-id>/status/switch:0`.
- [ ] **Steg 9: [Pi] Provtesta statisk IP hemma** enligt checklistan, inklusive en omstart. Gå sedan tillbaka med `--remove`.
- [ ] **Steg 10: Commit och pusha alla rättelser.** CI ska gå igenom. Uppdatera checklistan med det som visade sig annorlunda i verkligheten.
