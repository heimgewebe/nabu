# NABU: gemeinsamer Familiengewebe-Lesezugriff

Optionaler, standardmäßig nicht konfigurierter Leseadapter. Familiengewebe
bleibt alleinige Datenautorität. NABU verwendet den bereits vorhandenen
gemeinsamen Snapshot-Vertrag v1; kein zweiter Datenspeicher, keine neue
Authentifizierungsinfrastruktur, kein LLM-Werkzeug und keine Schreiboperation.

## Einrichtung nach produktiver Familiengewebe-Abnahme

In der privaten Home-Assistant-Konfiguration, **nicht im Git-Repository**:

```yaml
nabu_web:
  family:
    origin: "https://<privater-Familiengewebe-Hostname>"
    members:
      "<authentifizierte-HA-Benutzer-ID>":
        login: !secret family_nabu_device_login
        password: !secret family_nabu_device_password
    pipelines:
      - "<freigegebene-Assist-Pipeline-ID>"
    # Nur nach Prüfung des tatsächlich lokalen TTS-Providers:
    # tts_engines:
    #   - tts.piper
```

Für jedes freigegebene HA-Konto muss der zugehörige Familiengewebe-Benutzer
bewusst einen eigenen, separat widerrufbaren gemeinsamen Widget-Lesezugang
für NABU ausstellen. Dies nutzt die vorhandene unveränderliche Leseberechtigung,
nicht ein vorhandenes Telefon- oder Tablet-Credential und nicht CalDAV.
Keine generische Familienidentität, keine Kontoauswahl aus einem Sprachbefehl.
Ohne explizite Zuordnung, aktiven HA-Benutzer und gültigen Familienzugang
wird der Abruf verweigert. Widerruf bzw. Restore-Invalidierung wirken bei
der nächsten Anfrage. Es wird kein Antwortcache geführt.

Die Origin muss ausschließlich den vertrauenswürdigen privaten HTTPS-Host
bezeichnen; kein Pfad, Redirect oder Klartext-Fallback. Der Adapter nutzt
das reguläre TLS-Vertrauen, ohne Proxy, mit begrenzter Antwortgröße und
Gesamt-Timeout. Die Zuordnung ist eine administrative Vertrauensgrenze;
HA-Administratoren, deren Geheimnisspeicher und Backups sind entsprechend
vertraulich. Keinen produktiven Zugang für Tests ausstellen.

## Nutzerweg

Authentifizierter HA-Dienst `nabu_web.family_read` mit angeforderter
Service-Antwort. Optionale Felder `group`: all/events/tasks/shopping,
`days`: 1/7/31; keine weiteren Felder. Zeitraum beginnt am aktuellen
Berliner Datum. Termine werden gemeinsam und zeitlich begrenzt gelesen,
Aufgaben und Einkauf sind die offenen gemeinsamen Einträge. Keine privaten
Einträge, Beschreibungen, Objekt-IDs oder Zugangsdaten in der Antwort.

Der Abruf setzt `scope=shared` voraus. Erst nach Auslieferung der zugehörigen
Familiengewebe-Unterstützung aktivieren. Ein persönlicher Schlüssel wird
abgewiesen. Es gibt keinen Rückfall auf einen weniger eingeschränkten Abruf.

Explizite Assist-Phrasen (ohne allgemeine LLM-Verarbeitung):
- Was steht heute bei uns an? (heutige Termine und offene Listen)
- Familienkalender morgen / Was steht morgen im Familienkalender?
- Welche Familienaufgaben sind überfällig?
- Was müssen wir noch einkaufen?
- Familienübersicht / Gib mir eine Familienübersicht.
- Familienkalender heute / Was steht heute im Familienkalender?
- Familienkalender nächste sieben Tage / Welche Termine haben wir in den nächsten sieben Tagen?
- Welche Familienaufgaben sind offen?
- Familieneinkaufsliste / Was steht auf der Familieneinkaufsliste? / Was steht auf unserer Einkaufsliste?

Die vorhandene versionsgebundene private Assist-Direktantwort wird
wiederverwendet, auch wenn das Gesprächsgedächtnis nicht aktiviert ist.
Freigegebenes Konto und Pipeline, normale HA-ChatSession-Besitzprüfung,
kein Satellit, keine bestehende Agenten-ChatLog-Verarbeitung. Textausgabe
ist möglich; Sprachausgabe nur mit ausdrücklich zugelassener lokaler
Piper-Engine. Anonyme bzw. registrierte geteilte Sprachsatelliten erhalten
keine Daten. Erkannte, aber nicht autorisierte Phrasen werden nicht an
einen Agenten weitergereicht. Keine automatische Speicherung dieser
Antworten im NABU-Gesprächsgedächtnis. HA-eigene Pipeline-Debugdaten
und TTS-Caches bleiben Bestandteil der Vertrauensgrenze.

Die Ausgabe wird deterministisch aus maximal acht Einträgen erzeugt,
mit sichtbarer Unvollständigkeitsangabe. Keine KI-Synthese, keine
Anweisungsausführung aus Termintiteln. Bei Abruffehlern kein erfundenes
Ergebnis. Bei inkompatibler HA-Version bleibt nur der authentifizierte
Dienstabruf.

## Abnahme

Unit- und realer synthetischer Loopback-TLS-Test prüfen Vertrag, Projektion,
fehlendes Vertrauen, Redirect, Widerruf, Größenlimit und Kontenbindung.
Der bestehende netzisolierte HA-E2E-Test prüft zusätzlich tatsächliche
HA-Authentifizierung, Service und privaten Assist-Pfad mit synthetischer
Snapshot-Antwort, fremden Kontoaufruf und unveränderte Gesprächshistorie.
Der separate Familiengewebe-Compose-Test prüft den realen Snapshot-Server.
Dies ist **kein** Nachweis der produktiven Verbindung zwischen beiden
Systemen oder des physischen Mikrofon-/TTS-Weges.

Nach privater Produktivsetzung: bestehendes generationengebundenes
NABU-Paket aktualisieren, freigegebene Kontenzuordnung prüfen, echte
TLS-Verbindung, Text- und Sprachdialoge, Fremd-/Satellitenverweigerung,
Widerruf, Wiederanlauf und Recovery testen. Keine neuen Dienste, Schlüssel
oder permanente Konfiguration für einen noch nicht erreichbaren Server.
