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
Familien-Datenspeicher, keine Admin-Credentials, keinen beliebigen Ziel-URL.
Natürliche Sprache wird ausschließlich im freigegebenen lokalen Modellkontext
verstanden; private Familienwerkzeuge und externe Werkzeuge werden nicht
im selben Agenten-Gesprächskontext zugelassen.
Bei unklarem Schreibausgang wird einmal der vorhandene Operationsstatus
gelesen, der POST wird nicht wiederholt. Ein noch nicht beobachteter Beleg
beweist keinen fehlgeschlagenen Schreibvorgang. Bei unklarem Ausgang nennt
NABU die Operations-ID; vor einer neuen Anlage den Eintrag prüfen.

Der native lokale Assist-Pfad nutzt die bestehende HA-Konto- und
Sitzungsprüfung, freigegebene Pipeline, lokale STT und gegebenenfalls Piper.
Geteilte Satelliten bleiben ausgeschlossen. Die nachfolgenden explizit mit
„Familiengewebe“ eingeleiteten strukturierten Altbefehle bleiben für erweiterte
Operationen verfügbar. Alle Schreibbefehle erzeugen nur Vorschläge:

- Familiengewebe Tagesplan morgen
- Familiengewebe Termine
- Familiengewebe Aufgaben
- Familiengewebe Einkaufsliste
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
Wiederherstellen und Zurücksetzen verwenden das ursprüngliche Vorkommensdatum.
Ohne sichtbare eindeutige Serie ist die strukturierte Serviceoberfläche mit
exakter ID erforderlich.

### Freie Alltagssprache: ein lokales Modell und gemeinsamer Vorschlagsvertrag

Die bisherige natürliche Regex-Grammatik und der doppelte Slot-Filler sind
entfernt. Nur in einer ausdrücklich zugelassenen persönlichen lokalen
Assist-Pipeline steht dem vorhandenen Ollama-Modell das Werkzeug
`nabu_web__family_propose` zur Verfügung. Kein zusätzlicher Interpretations-
Modellaufruf vor dem normalen NABU-Gespräch. Es ist an HA-Benutzer, Pipeline,
Sitzung und lokale Agentenidentität gebunden; ein geteiltes Mikrofon oder eine
nicht authentisierte Sitzung erhält keine private Familienverarbeitung.

Das Werkzeug schickt ausschließlich den strukturierten Modellvorschlag an
den bereits existierenden authentisierten Familienweber-Endpunkt:
`POST /api/v1/calendar-assistant/`, `action=proposal`, `schema_version=1`,
`reference_day`, `proposal`. Derselbe fachliche Vorschlagsvalidator wie im
Familienbutler liefert die typisierte Antwort mit
`write_authorized=false`. Dieser Request verändert keinen Familienbestand und
erstellt keinen Operationsbeleg. Bei einem älteren oder nicht erreichbaren
Server wird nicht auf die frühere natürliche Schreibgrammatik zurückgefallen.
**Integrationsreihenfolge:** Zuerst muss Familiengewebe PR #88 mit dem
Vorschlagsvertrag geprüft und tatsächlich serverseitig verfügbar sein; erst
danach kann NABU PR #31 mit der freien Sprache aktiviert werden.

Suchen bleiben reine Leseoperationen. Der private Sprachzugang nutzt ohne
explizite Sichtbarkeitswahl nur die gemeinsamen Einträge; eigene private oder
alle sichtbaren Einträge brauchen einen ausdrücklich gewählten Vorschlag.
Ein ausdrücklich angegebener Tag für Termine oder Aufgaben ohne Zeitraum
bedeutet genau diesen Tag, nicht still eine Woche oder alle offenen Aufgaben.
Der Aufgabenfilter (`from`, `days`) gilt serverseitig vor der Trefferbegrenzung;
ohne Datum bleibt die Aufgabenliste unverändert. Datierte Aufgabenänderungen
suchen genau den angegebenen Fälligkeitstag; datierte Einkäufe erfordern eine
Rückfrage. Abweichende Serverprojektionen werden abgewiesen.
Die Antwort kennzeichnet die tatsächlich verwendete Sichtbarkeit. Schreibvorschläge werden anhand des vorhandenen Mitglieder-
Zugangs, eines eindeutigen Ziels, Revision und Operations-ID vorbereitet;
erst nach **einem getrennten, exakt gesprochenen „bestätigen“** im selben Konto,
derselben Pipeline und derselben Unterhaltung, innerhalb von 60 Sekunden, wird
genau dieser gebundene Payload ausgeführt. Nur die unmittelbar nächste Äußerung
dieser Sitzung ist zur Bestätigung berechtigt; jede andere Äußerung verwirft
den Vorschlag. „abbrechen“ oder „nein“ meldet die Verwerfung. Modelle dürfen
nicht selbst bestätigen. Die Vorschau wird aus dem kanonischen Payload bzw.
dem tatsächlich aufgelösten Ziel erzeugt, nicht aus einem separaten
Zusammenfassungstext. Natürlichsprachliche Löschung einer Terminserie ist
nicht möglich: Für die ganze Serie bzw. ein einzelnes Vorkommen gibt es die
bereits vorhandenen expliziten Befehle. Ein ausdrücklich mit Familiengewebe
begonnener, nicht unterstützter Befehl wird nicht an das Modell weitergereicht. Bei TTS wird die kanonische
Vorschau aus dem Vorbereitungsergebnis gesprochen. Text-only muss die
kanonische Vorschau nachweislich exakt darstellen, sonst bleibt die Aktion
unzulässig. Die temporäre Bestätigung nutzt den vorhandenen Sitzungsstore,
keine zweite dauerhafte Aufgabenliste. Native fest benannte Leseabfragen und
der strukturierte `family_assist`-Dienst bleiben erhalten.

Die Tests für den Transportvertrag, die Einmaligkeit/Widerruflichkeit der
Bestätigung, die zugelassene Pipeline und die Kontextgrenzen ersetzen keine
unabhängige Produktionsabnahme des lokalen Modellverständnisses. Die früheren
natürlichsprachlichen Negations-/Mehrdeutigkeitsbeispiele werden im
Familiengewebe gegen das reale gemeinsame Qwen-Modell geprüft. Nicht erneut
erfolgreich getestete Mikrofon-/TTS- und Modelldialoge bleiben offen.

Lokaler Nachweis mit echter HA-Version 2026.12.2, zwei isolierten Prozessen
und künstlichen Mitgliederdaten: authentisierte Familienservices, neue
FamilyProposal-Registrierung, Fremdkonto-, externe und doppelte Aufrufe
abgewiesen; ausschließlich read-only Vorschau (Job `150adb9988e5`, Receipt
`03c43b9924904399b55fef3eeb178314553e3233834f07013ba3225f75ac58b2`).
Der echte TLS-Test auf dem Host bestand separat (Job `aef04d64baf6`,
8 Tests, da das vorhandene HA-Docker-Image kein openssl enthält).

Echter lokaler Modelltest mit dem vorhandenen NABU-Publikprompt und dem
exakten AST-Schema des Familienwerkzeugs (Qwen-Digest
`b6568abff17dd9045931cc29ca50fce45ab372ab55656961b0bd328b6068ba72`,
`think=true`, 16384 Kontext): zunächst 9/10, da „gemeinsame Termine morgen“
ohne Sichtbarkeit und Zeitraum vorgeschlagen wurden (Job `df67c8b149c8`).
Nach der engeren Standardprojektion und Werkzeugbeschreibung bestanden
12/12 effektive Fälle, einschließlich gemeinsamer, privater und gesamter Sicht,
Datum, Erstellung und Nicht-Aufträgen (Job `e54b022549b1`, Receipt
`4c11e595e13d0aebe6bc559304df9c01ec638e2ece1ad42a23a575cdcef9f40e`).
Beim unvollständigen widersprüchlichen Sichtbarkeitswunsch wählte das Modell
zunächst einen gemeinsamen Vorschlag; der Validator forderte fehlende Angaben
an. Das ist keine Garantie für vollständige semantische Erkennung. Die Probe
führt keine Werkzeuge aus, enthält keine privaten Daten und ersetzt nicht die
persönliche Geräte-/TTS-Abnahme.

Aktive Konfiguration, kontoübergreifende Negativtests am realen privaten
Endpunkt sowie eine tatsächlich gehörte Sprachantwort und ein fachlicher
Readback sind getrennte Produktivabnahmen.
