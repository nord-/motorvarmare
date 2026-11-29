# Motorvärmarstyrning – överlämning

Överlämning från planeringssession (claude.ai) till Claude Code. Hårdvaran är levererad; nästa steg är konfiguration och kod.

Hårdvaruspec (Claude Doc): https://claude.ai/artifact/6uH2nUAiyaS6bjW4FWjrcx

## Syfte

Styra motorvärmare (klassiska blockvärmare, resistiv last under 2 500 W per plugg) för flygklubbens flygplan i en ouppvärmd plåthangar i Västsverige (Trollhättans Flygklubb, flygklubben.nu).

- En bokning i MyWeblog ska slå på motorvärmaren **5 h före bokningens start** och stänga av den **ca 1 h efter start**.
- Utöver schemat:
  - Se status på pluggarna (av/på) och effekt (W) som går igenom dem.
  - Toggla pluggarna manuellt.
  - Slå av/på schemaläggningen på distans.
  - Visa status på klubbens hemsida och kunna styra därifrån (lösenordsskyddat).

## Fysisk miljö

- Klubbhuset är uppvärmt. 4G-routern står i fönstret som vetter mot hangaren.
- Avstånd router → hangarvägg: 27 m. Hangarväggen mot klubbhuset är **plåt** (blockerar WiFi).
- Inne i hangaren: öppen hall, ca 20 m från väggen till pluggarna.
- WiFi-signalen från routern är uppmätt vid hangarväggen och är godkänd.
- Ström i hangaren löses med utomhusklassade förlängningskablar.

## Beslut och motiveringar

| Beslut | Varför |
| --- | --- |
| Shelly Outdoor Plug S Gen3 i stället för IKEA GRILLPLATS | GRILLPLATS är specad 0–40 °C, endast torra utrymmen, och kräver Thread. Shelly klarar −25 till +51 °C, IP44, effektmätning, lokalt API. |
| WiFi + MQTT, inte Matter/Thread/Zigbee | Ingen hubb eller border router behövs. Matter krävs inte längre. |
| CPE210 utanför + EAP110-Outdoor innanför väggen | Plåtväggen blockerar WiFi, så signalen måste genom väggen via kabel. CPE210 har riktantenn och klientläge mot valfri router; EAP110 har rundstrålande antenner för hallen. Båda klarar kyla. |
| Ingen switch | Två passiva PoE-injektorer kopplas ihop LAN mot LAN; bara två nätverksändpunkter. |
| Pi i klubbhuset, inte hangaren | Varmt och torrt, ingen IP-kapsling behövs för Pi:n. |
| Pi 4 **1 GB**, eget bygge, **inte Home Assistant** | Statussida/styrning ska ändå byggas själv för inbäddning på klubbsidan. HA kräver 2 GB. |
| Tailscale Funnel för extern åtkomst | Gratis, ingen DNS-flytt. Domänen ligger hos Loopia med DNSSEC; Cloudflare Tunnel skulle kräva DNS-flytt. Funnel gör CGNAT-frågan irrelevant. |
| Ingen extra 4G-router i hangaren | Uteslutet av kostnadsskäl. |
| Lexar 633x 64 GB (A1) som systemkort | Pi:n står varmt och skriver lite; high endurance-kort inte motiverat. Kitets omärkta db-tronic-kort blir reservkort med image. |

## Hårdvara (beställd och levererad)

| Komponent | Antal | Pris (kr) |
| --- | --- | --- |
| TP-Link CPE210 (passiv PoE-injektor ingår) | 1 | 499,00 |
| TP-Link EAP110-Outdoor (passiv PoE-injektor ingår) | 1 | 686,00 |
| deleyCON 1,5 m CAT 8.1 utomhuskabel | 2 | 182,58 |
| DIGITUS Cat 6, 1 m (CCA – inte för PoE) | 2 | 20,00 |
| Shelly Outdoor Plug S Gen3 (2-pack) | 2 | 539,99 |
| db-tronic Raspberry Pi 4 1 GB Starter Kit | 1 | 899,99 |
| Lexar 633x microSDXC 64 GB | 1 | 115,00 |

**Ej köpt ännu:** IP65-kapsling med kabelförskruvningar (för de två injektorerna), tätad kabelgenomföring för plåtväggen, väggfäste/kort mast för CPE210, torkpåsar, utomhusklassad förlängningskabel (gummikabel, IP44).

## Nätverk

```
Pi 4 (klubbhuset) ──Ethernet── 4G-router (TP-Link Archer MR200 v4)
                                   │ WiFi 2.4 GHz, 27 m
                               CPE210 (utsida hangarvägg, WISP-läge)
                                   │ utomhuskabel genom väggen
                               Injektor A ⇄ (LAN–LAN) ⇄ Injektor B   [IP65-kapsling, insida]
                                                            │
                                                     EAP110-Outdoor (AP, insida väggen)
                                                            │ WiFi, ca 20 m
                                                     4 × Shelly-pluggar → motorvärmare
```

| Enhet | Läge | Konfiguration |
| --- | --- | --- |
| 4G-router | Oförändrad | TP-Link Archer MR200 v4. 2.4 GHz-SSID `TP-Link_07AF` (separat `_5G`). LAN1–3 lediga. Admin: `http://tplinkmodem.net`. |
| CPE210 | AP Client Router (WISP) | Klient mot `TP-Link_07AF`. NAT + DHCP på LAN-sidan. Rikta mot klubbhusfönstret. |
| EAP110-Outdoor | AP | Eget SSID för hangaren, 2.4 GHz. Får adress från CPE:n. |
| Shelly-pluggar | WiFi-klient + MQTT | Ansluter till EAP:ns SSID. MQTT-server = Pi:ns adress på routerns nät. DHCP-reservation i CPE:n. |
| Raspberry Pi 4 | Raspberry Pi OS Lite 64-bit | Ethernet till routerns LAN-port. Fast IP/DHCP-reservation i routern. |

**Viktigt:** pluggarna sitter bakom CPE:ns NAT. Pi:n kan inte initiera anslutningar till dem; pluggarna ansluter **utgående** till MQTT-brokern på Pi:n. All styrning går via MQTT.

## Mjukvara att bygga

### Komponenter på Pi:n
- **Mosquitto** – MQTT-broker. Ingen persistens, minimal loggning (SD-kort).
- **Bokningstjänst** – pollar MyWeblog-API:t (https://api.myweblog.se/) var 5–10:e minut och räknar ut värmefönster.
- **Schemaläggare** – skickar på/av-kommandon till pluggarna via MQTT.
- **Webbapp** – statussida (öppen, inbäddningsbar) + styrsida (inloggning).
- **Tailscale** med Funnel – exponerar webbappen publikt på `https://<namn>.<tailnet>.ts.net`. Tailscale sköter TLS/certifikat; appen kan köra HTTP på localhost.
- **log2ram** – minimera SD-skrivningar.

Plattform/språk för tjänsterna är inte bestämt. Rickard är .NET-utvecklare; ASP.NET Core på arm64 fungerar bra på 1 GB.

### Schemalogik
- Värmefönster per bokning: `start − 5 h` till `start + 1 h`.
- Slå ihop överlappande fönster per flygplan (och fönster som ligger tätt).
- Räkna om vid varje pollning (idempotent) så att ändrade/avbokade bokningar hanteras.
- Schemaläggning ska kunna stängas av globalt (flagga styrd från webbappen).
- Manuell toggling från webbappen ska fungera oavsett schema.

### Robusthet (rekommendation)
- Skicka på-kommandon med varaktighet: `Switch.Set` med `toggle_after` (sekunder), så att pluggen själv slår av även om Pi:n eller nätet faller bort.
- Sätt `auto_off` / `auto_off_delay` i pluggens egen konfiguration som ett hårt tak (t.ex. 8 h).
- Övervaka effekten: om pluggen är på men drar ~0 W → notis (trasig värmare, ej inkopplad).

### Shelly Gen3 över MQTT
- Pluggarna kör Shellys RPC-API (Gen2+). Kommandon skickas som JSON-RPC över MQTT till `<device-id>/rpc`; status publiceras under `<device-id>/status/...` och `<device-id>/events/rpc`.
- Kontrollera exakta topics och payloads mot Shellys API-dokumentation (Gen2+/Gen3) innan implementation.
- Relevanta metoder: `Switch.Set`, `Switch.GetStatus`, `Switch.SetConfig` (auto_off), `Shelly.GetStatus`.

### Hemsidan
- flygklubben.nu är byggd i **Google Sites**. Domänen hos Loopia (`ns1/ns2.loopia.se`), DNSSEC påslaget – ska inte röras.
- **Statussidan** bäddas in via Google Sites "Bädda in" (iframe). Sätt `Content-Security-Policy: frame-ancestors` så att Google Sites får rama in sidan (Google Sites lägger inbäddningar på egna domäner – testa vilka som behövs).
- **Styrsidan** öppnas i ny flik via länk, inte i iframe (tredjepartscookies blockeras i iframes, särskilt Safari).
- Inloggning byggs i appen: HTTPS (via Funnel), hashade lösenord, begränsning av inloggningsförsök.

## Installationsordning (förslag)

1. Flasha Lexar-kortet med Raspberry Pi OS Lite 64-bit. Konfigurera SSH, fast IP, log2ram. Installera Mosquitto och Tailscale.
2. Konfigurera CPE210 (WISP-klient mot `TP-Link_07AF`) och EAP110 (AP) på bänken innan montering.
3. Koppla Shelly-pluggarna till EAP:ns SSID, uppdatera firmware, aktivera MQTT mot Pi:n, sätt `auto_off`.
4. Verifiera hela kedjan på bänken: Pi ⇄ router ⇄ CPE ⇄ EAP ⇄ Shelly.
5. Montera i hangaren: CPE ute, EAP inne, injektorer i kapsling, kabelgenomföring.
6. Spara en image av Pi:ns kort på reservkortet när allt fungerar.
7. Bygg bokningstjänst, schemaläggare och webbapp.
8. Aktivera Funnel och bädda in statussidan på klubbsidan.

## Öppna frågor

- MyWeblog-API:t är inte undersökt: autentisering, format på bokningar, hur flygplan identifieras.
- Koppling plugg ↔ flygplan (fyra pluggar – vilket flygplan har vilken?). Antalet pluggar ska vara konfigurationsstyrt, inte hårdkodat.
- Val av språk/ramverk för tjänsterna.
- Vilka som ska ha inloggning till styrsidan, och hur konton hanteras.
- Notiskanal vid fel (e-post, push, annat).
