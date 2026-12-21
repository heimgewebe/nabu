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

## Persönliche Vollassistenz (separates Opt-in)

Der bisherige gemeinsame Lesezugriff behält seine eigenen read-only Gerätekennungen.
Unter `nabu_web.family.full_members` werden ausschließlich ausdrücklich
freigegebene HA-Benutzer-IDs auf eigene Familiengewebe-Gerätekennungen mit
Scope `personal_full` abgebildet. `members` bleibt die getrennte
gemeinsame Lesematrix (darf bei ausschließlich persönlicher Nutzung leer sein).
Beispiel für die Konfiguration, keine echten Geheimnisse:

```yaml
family:
  origin: https://familiengewebe.example
  members: {}
  full_members:
    HA_USER_ID:
      login: !secret family_full_login
      password: !secret family_full_password
  pipelines:
    - LOCAL_PRIVATE_PIPELINE_ID
  tts_engines:
    - tts.piper
```

Die Zugangsdaten müssen im vorhandenen Familiengewebe-Geräteverfahren erzeugt,
dem richtigen persönlichen Mitglied zugeordnet und separat widerrufbar sein.
NABU erzeugt keine Gerätekennungen. Eine gemeinsame oder persönliche
Widget-Kennung darf nicht für Vollassistenz umgewidmet werden.

Der authentifizierte HA-Service `nabu_web.family_assist` nimmt die
Fachoperationen des bestehenden Endpunkts `/api/v1/calendar-assistant/`
entgegen:

| Art | Lesen | Schreiben |
| --- | --- | --- |
| event | search, get, day_plan, operation | create, update, remove, cancel, restore, edit_occurrence, reset_occurrence |
| task | search, get, operation | create, update, remove, completion, claim, release, prepare |
| shopping | search, get, operation | create, update, remove, completion |

Der persönliche Tagesplan nennt offene Rückmeldungen bis zum abgefragten
Tag vor den übrigen Listen. Er nennt Titel und Antwortdatum, ohne
Mailinhalte vorzulesen. Fehlt die Gruppe bei älteren Servern, bleiben die
übrigen Angaben nutzbar. Die gemeinsame Widget-Abfrage bleibt unverändert.

Anlage verlangt explizite Sichtbarkeit und eine Operations-UUID; Änderung
zusätzlich die eindeutige Objekt-ID und gelesene Revision. Vorbereitung
bindet die Termin-ID, dessen Revision, Titel, Vorlauf und die vom Termin geerbte Sichtbarkeit.
Fachfeldregeln, Eigentum, Haushaltssichtbarkeit und Transaktionen bleiben
ausschließlich beim Familiengewebe-Backend. Es gibt keinen lokalen
Familien-Datenspeicher, keine Admin-Credentials, keinen beliebigen Ziel-URL,
keine Weiterleitung an einen allgemeinen Modell- oder Webtool-Kontext.
Bei unklarem Schreibausgang wird einmal der vorhandene Operationsstatus
gelesen, der POST wird nicht wiederholt. Ein noch nicht beobachteter Beleg
beweist keinen fehlgeschlagenen Schreibvorgang. Bei unklarem Ausgang nennt
NABU die Operations-ID; vor einer neuen Anlage den Eintrag prüfen.

Der native lokale Assist-Pfad nutzt die bestehende HA-Konto- und
Sitzungsprüfung, freigegebene Pipeline, lokale STT und gegebenenfalls Piper.
Geteilte Satelliten bleiben ausgeschlossen. Explizite Befehlsformen:

- Familiengewebe Tagesplan morgen
- Familiengewebe Termine
- Familiengewebe Aufgaben
- Familiengewebe Einkaufsliste
- Setze Milch auf unsere Einkaufsliste
- Familiengewebe private Aufgabe anlegen Fahrrad prüfen
- Familiengewebe gemeinsamen Termin anlegen Werkstatt am 2026-12-13 von 10:00 bis 11:00
- Familiengewebe Aufgabe Fahrrad prüfen erledigen
- Familiengewebe Aufgabe Fahrrad prüfen übernehmen
- Familiengewebe Einkauf Milch ändern Menge 2 Liter
- Familiengewebe ganze Terminserie Werkstatt Suchdatum 2026-12-13 ändern Wiederholung wöchentlich Anzahl 4
- Familiengewebe Terminvorkommen Werkstatt am 2026-12-13 ändern Zeit 10:00 bis 11:00
- Familiengewebe Termin Werkstatt am 2026-12-13 absagen
- Familiengewebe Termin Werkstatt am 2026-12-13 vorbereiten 2 Tage vorher Werkzeug holen

Eine Suche mit mehreren, abgeschnittenen oder nicht exakt passenden
Einträgen wird nicht als Schreibziel verwendet. Nicht unterstützte
explizite Familiengewebe-Sprachbefehle werden ohne Mutation abgewiesen.
Bei Befehlen mit „ganze Terminserie“ und „Suchdatum“ wird ab dem Suchdatum
in der begrenzten Kalenderprojektion nach einer eindeutigen Definition gesucht.
Die Änderung betrifft ausdrücklich die gesamte Serie, nicht nur künftige
Vorkommen. „Ab Datum“ wird nicht als Serienänderung interpretiert.
Unmarkierte Alltagssätze werden nur für freigegebene lokale Vollassistenz-
Konten und Pipelines übernommen. Wiederherstellen und Zurücksetzen
verwenden das ursprüngliche Vorkommensdatum. Ohne sichtbare eindeutige Serie
ist die strukturierte Serviceoberfläche mit exakter ID erforderlich.
Freie mehrdeutige natürliche Sprache und akustische Erkennung sind nicht
allein durch diese expliziten Grammatikformen abgenommen.

Aktive Konfiguration, kontoübergreifende Negativtests am realen privaten
Endpunkt sowie eine tatsächlich gehörte Sprachantwort und ein fachlicher
Readback sind getrennte Produktivabnahmen.
