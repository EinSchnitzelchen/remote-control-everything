# Plan: Skill „remote-control-everything“

## Kontext

Julie will einen veröffentlichbaren Claude-Code-Skill bauen, der mit einem Kürzel das lokale Heimnetz scannt, die gefundenen Geräte benennt und für bekannte Geräteklassen eine Fernbedienung anbietet (Fernseher, Staubsauger, Lampen, Zweit-PC, Audio). Zielbild: `/remote-control-everything` tippen, Geräteliste sehen, Gerät wählen, steuern. Lernprojekt über lokale Steuerprotokolle; der Skill nutzt ausschließlich die vom Hersteller vorgesehenen lokalen Schnittstellen inklusive deren Pairing (PIN am Bildschirm, Knopfdruck), keine Umgehung von Sicherungen.

Ergebnisse der Vorerkundung auf dem Rechner (Windows 11, PowerShell):

| Fund | Konsequenz |
|---|---|
| Python 3.11.9 und Node 24 installiert | Skripte in Python (Entscheidung der Nutzerin) |
| nmap und Npcap fehlen | Kein scapy-ARP-Scan; Discovery über ARP-Tabelle, Ping-Sweep, mDNS, SSDP |
| Router FRITZ!Box 7530 AX, TR-064 `Hosts:1` erreichbar | Optionaler Fritz-Adapter liefert Hostnamen aller je gesehenen Geräte |
| `tv` = MagentaTV ONE (Skyworth, Android TV), Ports 8008/8009 offen | Echtes Testgerät für Google Cast + Android-TV-Remote-Protokoll (PIN-Pairing) |
| Echo Show nur Port 55443 | Beispiel für „erkannt, aber lokal nicht steuerbar“ |
| Pakete vorhanden: aiohttp, requests, rich | Rest kommt in ein eigenes venv |
| Projektordner leer, kein git | Skill-Repo wird hier neu angelegt |

## Ziele / Nicht-Ziele / Anti-Ziele

**Ziele**
- Ein Befehl liefert in unter ~20 s eine lesbare Geräteliste mit Name, IP, Hersteller, erkannter Klasse und „steuerbar: ja/nein/nach Pairing“.
- Für die Tier-1-Klassen (unten) funktioniert Steuerung aus dem Chat heraus; Pairing wird geführt.
- Läuft in fremden Netzen ohne Fritz!Box und ohne Admin-Rechte (Fritz und Npcap sind optional).
- Gefundene und gepairte Geräte werden gemerkt, damit der zweite Aufruf sofort steuert.
- Für unbekannte Geräte zeigt der Skill, was sie ankündigen (mDNS/SSDP/offene Ports), statt zu schweigen.

**Nicht-Ziele (v1)**
- Keine GUI, keine Dauer-Automationen, kein Home-Assistant-Ersatz.
- Keine Cloud-Konten des Herstellers verwalten (wo lokale Steuerung einen Cloud-Token braucht, wird der Weg erklärt, nicht automatisiert).

**Anti-Ziele**
- Kein Brute-Force, kein Ausprobieren von Standardpasswörtern, keine Exploits, kein Umgehen von Pairing. Scan nur im eigenen Netz; SKILL.md sagt das ausdrücklich.

## Architektur

```
remote-control-everything/            # Skill = Repo-Root (D:\Claude Projects\Remote Control Everything\remote-control-everything)
├── SKILL.md                          # Ablauf für Claude, <300 Zeilen
├── README.md, LICENSE (MIT)
├── scripts/
│   ├── bootstrap.py                  # legt .venv an, installiert requirements-core.txt, prüft Firewall-Hinweise
│   ├── rce.py                        # CLI-Einstieg: discover | identify | capabilities | pair | do | inventory
│   ├── requirements-core.txt         # zeroconf, rich, httpx, mac-vendor-lookup (Offline-OUI), typer
│   ├── requirements-<adapter>.txt    # je Adapter, wird erst bei Bedarf installiert (mit Rückfrage)
│   └── rce/
│       ├── discovery/                # arp_table.py, ping_sweep.py, mdns.py, ssdp.py, fritz_tr064.py (optional)
│       ├── identify.py               # Fingerprint-Regeln → (klasse, confidence, hinweise)
│       ├── inventory.py              # ~/.rce/devices.json: Geräte, Pairing-Tokens, letzte IP
│       ├── adapters/                 # ein Modul pro Klasse, gemeinsames Interface
│       │   ├── base.py               # Adapter(capabilities, pair, do, status), Result-JSON
│       │   ├── wol.py, cast.py, androidtv_remote.py, samsung_tizen.py, lg_webos.py, hue.py,
│       │   ├── shelly.py, kasa.py, sonos.py, denon.py, dlna.py, roborock.py, ...
│       └── output.py                 # rich-Tabelle für Menschen + --json für Claude
├── references/
│   ├── protocols.md                  # Steckbrief je Klasse (Discovery-Signatur, Pairing, Fähigkeiten, Quellen)
│   ├── fingerprints.md               # Erklärung der Erkennungsregeln, wie man eine neue hinzufügt
│   └── adding-an-adapter.md          # Anleitung für Beitragende
└── evals/                            # Testfälle im skill-creator-Format
```

**Discovery-Strategie (parallel, ~10 s Budget):**
1. ARP-Tabelle lesen (`Get-NetNeighbor`/`arp -a`, auf Linux/macOS `ip neigh`/`arp -a`) – sofort, kostenlos.
2. Ping-Sweep des eigenen /24 via `asyncio` + System-`ping` (kein Admin nötig), füllt ARP-Tabelle für MACs.
3. mDNS-Browse (zeroconf) auf eine Liste bekannter Service-Typen + `_services._dns-sd._udp` Enumeration.
4. SSDP `M-SEARCH ssdp:all` mit purem UDP-Socket, Device-Description-XML abrufen (liefert manufacturer/modelName wie beim MagentaTV-Fund).
5. Optional Fritz TR-064 `Hosts` (nur wenn Gateway TR-064 anbietet; Login nur, wenn Nutzerin Zugangsdaten gibt).
6. Zusammenführen pro MAC/IP; Hersteller aus Offline-OUI-Datenbank.

**Identifikation:** Regelliste in `identify.py` (Reihenfolge: SSDP-Modell > mDNS-Service > OUI+Ports > Hostname-Muster). Jede Regel liefert Klasse + Confidence + „welcher Adapter“. Unbekannt → Klasse `unknown` mit Rohdaten.

**Adapter-Interface:** `capabilities() -> list[Action]`, `pair(ctx) -> Token|None` (interaktiv, Claude leitet die Nutzerin), `do(action, **args) -> Result`, `status()`. Alles liefert JSON, damit Claude es direkt lesen kann; `rich` nur für die Tabelle.

**SKILL.md-Ablauf für Claude:**
1. `bootstrap.py` falls `.venv` fehlt.
2. `rce.py discover --json` → Tabelle zeigen, nummeriert.
3. Nutzerin wählt → `rce.py capabilities <id>`; wenn Pairing nötig: `rce.py pair <id>` und Nutzerin durch PIN/Knopfdruck führen.
4. Aktionen: `rce.py do <id> <action> [args]`; natürliche Sprache („leiser“, „Netflix“) auf Actions mappen.
5. Unbekannte Geräte: Rohdaten zeigen, `references/protocols.md` konsultieren, ggf. generischen DLNA/HTTP-Versuch anbieten.
6. Sicherheitsregeln (eigenes Netz, Pairing nie umgehen, Tokens lokal in `~/.rce`).

## Protokoll-Bibliothek (Rechercheergebnis, Stand 26.11.2026)

Vollständige Steckbriefe mit Quellen landen in `references/protocols.md`. Hier die Entscheidungen.

### Tier 1 – rein lokal, kein Cloud-Konto (v1, alle Adapter)

| Klasse | Bibliothek | Discovery-Signatur | Pairing | Power-on |
|---|---|---|---|---|
| Wake-on-LAN (PC, TV, AVR) | `wakeonlan` 4.0 | MAC aus ARP/Fritz | – | Magic Packet, Hinweis auf BIOS/NIC-Einstellung |
| Google Cast / Chromecast-TV | `PyChromecast` 14.1 | mDNS `_googlecast._tcp.local.` | – | kein Power-Konzept; TV wacht via CEC beim Casten |
| Android TV / Google TV (MagentaTV ONE) | `androidtvremote2` 0.3.3 | mDNS `_androidtvremote2._tcp.local.`, Ports 6466/6467 | 6-stellige PIN am TV, TLS-Client-Zertifikat speichern | POWER-Key bei Netzwerk-Standby, sonst WoL |
| Samsung Tizen | `samsungtvws` 3.0.7 | SSDP `urn:samsung.com:device:RemoteControlReceiver:1`, REST `:8001/api/v2/` | Erlauben-Popup am TV, Token speichern | KEY_POWER aus, WoL an (modellabhängig) |
| LG webOS | `bscpylgtv` (async, läuft auf 3.11) | SSDP `urn:lge-com:service:webos-second-screen:1`, WS 3000/3001 | Bestätigen am TV, `client_key` speichern | nur WoL, TV-Option „Einschalten über WLAN“ nötig |
| Philips Hue | `aiohue` 4.9 | mDNS `_hue._tcp.local.`, `GET /api/config` | Link-Taste drücken, dann App-Key holen (30 s) | immer an |
| Shelly Gen1/Gen2 | eigener dünner HTTP/RPC-Adapter (aioshelly braucht Py≥3.12) | mDNS `_shelly._tcp.local.`, `_http._tcp` Name `shelly*` | optionales Gerätepasswort | immer an |
| Tasmota | plain HTTP `/cm?cmnd=` | kein mDNS → HTTP-Probe `/cm?cmnd=Status%200` | optionales Web-Passwort | immer an |
| ESPHome | `aioesphomeapi` | mDNS `_esphomelib._tcp.local.`, TCP 6053 | `noise_psk` aus Geräte-YAML | immer an |
| Sonos | `soco` 0.32 | SSDP `ZonePlayer:1`, mDNS `_sonos._tcp.local.` | – | immer an |
| Denon/Marantz/HEOS | `denonavr` 1.3 | SSDP MediaRenderer + manufacturer Denon/Marantz, mDNS `_heos-audio._tcp.local.` | – | HTTP nur bei „Network Control: Always On“, sonst WoL |
| Generisches DLNA/UPnP | `async_upnp_client` 0.46 | SSDP `MediaRenderer:1/2/3` | – | – |
| Roomba (klassisch, fw 2.x) | `roombapy` 2.0 | UDP 5678 `irobotmcs`, mDNS Name `irobot-*` | Home-Taste halten bis WLAN-LED blinkt, Passwort auslesen | immer an |
| Windows-PC | WoL + optional `pywinrm`/SSH | Ports 3389/445/5985, Hostname `.local` | Windows-Anmeldedaten | WoL |

### Tier 2 – lokal steuerbar, aber einmaliger Hersteller-Login oder PIN-Konto (v1)

| Klasse | Bibliothek | Discovery | Einmal-Schritt |
|---|---|---|---|
| Apple TV / HomePod | `pyatv` 0.16 | mDNS `_mediaremotetv`, `_companion-link`, `_airplay` | PIN am Apple TV je Protokoll |
| Fire TV | `androidtv` 0.0.75 (ADB, Maintainer inaktiv) | ADB 5555, mDNS `_amzn-wplay._tcp` | ADB-Debugging einschalten, „Immer erlauben“ |
| Sony Bravia REST | `pybravia` | SSDP `ScalarWebAPI:1` | PSK im TV setzen oder PIN |
| TP-Link Kasa/Tapo | `python-kasa` 0.12 | UDP 9999 / 20002 Broadcast | neuere Geräte: TP-Link-Konto (Nutzerin tippt im Terminal, nie im Chat) |
| Roborock | `python-roborock` 7.37 | lokal TCP 58867, Geräteliste + `local_key` aus Cloud | einmal Roborock-Login für `local_key`, danach lokal |
| Xiaomi/Dreame miIO | `python-miio` (stabil 2022, Risiko) | UDP 54321, mDNS `_miio._udp.local.` | Token via `miiocli cloud` |
| Playstation 4/5 | `playdirector` (nur Wake/Standby) | UDP 987 / 9302 Search | PSN-Login + 8-stellige PIN an Konsole |
| Xbox | `xbox-smartglass-core` (archiviert 2020, nur Power) | SmartGlass Discovery Broadcast | Live-ID der Konsole |

### Tier 3 – nur erkennen und erklären (kein Adapter in v1)

Ecovacs Deebot (reine Cloud, Lib auf Windows defekt), Amazon Echo (nur Port 55443, keine lokale API), Matter/Thread (braucht `matterjs-server` unter Node, Commissioning per BLE), iRobot Prime/V4, Drucker/NAS (werden benannt, nicht gesteuert).

### Fingerprint-Datenquelle

Die Home-Assistant-Tabellen `homeassistant/generated/zeroconf.py` und `generated/ssdp.py` (Apache-2.0) sind die vollständigste Zuordnung mDNS/SSDP → Gerätetyp. Sie werden als Daten nach `scripts/rce/fingerprints/ha_*.json` übernommen (mit Lizenzhinweis), nicht als Abhängigkeit. Offline-Hersteller aus `mac-vendor-lookup` (bündelt IEEE-OUI). Hinweis in der Ausgabe, wenn eine MAC randomisiert ist (zweites Hex-Zeichen 2/6/A/E) und daher kein Hersteller bestimmbar.

### Technische Konsequenzen

- Python ≥3.11 reicht für Kern + alle gewählten Adapter; `bootstrap.py` meldet, wenn ein optionaler Adapter neuere Python-Version bräuchte.
- Kein scapy/Npcap: Ping-Sweep (`asyncio` + System-`ping`, 254 Hosts parallel, ~3 s) füllt die Neighbour-Tabelle; MACs via `arp -a` (Windows/macOS) bzw. `ip neigh` (Linux) parsen.
- SSDP eigener UDP-Socket + Device-Description-XML (Beispiel MagentaTV lieferte `manufacturer`/`modelName` direkt).
- Zugangsdaten/PINs: der CLI-Pairing-Befehl fragt interaktiv im Terminal; SKILL.md weist Claude an, Passwörter nie im Chat anzunehmen oder zu wiederholen. Tokens liegen in `~/.rce/devices.json` (nur Nutzerrechte).
- Stale Libraries (miio, pyremoteplay, xbox-smartglass, androidtv) werden in `protocols.md` als „Risiko“ markiert; Adapter kapseln sie, damit sie austauschbar sind.

## Umsetzungsphasen

1. **Gerüst + Discovery** – `git init`, Skill-Ordner `rce/`, `bootstrap.py` (venv, Kernpakete), `discover`/`identify`/`inventory`, rich-Tabelle + `--json`. HA-Fingerprints als JSON übernehmen. Abnahme: Scan im Heimnetz zeigt Fritz!Box (router), MagentaTV ONE (android_tv + cast), Echo Show (amazon_echo, nicht steuerbar), Linux-Host, Android-Handy; Laufzeit < 20 s.
2. **Pairing-/Login-Infrastruktur + erste Adapter** – `base.py`, Hintergrund-Pairing mit PIN-Datei, `login` mit getpass + keyring, `devices.json` mit Rechten. Adapter WoL, Cast, Android-TV-Remote am echten Gerät durchtesten (PIN-Flow, Power, Netflix starten, Lautstärke).
3. **Restliche Tier-1- und Tier-2-Adapter** – nach Steckbriefen, jeder mit `capabilities`, `--dry-run` und pytest gegen gemockte Antworten; brüchige Libs mit Degradierung. Windows-PC-Adapter mit festem Set + `run`.
4. **SKILL.md + references (Englisch)** – Ablauf, Bestätigungsregeln (Passwörter, `run`, shutdown), Protokoll-Steckbriefe mit Quellen, `adding-an-adapter.md`, README, LICENSE, NOTICE.
5. **Evals + Veröffentlichung** – 3 Testprompts (Scan; „mach den Fernseher an und starte Netflix“; unbekanntes Gerät erklären), skill-creator-Loop mit Viewer, Description-Optimierung, Symlink/Kopie nach `~/.claude/skills/rce`.

## Verifikation

- `python scripts/rce.py discover --json` im Heimnetz: alle sechs bekannten Hosts erscheinen, MagentaTV als `android_tv` (Cast + Remote), Echo als `amazon_echo` (nicht steuerbar), Fritz als `router`.
- `rce.py pair tv` zeigt PIN auf dem Fernseher; `rce.py do tv power_off` / `launch netflix` wirken sichtbar.
- Scan ohne Fritz-Adapter (Flag `--no-fritz`) liefert weiterhin Namen über mDNS/SSDP.
- Evals aus Phase 4 laufen mit und ohne Skill; Viewer wird gezeigt.

## Entscheidungen der Nutzerin (getroffen)

- Befehl/Ordner: **`/rce`**; Skill-Ordner `D:\Claude Projects\Remote Control Everything\rce`, Beschreibung nennt „Remote Control Everything“.
- Umfang v1: **Tier 1 + Tier 2** (Tier 2 wird nach Steckbrief gebaut und per Dry-Run/Unit-Test geprüft, da hier kein Gerät vorhanden).
- Installation: **automatisch** – `bootstrap.py` legt `.venv` an und installiert Kernpakete mit Hinweis; Adapter-Pakete erst bei Bedarf nach Rückfrage.
- Sprache der Skripte: Python. Zielgruppe: Veröffentlichung.
- **Sprache aller Artefakte: Englisch** (SKILL.md, README, references, CLI-Texte). Claude spricht im Chat die Sprache der Nutzerin.
- **PC-Adapter: beliebige Befehle** per WinRM/SSH auf eigenen Rechnern. Dafür gilt in SKILL.md eine Bestätigungsregel: Claude zeigt jeden Befehl wortwörtlich und wartet auf ein Ja, bevor `rce.py do <pc> run -- <cmd>` läuft; Standardaktionen (wake, shutdown, reboot, lock, sleep, status) brauchen das nur bei shutdown/reboot.
- **PINs im Chat erlaubt:** Codes, die ein Gerät anzeigt (TV-PIN, Hue-Link-Taste, PS-Link-Code), sind einmalig und dürfen als Argument übergeben werden. **Konto- und Gerätepasswörter nie im Chat**: dafür ruft die Nutzerin selbst `rce.py login <adapter>` in ihrem Terminal auf; SKILL.md verbietet Claude, Passwörter anzunehmen oder zu wiederholen.

## Entscheidungen aus dem Bauleiter-Check (meine Festlegungen)

1. **Pairing-Prozessmodell.** Einige Protokolle verlangen, dass die Pairing-Sitzung während der PIN-Eingabe lebt (Android TV Remote: gleiche TLS-Sitzung; Hue: 30-s-Fenster). Daher: `rce.py pair <id>` startet einen abgekoppelten Hintergrundprozess, der das Pairing auslöst und bis 120 s auf eine PIN-Datei `~/.rce/pending/<id>.pin` wartet; `rce.py pair <id> --pin 123456` schreibt sie. Beide Aufrufe sind für Claude normale, kurze Bash-Kommandos. Status via `rce.py pair <id> --status`. Protokolle ohne PIN (Samsung Erlauben-Popup, LG) nutzen denselben Mechanismus mit Timeout statt PIN.
2. **Cloud-Login (Tier 2) wird automatisiert, aber nur im Nutzer-Terminal.** `rce.py login roborock|kasa|miio|psn` fragt per `getpass`, holt über die Bibliothek den lokalen Schlüssel/Token und speichert **nur diesen**, nie das Passwort. Nicht-Ziel präzisiert: der Skill verwaltet keine Cloud-Konten, er nutzt die Cloud einmalig zum Schlüsselabruf. 2FA/Captcha-Fehler werden mit Hinweis auf den manuellen Weg (`protocols.md`) abgefangen.
3. **Speicherung.** Gerätetokens, Client-Zertifikate und `local_key`s in `~/.rce/devices.json` (Datei wird unter Windows per `icacls` auf den Nutzer beschränkt, unter POSIX `0600`). Gerätepasswörter (Shelly, Tasmota, Fritz!Box, Windows-WinRM) über das Paket `keyring` im OS-Credential-Store; wenn kein Keyring verfügbar, jedes Mal fragen, nie Klartext-Fallback.
4. **Brüchige Tier-2-Bibliotheken** (`xbox-smartglass-core`, `playdirector`, `python-miio`, `androidtv`): Adapter kapseln den Import; scheitert `pip install` oder der Import, degradiert der Adapter zu „erkannt, Anleitung anzeigen“ und meldet das in der Tabelle. Abnahme Tier 2 = Steckbrief + bestmögliche Umsetzung + Unit-Test gegen gemockte Antworten, nicht acht garantiert laufende Adapter.
5. **Subnetz** aus Interface-Maske, nicht fest /24; bei mehreren aktiven Interfaces wird das mit Default-Gateway gescannt, Rest per `--interface` wählbar. Linux/macOS best effort (ARP-Parsing abstrahiert), getestet wird Windows.
6. **Lizenz** MIT für den Skill; HA-Fingerprint-Daten mit Apache-2.0-Hinweis in `NOTICE`.
