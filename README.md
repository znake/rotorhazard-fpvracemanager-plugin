# FPVOOE Timing Bridge für RotorHazard

Das Plugin verbindet eine RotorHazard-4.x-Instanz (RHAPI 1.7 oder neuer) mit der öffentlichen Zeitnahme-Schnittstelle v1 des FPVOOE Race Managers. Es pollt dort das nächste Assignment, legt in RotorHazard Raceclass, Heat, Piloten und Sitze an, quittiert die Provisionierung und meldet nach `LAPS_SAVE` die Messwerte als Evidence zurück. Der Race Manager behandelt diese Meldung als Kandidaten. Ergebnis, Turnierbaum und Wertung ändern sich erst durch die Entscheidung der Rennleitung.

Das Modell ist Pull: RotorHazard fragt aktiv beim Race Manager an und baut nur ausgehende HTTP-Verbindungen auf. Es gibt keinen eingehenden Port, keinen Webhook und keine Streaming-Verbindung.

## 1. Was das Plugin ist

| Baustein | Rolle |
|---|---|
| RotorHazard 4.x | Misst die Durchflüge, speichert den Lauf und liefert die Rohdaten |
| `fpvoo_timing` | Pollt Assignments, provisioniert Heats, meldet Evidence |
| FPVOOE Race Manager, Timing API v1 | Ist autoritativ für Rennen, Heat, Lineup und Run-Identität; prüft und speichert die Meldung als Kandidat |
| Rennleitung | Akzeptiert, lehnt ab oder lässt erneut fliegen; nur diese Entscheidung erzeugt ein Ergebnis |

Der Server erzeugt pro Provider und aktivem Heat ein Assignment mit `assignmentId`, `runId`, Lineup-Snapshot, `lineupHash` und Ablaufzeit. Das Plugin verarbeitet jede `assignmentId` genau einmal. Danach gehört der Lauf der Rennleitung, nicht dem Plugin.

## 2. Voraussetzungen

| Voraussetzung | Details |
|---|---|
| RotorHazard | 4.5.1 oder neuer; `manifest.json` verlangt RHAPI 1.7 |
| Python | 3.9 oder neuer; das Paket nutzt nur die Standardbibliothek, RotorHazard-Module werden erst in `initialize()` geladen |
| Erreichbare Basis-URL | Absolute `http(s)`-URL des Race Managers, zum Beispiel `https://racemanager.fpvooe.com`; in Produktion HTTPS |
| Zeitnahme-Modus | Im Rennen muss unter „Zeitnahme“ die Option „Externer Timer“ gewählt sein |
| Provider und Token | Ein Zeitnahme-Provider mit gültigem Bearer-Token (`tmg_…`) für dieses Rennen |
| Netzwerk | Ausgehendes HTTP(S) vom RotorHazard-Host zum Race Manager; in Produktion HTTPS, kein Port muss geöffnet werden |

Ein Rennen im Modus „Externer Timer“ braucht mindestens zwei Piloten. Ein Provider-Token gehört zu genau einem Provider und dessen Rennen.

## 3. Installation

1. Den Ordner `fpvoo_timing/` vollständig in das Plugin-Verzeichnis der RotorHazard-Installation kopieren, üblicherweise `<data>/plugins/fpvoo_timing/`. `manifest.json` muss direkt darin liegen.
2. RotorHazard neu starten.
3. Im Log nach der Zeile `FPVOOE bridge started` suchen. Sie erscheint, sobald der Poll-Loop nach `Evt.STARTUP` läuft.

Es sind keine Änderungen am RotorHazard-Kern nötig, und es wird kein eingehender Port geöffnet. Den Zustand schreibt das Plugin in `<data>/fpvoo_timing_state.json`, also in das Datenverzeichnis der Installation und nicht in den Plugin-Ordner; ein Plugin-Update ersetzt den Ordner, nicht diese Datei.

## 4. Konfiguration

Die vier Optionen werden beim Start in RotorHazard registriert. Der Loop liest sie in jedem Zyklus neu; Änderungen greifen ohne Neustart.

| Schlüssel | Abschnitt | Typ | Default | Bedeutung |
|---|---|---|---|---|
| `fpvoo_base_url` | `FPVOOE` | `TEXT` | `""` | Basis-URL des Race Managers, ohne abschließenden Slash; leer deaktiviert den Abruf |
| `fpvoo_token` | `SECRETS` | `PASSWORD` | `""` | Bearer-Token des Providers; leer deaktiviert den Abruf |
| `fpvoo_poll_interval_s` | `FPVOOE` | `BASIC_INT` | `3` | Sekunden zwischen zwei Assignment-Abfragen; wird auf 1 bis 60 begrenzt |
| `fpvoo_enabled` | `FPVOOE` | `CHECKBOX` | `True` | Schalter für Poll und Evidence-Zustellung |

Der Token liegt im Abschnitt `SECRETS`, nicht in `FPVOOE`. Er wird nur im Speicher gehalten und pro Zyklus aus der Konfiguration gelesen. Weder `fpvoo_timing_state.json` noch Logzeilen enthalten den Token; die Transportklasse gibt ihn auch in ihrer Repräsentation nicht aus. Fehlen URL oder Token, loggt das Plugin einmalig `FPVOOE bridge needs a base URL and timing token` und wartet.

## 5. Token anlegen

1. Im Rennen unter „Renn-Infos“ bei „Zeitnahme“ die Option „Externer Timer“ wählen.
2. Im Renn-Admin unter „Zeitnahme-Provider“ einen Provider anlegen. Nur der Anzeigename ist Pflicht; Hersteller, Modell, Firmware und Adapter-Version sind optional.
3. Beim Anlegen oder bei „Token rotieren“ einen Token mit Gültigkeit 7 oder 30 Tage erzeugen. Der Klartext erscheint genau einmal und lässt sich danach nicht wiederherstellen.
4. Den Token sofort kopieren und in RotorHazard unter `fpvoo_token` eintragen.

Pro Provider sind höchstens zwei aktive Tokens erlaubt, damit eine Rotation ohne Unterbrechung möglich ist. „Widerrufen“ entzieht ein Token sofort. Ändert die Rennleitung den Zeitnahme-Modus oder die Community des Rennens, werden alle Tokens dieses Rennens entzogen und offene Läufe ersetzt.

## 6. Ablauf im Rennen

1. Das Plugin ruft alle `fpvoo_poll_interval_s` Sekunden `GET /api/timing/v1/assignments/next` auf. Antwortet der Server mit `204`, gibt es gerade nichts zu tun.
2. Bei einem neuen Assignment provisioniert das Plugin einen Heat in der Raceclass `FPVOOE`. Der Heat heißt `FPVOOE <heatNumber> <runId[:8]>`, zum Beispiel `FPVOOE 7 22222222`. Die Slots des Assignments (0 bis 3) werden auf die gleichnamigen Nodes gesetzt.
3. Das Plugin quittiert die Provisionierung mit `POST /api/timing/v1/assignments/<assignmentId>/ack` und dem Status `provisioned`, inklusive `externalHeatId` und den Sitzen. Erst danach speichert es das Mapping.
4. Die Rennleitung wählt den provisionierten Heat in RotorHazard aus und startet den Lauf. Das Plugin startet nichts und bedient keinen Countdown.
5. Bei `LAPS_SAVE` liest das Plugin den gespeicherten Lauf, baut für jeden Lineup-Slot eine Zeile und postet sie an `/api/timing/v1/assignments/<assignmentId>/evidence` mit `Idempotency-Key`.
6. Im Race Manager erscheint die Meldung als Kandidat. Die Rennleitung prüft sie im Ergebnis-Dialog und akzeptiert, lehnt mit Grund ab oder lässt erneut fliegen.
7. Sobald der aktuelle Lauf abgeschlossen oder ersetzt ist, liefert der nächste Poll den nächsten offenen Lauf. Nach einer Ablehnung bleibt der Lauf offen; ein neu gespeicherter Lauf wird mit einer neuen `savedRaceId` und damit einem neuen Schlüssel gemeldet. Nach einem Re-fly erzeugt der Server eine neue `runId`; der nächste Poll provisioniert dafür einen neuen Heat mit neuem Run-Suffix.

Scheitert die Provisionierung, sendet das Plugin eine `failed`-Quittung mit gekürztem Grund. Kommt diese Quittung an, merkt es sich das Assignment mit `heatId: 0` und `failedReason` und versucht dieselbe `assignmentId` nicht erneut. Die Rennleitung sieht die fehlgeschlagene Quittung und ersetzt den Lauf. Kommt die `failed`-Quittung selbst nicht an, bleibt das Assignment ungemerkt und wird im nächsten Poll erneut versucht.

## 7. Abbildung Assignment auf RotorHazard

| Assignment | RotorHazard |
|---|---|
| Raceclass | `FPVOOE`, wird bei Bedarf angelegt, Heat-Advance-Typ `NONE` |
| Heat | `FPVOOE <heatNumber> <runId[:8]>`, wird über Name und Raceclass gesucht oder neu angelegt, `auto_frequency=False`; ein Heat mit gespeicherten Rennen wird nie wiederverwendet, bei Namenskollision entsteht `… #2` |
| Slot N | Node N; fehlt der Node im Heat, bricht die Provisionierung mit `NODE_MISSING` ab |
| Pilot | Callsign `FRM-<pilotProfileId[:8]>`; vorhandener Pilot wird wiederverwendet, sonst mit `displayName` als Name angelegt |
| Sitz | `slot_alter` mit `ProgramMethod.ASSIGN` auf den ermittelten Piloten |
| Ack-Sitz | `externalSeatId` ist der Node-Index als Text |

Frequenzen werden nur für Slots gesetzt, die im Assignment ein `frequencyMHz` tragen. Geschrieben wird der Eintrag am selben Index im aktiven Frequenzset: `f` auf die Frequenz, `b` auf `R`, `c` auf den passenden Raceband-Kanal. Die Zuordnung lautet 5658 → R1, 5732 → R3, 5843 → R6, 5917 → R8. Liegt die Frequenz außerhalb dieser vier Werte, aber das Assignment nennt Band `raceband`, setzt das Plugin `b` auf `R` und `c` aus `channel`, sofern er zwischen 1 und 8 liegt. Ohne Raceband-Angabe wird nur `f` gesetzt; `b` und `c` bleiben unverändert. Zu kurze Listen im Frequenzset werden bis zum Node-Index mit `0` (Frequenz) beziehungsweise `null` (Band/Kanal) aufgefüllt. Andere Nodes und Ein-/Ausstiegswerte bleiben unverändert.

Das ist ein bewusster globaler Seiteneffekt: Das aktive Frequenzset gehört der RotorHazard-Instanz, nicht dem einzelnen Heat. Die Änderung wirkt daher auf jeden Heat, der danach mit diesem Set geflogen wird. Nach dem Provisionieren ruft das Plugin `broadcast_pilots()`, `broadcast_raceclasses()` und `broadcast_heats()` auf, auch wenn keine Frequenz geändert wurde.

## 8. Messwerte

Das Plugin liest die nicht gelöschten Durchflüge eines Piloten, sortiert sie nach `lap_time_stamp` und wertet `lap_time` als Millisekunden. Die Startart kommt aus dem Race-Format: `start_behavior` ist `StartBehavior.FIRST_LAP` (Integer `1`) bei FIRST_LAP, alles andere gilt als Standardstart.

| Startart | Auswertung |
|---|---|
| Standardstart | Erster Durchflug ist der Holeshot, alle weiteren sind Runden. `totalTimeMs = Summe(lapTimesMs) + holeshotMs` |
| FIRST_LAP | Alle Durchflüge sind Runden, es gibt keinen Holeshot. `totalTimeMs = Summe(lapTimesMs)` |

Weitere Regeln:

- Ein Slot ohne Pilotrun wird als `unobservedSlots` gemeldet und bekommt keine Zeile; der Server markiert ihn mit `UNOBSERVED_SLOT`. Ein vorhandener Lauf ohne nicht gelöschte Durchflüge ergibt eine Zeile mit `lapTimesMs: []` (Zero Pass), ohne Total und ohne Status.
- `declaredPosition` stammt aus der gespeicherten Ergebnistabelle, zuerst über die Pilot-ID, sonst über den Node. Nur ganze Zahlen von 1 bis 4 werden übernommen.
- `declaredStatus` ist ausschließlich `finished`, und zwar nur dann, wenn die Zahl der gewerteten Runden mindestens `lapsPerHeat` erreicht. Das Plugin sendet kein `dnf`, `dns` oder `dsq`.
- Es werden höchstens `lapsPerHeat + 1` Durchflüge bei FIRST_LAP und `lapsPerHeat + 2` Durchflüge inklusive Holeshot beim Standardstart behalten; das ergibt in beiden Fällen höchstens `lapsPerHeat + 1` Runden. Mehr Durchflüge werden nach Zeitstempel abgeschnitten und lösen eine Warnung aus.
- Eine Runde mit `lap_time <= 0` oder über 600.000 ms macht die Zeitangaben der Zeile unbrauchbar: `lapTimesMs`, `totalTimeMs`, `holeshotMs` und `declaredStatus` entfallen, `declaredPosition` bleibt.
- Überschreitet die gebildete Gesamtzeit 1.799.970 ms, entfallen die Zeitangaben ebenfalls; die Zeile bleibt mit Position gültig.
- Fehlende Werte werden weggelassen, nie als `null` oder `0` gesendet. Zeilen stehen in aufsteigender Slot-Reihenfolge.

Der Envelope hat die Form `{"protocolVersion":1,"assignmentId":…,"lineupHash":…,"measuredAt":…,"rows":[…]}`. `measuredAt` ist der UTC-Zeitpunkt der Ableitung.

## 9. Idempotenz und Wiederholung

Der Zustand liegt standardmäßig in `<data>/fpvoo_timing_state.json` im Datenverzeichnis der RotorHazard-Installation. Die Datei wird atomar geschrieben (temporäre Datei, `fsync`, `os.replace`) und hat diese Form:

```json
{
  "version": 1,
  "mappings": {
    "<assignmentId>": {
      "runId": "…",
      "lineupHash": "sha256:…",
      "heatId": 42,
      "heatName": "FPVOOE 7 22222222",
      "slots": [
        {"slot": 0, "pilotProfileId": "…", "rhPilotId": 10, "nodeIndex": 0}
      ],
      "reportedSavedRaceIds": [17],
      "requiredLaps": 3
    }
  },
  "pending": {
    "fpvoo-<assignmentId>-17": {
      "assignmentId": "…",
      "path": "/api/timing/v1/assignments/<assignmentId>/evidence",
      "idempotencyKey": "fpvoo-<assignmentId>-17",
      "body": "{\"protocolVersion\":1,…}",
      "createdAt": "2026-12-08T10:00:00+00:00"
    }
  }
}
```

Der Schlüssel lautet `fpvoo-<assignmentId>-<savedRaceId>`, wobei `savedRaceId` die RotorHazard-Datenbank-ID des gespeicherten Laufs ist. Der Body wird genau einmal aus den Messwerten gebaut und als UTF-8-Text gespeichert. Jeder Wiederholungsversuch sendet dieselben Bytes; ein Neu-Serialisieren findet nicht statt. Eine bereits gemeldete `savedRaceId` wird zusätzlich in `reportedSavedRaceIds` vermerkt und nicht erneut eingereiht. Blockierte Einträge tragen zusätzlich `blockedReason` und werden nicht automatisch erneut gesendet.

Nach `LAPS_SAVE` wird die Evidence sofort eingereiht und zugestellt. Zusätzlich läuft die Zustellung offener Einträge in jedem Poll-Zyklus. Die Antwort wird so behandelt:

| Antwort | Behandlung |
|---|---|
| `2xx` | Zugestellt: `savedRaceId` als gemeldet markieren, Eintrag entfernen |
| `409 EVIDENCE_ALREADY_EXISTS` | Wie zugestellt: markieren und entfernen |
| `409 IDEMPOTENCY_MISMATCH`, `409 ASSIGNMENT_SUPERSEDED`, `409 LINEUP_MISMATCH`, `409 CONFLICT` | Endgültig verworfen, Warnung im Log |
| `404`, `410` | Endgültig verworfen, Warnung im Log |
| `400`, `413`, `415`, `422` | Blockiert: Body bleibt unter `blockedReason` in `fpvoo_timing_state.json`, kein automatischer Retry, Fehler im Log |
| `401`, `403`, `429`, `5xx` | Bleibt offen, neuer Versuch im nächsten Zyklus; `Retry-After` wird beachtet, sonst 7 s; die Schleife stoppt für diesen Zyklus |
| `408`, `425` | Bleibt offen; der nächste Versuch folgt nach dem 7-s-Gate |
| Netzwerkfehler | Bleibt offen, neuer Versuch im nächsten Zyklus |
| Andere `4xx` (zum Beispiel `405`, `414`) | Endgültig verworfen, Warnung im Log |

Ein `409 EVIDENCE_ALREADY_EXISTS` bedeutet, dass der Server den Lauf bereits als Kandidat hat. Das Plugin behandelt das als Erfolg, weil ein erneuter Upload nichts ändern würde. Evidence wird höchstens einmal alle 7 Sekunden versucht (rund 8,5 Uploads pro Minute, unter dem Limit von 10); ein `Retry-After` des Servers verlängert diese Pause.

`fpvoo_timing_state.json` nur löschen, wenn auch die zugehörigen RotorHazard-Daten zurückgesetzt werden. Sonst kann ein alter `heatId` auf einen neu vergebenen Heat zeigen; die daraus gebaute Evidence passt nicht zum aktuellen Assignment und wird vom Server mit `409` oder `410` abgelehnt. Bei einer reinen Plugin-Aktualisierung die Datei behalten. Ist sie beschädigt oder hat sie eine unbekannte Version, startet der Zustandsspeicher nicht; dann Datei sichern, entfernen und RotorHazard neu starten.

## 10. Grenzen

| Grenze | Wert | Quelle |
|---|---|---|
| Poll-Intervall | Default 3 s, akzeptiert und begrenzt auf 1 bis 60 s | Plugin |
| HTTP-Timeout pro Anfrage | 5 s | Plugin |
| Parallele Slots | maximal 4 (Server-Lineup) | API v1 |
| Runden pro Heat | 3 (`lapsPerHeat`) | API v1 |
| Requests pro Provider | 120 pro Minute | API v1 |
| Evidence-Uploads pro Provider | 10 pro Minute | API v1 |
| Evidence-Versuche des Plugins | höchstens einer alle 7 s (ca. 8,5/min), `Retry-After` wird beachtet | Plugin |
| Payload-Prüfungen pro Provider | 30 pro Minute (nutzt dieses Plugin nicht) | API v1 |
| Einzelne Runde | höchstens 600.000 ms | Plugin und API v1 |
| Gesamtzeit und Holeshot | höchstens 1.799.970 ms | Plugin und API v1 |
| Assignment-Gültigkeit | 7.200.000 ms (2 Stunden) | API v1 |
| Token-Gültigkeit | 7 oder 30 Tage, höchstens zwei aktive Tokens | API v1 |
| Evidence-Body | höchstens 1.048.576 Bytes | API v1 |

Das Plugin hat keinen eigenen Rate-Limiter. Bei 3 Sekunden Poll sind das rund 20 Abfragen pro Minute, deutlich unter 120. Evidence wird nur bei gespeicherten Läufen eingereicht. Antwortet der Server mit `429`, wartet das Plugin mindestens 7 s und beachtet ein `Retry-After` des Servers.

## 11. Bewusste Nicht-Ziele

- Keine automatische Annahme von Messungen. Evidence bleibt Kandidat, bis die Rennleitung entscheidet.
- Kein Push, Webhook oder Streaming. Der gesamte Datenaustausch ist Pull.
- Keine Automatisierung von Ablehnung, Re-fly oder Abandon. Das Plugin ruft weder `/abandon` noch `/evidence/validate` auf.
- Keine Steuerung von Countdown, Start, Heat-Auswahl oder Rennablauf in RotorHazard.
- Keine Turnierlogik und keine Heat-Erzeugung über die Raceclass `FPVOOE` und die benannten Heats hinaus.
- Keine Änderung von Lineup, Ergebnissen oder Wertung im Race Manager.
- Kein Offline-Betrieb. Ohne erreichbaren Race Manager werden weder Assignments geholt noch Evidence zugestellt; nur die Evidence-Outbox bleibt lokal erhalten.

## 12. Fehlerbehebung

| Symptom | Ursache und Maßnahme |
|---|---|
| `FPVOOE bridge needs a base URL and timing token` | `fpvoo_base_url` oder `fpvoo_token` ist leer; Werte eintragen |
| `FPVOOE base URL rejected code=INVALID_BASE_URL` | URL ist nicht absolut oder hat kein `http`/`https`; vollständige URL eintragen |
| Poll liefert `401 UNAUTHENTICATED` | Token unbekannt, abgelaufen oder widerrufen; neuen Token erzeugen und `fpvoo_token` aktualisieren |
| Poll oder Evidence liefert `403 TIMING_MODE_DISABLED` | Das Rennen steht nicht auf „Externer Timer“; Modus in den Renn-Infos umstellen, danach neuen Token erzeugen |
| `403 ORIGIN_NOT_ALLOWED` | Tritt nur auf, wenn ein `Origin`-Header gesendet wird. Dieses Plugin sendet keinen; Ursache liegt dann außerhalb des Plugins |
| Evidence wird mit `410` verworfen | Assignment ist abgelaufen; solange der Heat aktiv ist, holt der nächste Poll einen neuen Lauf |
| Evidence wird mit `409 IDEMPOTENCY_MISMATCH` verworfen | Derselbe Schlüssel wurde mit anderen Bytes verwendet; `fpvoo_timing_state.json` nicht bearbeiten, Lauf neu fliegen lassen |
| Evidence wird mit `409 ASSIGNMENT_SUPERSEDED` verworfen | Der Lauf wurde ersetzt; die Rennleitung muss den neuen Lauf fliegen |
| Evidence bleibt mit `blockedReason` liegen | Der Server hat den Envelope mit `400`/`413`/`415`/`422` abgelehnt; der Body ist in `fpvoo_timing_state.json` aufbewahrt, wird aber nicht automatisch wiederholt. Ursache beheben und den Eintrag nach Absprache entfernen |
| Provisionierung scheitert mit `NODE_MISSING` | Der Heat hat den benötigten Node nicht; RotorHazard-Konfiguration prüfen |
| Provisionierung scheitert mit `FREQUENCY_SET_UNREADABLE` | Kein aktives Frequenzset oder unerwartetes Format; Frequenzset in RotorHazard prüfen und neu setzen |
| Heat wird angelegt, aber es kommt keine Evidence | Der Lauf wurde in einem anderen Heat gestartet oder nie gespeichert. Es zählt nur `LAPS_SAVE` eines Laufs, dessen `heat_id` zu einem gespeicherten Mapping passt |
| `fpvoo_timing_state.json` verhindert den Start | Datei ist leer, kein gültiges JSON, Version ungleich 1 oder ein Datensatz ist unvollständig; Datei sichern und entfernen, dann neu starten. Nur zusammen mit den zugehörigen RotorHazard-Daten löschen |
| Evidence bleibt dauerhaft offen | `401`, `403`, `429`, `5xx` oder Netzwerkfehler; Token, Modus und Erreichbarkeit prüfen. Das Plugin wiederholt im nächsten Zyklus mit denselben Bytes |

Nützliche Logzeilen:

- `FPVOOE bridge started`, `FPVOOE bridge stopped`
- `created raceclass FPVOOE`, `created heat …`, `provisioned heat … with … seats`
- `ack assignment=… heat=… status=…`
- `queued evidence assignment=… heat=… race=… rows=…`
- `evidence delivered assignment=… race=… path=…`
- `evidence retry assignment=… status=… code=…`, `evidence dropped assignment=… status=… code=…`
- `slot N produced X crossings; keeping the first Y`
- `laps-save evidence skipped: …`

## 13. Tests

```bash
cd /path/to/rotorhazard-fpvracemanager-plugin
python3 -m unittest discover -s tests -v
```

Der Lauf umfasst 62 Tests in vier Modulen; die beiden Test-Doubles liegen neben den Tests:

| Datei | Prüft |
|---|---|
| `tests/test_evidence.py` | Assignment-Parsing, Pflichtfelder, doppelte Slots, Envelope-Form, striktes JSON ohne `null`, Slot-Reihenfolge, stabile Bytes, Idempotency-Key |
| `tests/test_observations.py` | Holeshot und Runden beim Standardstart, FIRST_LAP, Zero Pass, partielle Runden, gelöschte Durchflüge, ungültige und zu lange Runden, Kürzung, Position 1 bis 4, Node-Fallback |
| `tests/test_state.py` | Round-Trip, Mapping-Suche, Pending bestätigen und verwerfen, atomares Schreiben, Fehler beim Ersetzen, beschädigter Zustand, Token nicht in der Datei |
| `tests/test_end_to_end.py` | Elf Szenarien gegen den strikten Mock: `204`, Happy Path mit Provisionierung/Ack/Evidence-`202`, Retry mit byte-identischem Body und gleichem Key, Zero Pass und partielle Runden, Token-Abwesenheit in Log/State/Requests, negativer Validator, FIRST_LAP, blockierter 400-Body, kein Wiederverwenden eines Heats mit gespeicherten Rennen, terminaler 409-Ack, unbrauchbarer State ohne Absturz |
| `tests/mock_timing_server.py` | Standardbibliothek-HTTP-Server auf `127.0.0.1:0` mit strikter Ack-/Evidence-Prüfung, Idempotenz-Replay, Fehlerinjektion und Request-Journal |
| `tests/fake_rh.py` | In-Memory-RHAPI mit Konfiguration, Raceclass/Heat/Slots, Piloten, aktivem Frequenzset und `save_race` inklusive Pilotruns, Runden und `by_race_time`-Rängen |

Der End-to-End-Test startet den Mock-Server auf einem freien Port und beendet ihn in `tearDown`; er schreibt seine Belege unter `qa/<timestamp>/` bzw. `qa/<szenario>-<timestamp>/` (`requests.jsonl`, `plugin.log`; beim Retry zusätzlich `state.json` und `state-after-503.json`, beim blockierten Upload `state.json`). `qa/` ist wie `HANDOFF-*.md` und `REVIEW-*.md` nicht versioniert.

## 14. Dateien

```text
rotorhazard-fpvracemanager-plugin/
├── fpvoo_timing/
│   ├── __init__.py        # Einstieg, Optionen, Event-Registrierung
│   ├── plugin.py          # Poll-Loop, Assignment-Verarbeitung, ACK
│   ├── transport.py       # urllib-Client, Response, TransportError
│   ├── evidence.py        # Assignment-Parsing, Envelope, Idempotency-Key
│   ├── observations.py    # RotorHazard-Rohdaten → SlotObservation
│   ├── provisioner.py     # Raceclass, Heat, Piloten, Sitze, Frequenzset
│   ├── evidence_flow.py   # Evidence-Queue und Zustellentscheidungen
│   ├── state.py           # atomarer StateStore, Mapping und Outbox
│   └── manifest.json      # Name, Version, required_rhapi_version 1.7
├── tests/
│   ├── test_evidence.py
│   ├── test_observations.py
│   ├── test_state.py
│   ├── test_end_to_end.py
│   ├── mock_timing_server.py
│   └── fake_rh.py
└── README.md
```
