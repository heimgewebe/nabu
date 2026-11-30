# NABU: optionales Gesprächsgedächtnis

## Umfang

Der Speicher verarbeitet die erkannten Eingaben und finalen Intent-Antworten
aus der Assist-Pipeline. Native Intents, Satztrigger und LLM-Antworten nutzen
in Home Assistant 2026.11.2 denselben terminalen `intent-end`-Ereignispfad.
Die Erfassung unterscheidet erfolgreich beendete Intent-Antworten, explizite
Fehler und unvollständige Läufe. Ein Intent-Ergebnis beweist nicht, dass die
Sprachausgabe angekommen ist oder eine Geräteschaltung tatsächlich erfolgte.
Zwischenantworten, Werkzeugargumente, Systemprompts, Fehlerdiagnosen und
Roh-Audio werden nicht gespeichert.

Der Adapter ist **standardmäßig ausgeschaltet**. Er verwendet die tatsächlich
beobachteten Felder der HA-Version 2026.11.2. Weil es keinen allgemeinen
öffentlichen Pipeline-Event-Abonnenten für alle Assist-Läufe gibt, wird die
interne Methode `PipelineRun.process_event` nur bei exakt unterstützter Version
und passender Signatur dekoriert. Originalverarbeitung erfolgt zuerst; die
Speicherarbeit läuft im HA-Executor. Bei inkompatibler HA-Version bleibt die
Erfassung aus, bereits vorhandene Historie ist weiterhin abrufbar.
Keine globale oder versionsblinde Übernahme des HA-Verhaltens.

## Private, explizite Freigabe

In der privaten Home-Assistant-Konfiguration, nicht im Git-Repository:

```yaml
nabu_web:
  memory:
    owners:
      - "<authentifizierte-HA-Benutzer-ID>"
    pipelines:
      - "<freigegebene-Assist-Pipeline-ID>"
```

Nur diese Kombinationen werden gespeichert. Die Eigentümer-ID kommt aus dem
vertrauenswürdigen HA-Kontext, nicht aus Text, LLM-Ausgabe oder einem
Aufrufparameter. Nutzerkonten sind **keine akustische Sprecheridentität**.
Anonyme Satelliten und Geräte ohne eindeutig freigegebenen Benutzerkontext
werden nicht aufgezeichnet. Gemeinsame Nutzung eines eingeloggten Geräts
erfordert eine entsprechende Haushaltsregel und freiwillige Teilnahme.
Keine Registrierung von Stimmprofilen ohne individuelle Einwilligung.

Der lokale SQLite-Speicher liegt unter `.storage/nabu_memory/turns.sqlite3`
im HA-Konfigurationsverzeichnis; Verzeichnis und DB müssen dem
Dienstbenutzer gehören und private Dateimodi haben. Der Adapter schreibt keine Gespräche oder
Sprecherlabels in Git, Chronik, externe LLM-Tools oder Diagnoselogs.
Bestehende HA-/ASR-Debuglogs sind unabhängig davon zu prüfen.
Gespräche bleiben bis zur Löschung erhalten; externe Backups können ältere
Daten enthalten. Eine produktive Sicherungs-/Aufbewahrungsregel ist vor
Aktivierung gesondert zu prüfen.

## Authentifizierter Abruf

Die folgenden HA-Dienste liefern ausschließlich die Historie des tatsächlich
aufrufenden freigegebenen Benutzerkontos. Sie sind keine LLM-Werkzeuge und
werden nicht automatisch an ChatGPT oder andere externe Anbieter weitergegeben.

- `nabu_web.conversation_history`: `start` und `end` als ISO-8601-Zeitpunkte
  mit Zeitzone, halboffenes Intervall [start, end), optional `text`, `limit`
  (1 bis 100, Standard 50), `speaker_ref` und `speaker_source`.
  Unicode-Textsuche ist unabhängig von Groß-/Kleinschreibung. Antwort:
  `turns`, `limit_reached` und `capture_active`. Gespeichert werden auch
  die Pipeline-ID und der beobachtete `processed_locally`-Status. Bei erreichter Grenze das Zeitfenster teilen;
  keine Vollständigkeit der Ausgabe behaupten.
- `nabu_web.set_conversation_speaker`: `turn_id`, `speaker_ref` (lokaler
  freiwillig verwendeter Bezeichner oder null für unbekannt). Die Zuordnung
  erhält ausschließlich die Herkunft `corrected` oder `unknown`.
  Keine Stimme verifizieren und keine Berechtigung erteilen.
- `nabu_web.delete_conversation_turn`: `turn_id`. Löschung im aktiven lokalen
  Speicher, keine Aussage über externe Backups.

Aufruf mit einem authentifizierten HA-Client und angeforderter Service-Antwort.
Kein Benutzer-ID-Parameter und kein Abruf für fremde Konten. Der Dienst
liefert die Gesprächsgrundlage für Briefings; eine semantische, sprachlich
ausgegebene Zusammenfassung direkt durch NABU ist noch nicht integriert.
Auch akustische Sprechertrennung, Modellinferenz und freiwilliges Enrollment
sind noch nicht implementiert.

## Abnahme vor Produktion

1. Offline-Tests des Eventadapters, der DB, der Isolation zweier Konten,
   fehlerhafter Ereignisse, unbekannter Identitäten und des Versionsguards.
2. Exakter Test mit der gebundenen HA-Version in isolierter Umgebung:
   `scripts/nabu_memory_ha_smoke.py` mit dem tatsächlich aktiven HA-Image,
   ohne Netz und ohne produktive Konfiguration.
3. Private Konfiguration und freigegebene Konten/Pipelines verifizieren;
   unbekannte lokale Satelliten dürfen nicht aufgezeichnet werden.
4. Je ein realer Text- und Sprachdialog über native Intents und LLM,
   korrelierter Nachweis der endgültigen Antwort und des tatsächlichen
   Abrufs durch dasselbe Konto. Fremder Abruf und Löschung werden verweigert.
5. Neustart und Wiederabruf; Fehler/Abbruch ohne erfundene Antwort,
   kontrollierter Rollback und Wiederherstellung. Unbekannte oder nicht
   zugestimmte Sprecher bleiben unbekannt.

Ein Versionsguard, grüne Tests oder ein Merge allein sind kein Nachweis
produktiver Sprachdialoge. Der Adapter erfasst nur Assist-Pipeline-Läufe,
nicht beliebige direkte `conversation.process`- oder externe Chat-Aufrufe.
Die asynchrone Erfassung ist begrenzt; ein Prozessabbruch vor dem
persistierenden Executor-Job kann einen Turn verlieren. Überlast oder
Speicherfehler werden ohne Gesprächsinhalte protokolliert.
