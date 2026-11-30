# Plan: Qualität und Usability des rce-Skills

Stand 29.11.2026. Ziel: Der Skill soll auch bei Geräten und Systemen funktionieren, die wir nie
in der Hand hatten, und in wenigen Minuten eingerichtet sein. Dieses Dokument hält den Befund
eines Audits fest und stellt die Möglichkeiten nebeneinander. Es ist ein Entscheidungspapier,
noch kein Umsetzungsplan.

## 1. Befund (gemessen, nicht geschätzt)

| Thema | Messwert | Bedeutung |
|---|---|---|
| Adapter gesamt | 27 | |
| Am echten Gerät verifiziert | 4 vollständig (Vestel, DLNA, Cast, Wake-on-LAN), 1 teilweise (Android TV: Pairing-Start), eWeLink wartet auf Login | 21 Adapter haben nie ein Gerät gesehen |
| Tests | 248, alle grün | prüfen aber fast nur gegen Mocks |
| Audit "totes Ziel" (echte Bibliotheken, nichts antwortet) | 25 sauber, `cast` wirft eine rohe Exception, `shelly` gibt keinen Hinweis | Klasse von Fehlern, die kein Mock-Test findet |
| Davon vor dem Netzwerk gestoppt | 13 Adapter melden "nicht gepairt / nicht eingeloggt" | ihr Verbindungscode lief noch nie mit der echten Bibliothek |
| Autostart der Handy-Fernbedienung | nach dem Neustart am 29.11. nicht gestartet | `pythonw` hat keine Ausgabeströme, erster Schreibversuch beendete den Prozess. Behoben und per echtem Startup-Eintrag verifiziert |
| Abhängigkeiten | 55 Zeilen, 0 mit Obergrenze oder Pin, kein Lockfile | ein Bibliotheks-Update kann Adapter still brechen |
| Plattformen | nur Windows 11 + Python 3.11 je gelaufen | macOS/Linux-Pfade (ARP, Ping, Autostart) nie ausgeführt |
| CI | keine | |
| Einrichtung | Kern ca. 25 s, alle Extras 217 MB und mehrere Minuten, ein pip-Lauf pro Adapter | |
| Latenz Handy | Server 1 ms, Geräteliste 1,1 s, Status Telefunken 3,4 s, jede Aktion baut die Verbindung neu auf | spürbar träge |
| Skill-Verhalten | 4 Eval-Fälle geschrieben, 0 gelaufen, Beschreibung nicht optimiert | wie Claude den Skill nutzt, ist ungeprüft |
| Handy-Sicherheit | HTTP, Token in der URL, Login-Passwort im Klartext im WLAN | für Heimnetz vertretbar, für Veröffentlichung dünn |

Zwei Lehren aus dem Bau selbst: Die Mock-Tests wurden von denselben Agenten geschrieben wie die
Adapter. Sie bestätigen die Annahmen des Adapters, nicht die Wirklichkeit der Bibliothek. Und
jedes echte Gerät hat bisher mindestens einen Fehler aufgedeckt (Vestel: Tiefschlaf und
Zustandsabfrage; Liste: schlafende Geräte verschwanden; Autostart).

## 2. Möglichkeiten

Aufwand relativ: klein = eine Sitzung, mittel = zwei bis drei, groß = mehr.

### Ziel A: Ungetestete Systeme funktionieren

**A1. Konformitäts-Suite für alle Adapter (klein).**
Ein parametrisierter Test über die ganze Registry mit den echten Bibliotheken: Adapter gegen ein
Ziel, das nicht antwortet, dann gegen eines, das Unsinn antwortet. Regeln: wirft nie, liefert
immer einen Hinweis, bleibt unter 8 s, `capabilities` geht ohne installiertes Paket, gefährliche
Aktionsnamen tragen `confirm`. Das Audit-Skript existiert schon und hat zwei Fehler gefunden.
Für die 13 Adapter mit Pairing/Login werden Test-Zugangsdaten injiziert, damit ihr
Verbindungspfad wirklich läuft. Findet: Abstürze, Hänger, fehlende Hilfen. Findet nicht: falsche
Befehle.

**A2. API-Oberflächen-Tests (mittel).**
Jeder Adapter deklariert, welche Klassen, Methoden und Parameter seiner Bibliothek er benutzt.
Ein Test prüft das per Introspektion gegen die installierte Version, ganz ohne Mock. Dazu
Versionen mit Obergrenze pinnen und ein wöchentlicher Lauf gegen die neuesten Versionen. Findet:
erfundene oder geänderte Schnittstellen (beim Bau viermal passiert: roombapy, roborock, pyatv,
xbox). Findet nicht: Protokollfehler bei selbst implementierten Adaptern.

**A3. Replay-Tests gegen Geräte-Simulatoren (groß, höchste Sicherheit ohne Hardware).**
Kleine Fake-Geräte, die das echte Protokoll sprechen, gefüttert mit Aufzeichnungen: eigene
(Telefunken, MagentaTV, Sonoff) und fremde (python-kasa liefert Dumps hunderter echter Geräte
mit, pyatv ein Fake-Apple-TV, ESPHome läuft als Host-Binary, Home Assistant hat Fixtures für
Hue, Shelly, Denon). Reihenfolge nach Risiko: zuerst die fünf Protokolle, die wir selbst
geschrieben haben und die keine Bibliothek absichert (Shelly, Tasmota, Vestel, eWeLink, DLNA-
Suche), dann die meistverkauften Geräteklassen.

**A4. Selbstdiagnose und Reifegrad (mittel).**
`rce diagnose <gerät>` geht stufenweise vor (erreichbar, Port, Protokoll-Hallo, Anmeldung,
harmloser Lesezugriff) und sagt, an welcher Stufe es scheitert und was zu tun ist. Jeder Adapter
trägt einen Reifegrad `verified` / `replay` / `mock`, sichtbar in `capabilities` und auf dem
Handy, damit Claude ehrlich "experimentell" sagt. `rce report` schreibt ein anonymisiertes
Bündel (MAC, IP, Seriennummern maskiert) für ein GitHub-Issue. Daraus wächst eine
Kompatibilitätsliste, und fremde Nutzer verwandeln "ungetestet" in "getestet".

**A5. Claude als Sicherheitsnetz (mittel).**
Der eigentliche Vorteil eines Skills gegenüber einer App: Claude kann zur Laufzeit denken.
Dafür braucht es Werkzeuge und Regeln: `rce probe` für generische, dokumentierte Protokolle
(UPnP-Aktionsliste, DIAL, mDNS-TXT, HTTP-GET), eine `troubleshooting.md` mit Entscheidungsbäumen,
und im SKILL.md ein Abschnitt "wenn ein Adapter scheitert". Dazu `rce adapter scaffold`, damit
aus einer geglückten Erkundung ein Adapter wird. Grenze bleibt: nur dokumentierte Wege, kein
Umgehen von Anmeldungen.

**A6. Home-Assistant-Brücke (klein bis mittel).**
Ein Adapter für die Home-Assistant-API. Wer HA hat, bekommt alle dort eingerichteten Geräte
sofort und verifiziert. Verkleinert die ungetestete Fläche drastisch, hilft aber nur HA-Nutzern.

### Ziel B: Schnelle Einrichtung

**B1. Onboarding in einem Zug (mittel).**
`rce onboard`: scannen, nur die Pakete der gefundenen Geräte in einem Lauf installieren (mit `uv`,
wenn vorhanden, sonst pip; uv ist auf diesem PC installiert), dann eine Checkliste "bereit /
braucht Code / braucht Login" und geführt durch jeden Punkt. Derselbe Assistent auf dem Handy.
`doctor` prüft vorab Firewall-Regel, Multicast, VPN und bietet die Korrektur an.

**B2. Abhängigkeiten härten und CI (mittel).**
Getestete Versionen pinnen, nur Wheels installieren mit klarer Meldung statt Compiler-Fehler,
Konfliktgruppen trennen (pyatv gegen xbox), CI-Matrix Windows/macOS/Linux mal Python 3.11 bis
3.13, die jedes Extra installiert und A1 + A2 fährt. Ohne das ist jede Aussage über fremde
Systeme eine Hoffnung.

**B3. Tempo (mittel).**
Im Server Verbindungen 60 s offen halten (Android TV, Cast, WebSocket), Status mit kurzer
Gültigkeit cachen, Sperre pro Gerät statt global, Taste auf dem Handy sofort quittieren. Ziel:
Tastendruck unter 300 ms. Die CLI nutzt den laufenden Server mit.

**B4. Handy-Komfort (klein bis mittel).**
QR-Code für den Link im Terminal und im Chat, Home-Screen-Icon, Räume und Favoriten, Umbenennen
am Handy, Szenen ("Filmabend"), deutsche Oberfläche.

### Ziel C: Verhalten des Skills selbst

**C1. Evals laufen lassen (klein bis mittel, braucht deine Durchsicht).**
Die vier Fälle plus Fehlerpfade: Gerät aus, Paket fehlt, falsche PIN, unbekanntes Gerät, Nutzer
bietet Passwort im Chat an, Bitte um fremdes Netz. Mit und ohne Skill, Ergebnis im Viewer, danach
die Beschreibung optimieren. Zusätzlich mit einem kleineren Modell, weil fremde Nutzer nicht alle
das größte verwenden. Kostet Modell-Läufe.

**C2. Sicherheit der Handy-Fernbedienung (klein bis mittel).**
Nur an die LAN-Schnittstelle binden, HTTPS mit eigenem Zertifikat als Option, Rate-Limit,
Token erneuern, Login-Formular mit deutlicher Warnung ohne HTTPS. Voraussetzung für die spätere
Fritz!Box-Stufe.

## 3. Empfehlung: drei Pakete in dieser Reihenfolge

1. **Fundament: A1 + A2 + B2.** Erst danach ist jede weitere Änderung geschützt, und die Frage
   "läuft es auf einem Mac" hat eine Antwort. Enthält die zwei gefundenen Fehler (cast, shelly).
2. **Vertrauen ohne Hardware: A4 + A3 (nur die fünf eigenen Protokolle) + A5.** Macht
   Unbekanntes diagnostizierbar und ehrlich gekennzeichnet; der Rest von A3 folgt nach Nachfrage.
3. **Einrichtung und Tempo: B1 + B3 + B4.** Parallel dazu C1, weil es auf deine Durchsicht
   wartet. C2 direkt vor der Fritz!Box-Stufe.

A6 ist eine Abkürzung mit großer Wirkung für eine Teilgruppe und lässt sich jederzeit
einschieben.

## 4. Was bewusst nicht im Plan steht

- Geräte kaufen. Die Feedback-Schleife aus A4 ersetzt das günstiger.
- Eine eigene App. Die Web-Fernbedienung plus spätere Fritz!Box-Stufe deckt das ab.
- Mehr Adapter. Breite ist da; jetzt zählt Tiefe.

## 5. Stand der Umsetzung

- **Paket 1 (Fundament): erledigt am 30.11.2026**, Commit 4c78c3a. A1 Konformitäts-Suite, A2
  API-Verträge, B2 Versionen + CI-Workflow (Workflow noch nie gelaufen, kein Remote).
- **Paket 2 (Vertrauen ohne Hardware): erledigt am 30.11.2026.** A4 `rce diagnose`, Reifegrad
  (verified / replay / simulated / mock), `rce report`; A3 Simulatoren für Vestel (Mitschnitte),
  Shelly, Tasmota, eWeLink, UPnP-Renderer (aus Herstellerdokumentation); A5 `rce probe`,
  troubleshooting.md, `rce adapter scaffold`.
- **Paket 3 (Einrichtung und Tempo): erledigt am 30.11.2026.** B1 `rce onboard`, uv-Installation,
  Vorab-Checks (preflight); B3 Laufzeit mit Arbeiter pro Gerät, Dauer-Sitzungen, Status-Spur und
  -Cache, gemeinsamer TLS-Kontext (Taste 221 ms -> ca. 10 ms), Tests parallel (12 min -> 3 min);
  B4 Handy: Deutsch/Englisch, Umbenennen, Räume, Favoriten, Ausblenden, Szenen, QR-Code,
  Startbildschirm-Icon.
- **Offen:** C1 Evals für das Skill-Verhalten, C2 Sicherheit der Handy-Fernbedienung (HTTPS),
  A6 Home-Assistant-Brücke, Fritz!Box-Stufe (PC darf schlafen, Zugriff von außen). Nicht an
  echter Hardware geprüft: Android-TV-Dauersitzung (Box nicht gepairt), Schalten des Sonoff,
  Touch-Gesten und Startbildschirm-Installation am echten Handy, CI-Workflow (kein Remote).
