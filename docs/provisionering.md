# Provisionering av Pi:n

Checklista från flashat kort till driftklar Pi. Bakgrund och motiveringar finns i `docs/superpowers/specs/2026-11-29-pi-provisionering-design.md`.

Förutsättning: kortet är flashat med Raspberry Pi Imager (Raspberry Pi OS Lite 64-bit, Debian 13), värdnamn `motorflygklubb-mv`, användare `mv`, SSH påslaget med lösenord.

## Checklista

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
5. `sudo /opt/motorvarmare/provision/provision.sh`. Första körningen väntar vid Tailscale-inloggningen: öppna länken som skrivs ut och logga in, så fortsätter skriptet. Sammanfattningen visar FEL för log2ram tills Pi:n startats om (steg 7).
6. I Tailscales adminkonsol: stäng av nyckelns utgångsdatum ("Disable key expiry") för noden, annars tappas fjärråtkomsten efter 180 dagar.
7. Starta om (log2ram aktiveras vid omstart) och kör `sudo /opt/motorvarmare/provision/provision.sh` igen.
8. Lägg in din publika SSH-nyckel i `~mv/.ssh/authorized_keys`, logga in en gång med nyckeln och kör skriptet igen – då stängs lösenordsinloggning av. Skriptet härdar bara om varje rad i `authorized_keys` är en giltig nyckel och journalen visar en nyckelinloggning som `mv`; annars skrivs en varning och lösenordsinloggning lämnas på.
9. Konfigurera Shelly-pluggarna (avsnittet nedan) och verifiera med `mosquitto_sub`.
10. På plats i klubben, inloggad via Tailscale-adressen (100.x – den överlever adressbytet på LAN): `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` och peka om pluggarna på den nya adressen. Ta med micro-HDMI-kabel och tangentbord som reserv – Windows kan inte läsa kortets ext4-partition, så en felaktig nätverkskonfiguration går inte att rätta från Windows-datorn.
11. När allt fungerar: spara en image av kortet på reservkortet. Imagen innehåller hemligheterna och Tailscale-identiteten – förvara reservkortet säkert och starta **aldrig** båda korten samtidigt (nodkonflikt i Tailscale).

Deploy av ny kod framöver: `git pull` som `mv` i `/opt/motorvarmare`; omstart av appen specas i app-fasen.

Skriptet är idempotent: en andra körning ska inte installera eller ändra några filer eller starta om några tjänster, och alla kontroller ska vara OK.

## Shelly-pluggarna

Per plugg, via pluggens webbgränssnitt. Fältnamnen är kontrollerade mot Shellys dokumentation för [Switch](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch) och [MQTT](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Mqtt) (2026-11-29).

1. Anslut till WiFi (hemma: hemmanätet; i klubben: EAP110:s SSID).
2. Uppdatera firmware.
3. Sätt lösenord på pluggens webbgränssnitt. Stäng av pluggens egen AP, Bluetooth (BLE) och Shelly Cloud.
4. MQTT (`MQTT.SetConfig`):
   - `enable`: på
   - `server`: `<Pi:ns IP>:1883`
   - `user`: `shelly`
   - `pass`: lösenordet `MQTT_SHELLY_PASSWORD` från `provision.env` (skrivs men visas aldrig av `MQTT.GetConfig`)
   - `enable_rpc`: på (nämns i dokumentationen men står inte i konfigurationstabellen; kontrollera att alternativet finns i webbgränssnittet)
   - `rpc_ntf`: på (`enable_control` lämnas på standardvärdet; appen använder RPC)
   - `status_ntf`: på
5. Switch (`Switch.SetConfig`):
   - `initial_state`: `off` (av efter strömavbrott)
   - `auto_off`: `true`
   - `auto_off_delay`: `28800` (8 h som hårt tak)
6. Notera pluggens **topic-prefix** (fältet `topic_prefix`; standard är device-id men kan vara ändrat, t.ex. `shellyflyg1-e4b063d7c074`). Det är prefixet som används i alla MQTT-topics och som kopplar plugg ↔ flygplan i appen. Device-id syns som `src` i RPC-svar och kan skilja sig.

Verifiera på Pi:n (lösenordet läses från en options-fil så att det inte syns i processlistan):

```bash
mkdir -p ~/.config && umask 077
printf -- '-u motorvarmare\n-P %s\n' '<MQTT_APP_PASSWORD>' > ~/.config/mosquitto_sub
mosquitto_sub -t '#' -v
```

Pluggen ska visa `<prefix>/online true`. `status_ntf` skickar bara vid ändring, så be om status direkt (skrivskyddat) för att se `<prefix>/status/switch:0`:

```bash
mosquitto_pub -u motorvarmare -P '<MQTT_APP_PASSWORD>' -t '<prefix>/command/switch:0' -m status_update
```

(Lösenordet syns då i processlistan en kort stund; använd bara på Pi:n vid provkörning.) RPC fungerar likadant: publicera `{"id":1,"src":"provtest","method":"Switch.GetStatus","params":{"id":0}}` på `<prefix>/rpc` och lyssna på `provtest/rpc`. Verifierat 2026-11-29 mot en Outdoor Plug S Gen3. Efter omstart är `output` false (`initial_state: off`). Ta bort `~/.config/mosquitto_sub` efteråt.

**Öppet testfall för app-fasen:** pluggens status visar en enda timer. Ett `toggle_after` ersätter därför troligen `auto_off`-timern, så att 8 h-taket inte gäller medan ett `toggle_after` är aktivt. Det testas innan schemaläggaren byggs.

## Hitta routerns DHCP-pool (innan statisk IP)

Den statiska adressen måste ligga **utanför** routerns DHCP-pool. I MR200:ns webbgränssnitt: **Advanced → Network → DHCP Server**. Poolen visas som start- och slutadress. Välj en adress utanför intervallet, i samma subnät som gatewayen.

## Driftsättning i klubben (första testet av statisk IP)

Statisk IP har inte provats hemma; första testet sker på plats, där Pi:n sitter på `eth0`. Förbered och ta med:

- micro-HDMI-kabel och tangentbord som reserv. Windows kan inte läsa kortets ext4-partition, så en felaktig nätverkskonfiguration går inte att rätta därifrån.
- adressen du tänker använda, utanför routerns DHCP-pool (se avsnittet ovan).

På plats:

1. Logga in över Tailscale-adressen (100.x), som överlever adressbytet på LAN.
2. Kör `sudo /opt/motorvarmare/provision/set-static-ip.sh <ip/prefix> <gateway> [dns]` och bekräfta med ENTER inom 5 minuter. Utan bekräftelse återställs ändringen automatiskt.
3. Kontrollera med `ip -4 addr show eth0`, starta om Pi:n och verifiera att den svarar på den nya adressen och via Tailscale.
4. Peka om pluggarna på den nya adressen (MQTT-server `<ip>:1883`).
5. Misslyckas något: `sudo /opt/motorvarmare/provision/set-static-ip.sh --remove` går tillbaka till DHCP.
