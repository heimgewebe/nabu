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
Gesprächsbeiträge und persönliche Erinnerungen bleiben im aktiven Speicher,
bis der Eigentümer sie löscht. Beiträge und benannte Erinnerungen haben
getrennte Löschwege. Das Entfernen eines Sprecherlabels erhält den Beitrag.

Der reguläre Heim-PC-Export sichert die private Datenbank. Nach einer lokalen
Löschung enthält der nächste erfolgreiche aktuelle Export den neuen Stand.
Die vorherige Exportgeneration und ältere verschlüsselte Restic-Snapshots
können den alten Stand enthalten. Sie altern nach der regulären Host-Retention
aus. Die generationsbasierte Auswahl hängt von den vorhandenen Snapshots
und erfolgreich ausgeführten Wartungsläufen ab. Ein festes Datum für das
Verschwinden der letzten Kopie lässt sich daraus nicht ableiten.
Ein persönlicher Löschauftrag löst kein pauschales Löschen von Sicherungen aus.

Ein Restore kann einen älteren Datenstand wiederbringen. Vor der erneuten
Freigabe bekannte spätere Löschungen und Labelkorrekturen mit dem Eigentümer
abgleichen und über die normalen kontogebundenen Dienste erneut anwenden.
Die geltende Auswahl der Sicherungsgenerationen steht in der
[Host-Retentionsregel](https://github.com/heimgewebe/heim-pc/blob/main/nixos/system/modules/heim-pc-restic-retention.py).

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
Kein Benutzer-ID-Parameter und kein Abruf für fremde Konten.

### Einen eigenen Beitrag freiwillig zuordnen

1. Im persönlich angemeldeten Home Assistant unter **Entwicklerwerkzeuge →
   Aktionen** den Dienst `nabu_web.conversation_history` aufrufen. Ein enges
   Zeitfenster und einige Wörter des gewünschten Beitrags angeben. Auf einem
   Client ohne Zugriff auf die Entwicklerwerkzeuge kann ein bereits
   berechtigter persönlicher HA-Client dieselben Dienste verwenden.
2. In der Antwort den Beitrag anhand von Zeitpunkt und Wortlaut auswählen.
   `nabu_web.set_conversation_speaker` mit dessen `turn_id` und dem
   freiwilligen `speaker_ref` aufrufen. Nur `updated: true` bestätigt die
   Änderung. Ein erneuter Abruf liefert das Label und `speaker_source: corrected`.
3. Ein Irrtum lässt sich mit derselben Beitrags-ID und dem richtigen Label
   korrigieren. Zum Zurücknehmen `speaker_ref: null` als YAML-Nullwert senden.
   Beim Wiederabruf steht die Quelle auf `unknown`, der Gesprächsbeitrag
   bleibt erhalten. Der Dienst `delete_conversation_turn` entfernt auf
   ausdrücklichen Wunsch den ganzen ausgewählten Beitrag.

Jede Zuordnung betrifft einen einzelnen Beitrag des angemeldeten Kontos.
Sie gilt weder als Anmeldung noch für künftige Äußerungen. Eine Hörprobe
am gemeinsamen Satelliten begründet keine persönliche Zuordnung.

## Private Gesprächsbriefings

Der zusätzliche Dienst `nabu_web.conversation_briefing` akzeptiert
`days` (1 bis 31, Standard 2: heute und gestern nach HA-Zeitzone) oder
`start` und `end` wie beim Historienabruf. Er liefert `speech`, `mode`,
Zeitfenster, genaue Zahl gespeicherter und Zahl ausgewerteter Beiträge,
`truncated`, `capture_active` und `private_recall_active`. Ein konsistenter DB-Snapshot begrenzt
die Auswahl auf die neuesten 100 Beiträge, die Modellgrundlage auf
12.000 UTF-8-Bytes und die Antwort auf 2400 Zeichen. Kürzungen werden
ausgewiesen. Ohne Modell ist die Ausgabe eine extraktive Übersicht mit
den letzten Fragen und Antworten, keine semantische Zusammenfassung.

Optional in der privaten `memory`-Konfiguration:

```yaml
briefing_model:
  name: "nabu-qwen38-q3-text-renderer35:20261124"
  digest: "b6568abff17dd9045931cc29ca50fce45ab372ab55656961b0bd328b6068ba72"
native_briefings: true
briefing_tts_engines:
  - "<verifizierte-lokale-Piper-Entity-ID>"
```

Der Modell-Digest wurde am 30.11.2026 über die tatsächlich laufende
lokale Ollama-Instanz gelesen; bei Modellwechsel neu binden. Ausschließlich
Loopback, lokal inventarisiertes GGUF-Modell, keine Redirects, kein
Umgebungsproxy und keine Werkzeuge. Die lokale Modellserver-Installation
muss vertrauenswürdig sein. Eine KI-Zusammenfassung ist keine unabhängige
Verifikation der im Dialog enthaltenen Behauptungen. Bei Fehler, belegtem
Modellpfad oder nicht passender Modellidentität erfolgt extraktiver Rückfall.
Die Zusammenfassung wird nicht zusätzlich in dieser Datenbank gespeichert.

Für den Sprachabruf werden ausdrückliche Briefing-Phrasen (z. B.
„Briefe mich über die letzten beiden Tage“) direkt im versiongebundenen
Assist-Processor vor Betreten des allgemeinen ChatLogs erkannt. Es wird
kein IntentTool registriert; keine zusätzliche Grammatik oder Pipeline
ist nötig. Die private Antwort bleibt außerhalb des Agenten-ChatLogs,
auch wenn derselbe Client anschließend einen anderen Konversationsagenten
nutzt. Nur freigegebene Konten und Pipelines mit passender HA-ChatSession
und ohne Satellitenkontext erhalten Inhalte. Textabruf ist über den
INTENT-Endpunkt zulässig. Sprachausgabe erfordert eine ausdrücklich
freigegebene, zuvor lokal verifizierte TTS-Engine; ohne Freigabe gibt es
keine privaten Inhalte im Sprachpfad. Die Engine-Freigabe setzt eine
vertrauenswürdige lokale Provider-Konfiguration voraus. Die private Antwort
wird weder als gewöhnlicher Agentenbeitrag noch erneut im NABU-Speicher
erfasst. HA-eigene Pipeline-Debugdaten, Ereignisse und TTS-Caches können
die Ausgabe halten; HA-Administratoren, lokale Dienstprozesse und
die zugehörigen Aufbewahrungsregeln sind Teil der Vertrauensgrenze.
Eine alte Custom-Sentences-Datei für NabuPrivateBriefing darf nicht
installiert bleiben. Bei inkompatibler HA-Version bleibt nur der
authentifizierte Dienstabruf; kein versionsblinder Rückfall auf einen Intent.

Der vorgesehene freiwillige Weg ist die ausdrückliche Zuordnung einzelner
Beiträge. Er benötigt keine Stimmproben oder biometrische Registrierung.
Physische Satelliten können ohne Benutzer-ID laufen; ihr Inhalt wird
keinem persönlichen Konto zugeschrieben.
Eine ausdrücklich freigegebene gemeinsame Gerätespeicherung mit separater
Zugriffskontrolle ist ein eigener, noch nicht implementierter Schritt.

## Abnahme vor Produktion

1. Offline-Tests des Eventadapters, der DB, der Isolation zweier Konten,
   fehlerhafter Ereignisse, unbekannter Identitäten und des Versionsguards.
2. Exakter Test mit der gebundenen HA-Version in isolierter Umgebung:
   `scripts/nabu_memory_ha_smoke.py` mit dem tatsächlich aktiven HA-Image,
   ohne Netz und ohne produktive Konfiguration.
3. Private Konfiguration und freigegebene Konten/Pipelines verifizieren;
   unbekannte lokale Satelliten dürfen nicht aufgezeichnet werden.
4. Tatsächliche lokale TTS-Engine und fehlende Altgrammatik prüfen;
   Wechsel des Konversationsagenten nach Recall darf private Inhalte nicht
   in dessen ChatLog übertragen. Je ein realer Text- und Sprachdialog über native Intents und LLM,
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


## Authentifizierter Ende-zu-Ende-Regressionsnachweis

Die reguläre CI startet zwei getrennte HA-Prozesse derselben gepinnten HA-Version
2026.11.2 in einem netzisolierten Container. Sie verwenden ausschließlich zwei
synthetische Konten und ein temporäres privates Datenverzeichnis. Der Test
`scripts/nabu_memory_ha_e2e.py` prüft echte WebSocket-Intent-Dialoge, den
authentifizierten REST-Historienabruf, private Briefings ohne erneute Speicherung,
Kontentrennung, den Wiederabruf nach einem Prozessneustart und Löschung durch
den Eigentümer. Er ergänzt den Ereignisklassen-Smoke, ersetzt aber weder den
produktiven lokalen LLM-Pfad noch die tatsächliche Mikrofon-/TTS-Abnahme.
Keine produktiven Konfigurationsverzeichnisse oder Zugangsdaten einbinden.

Der gleiche Test überprüft explizite persönliche Erinnerungen (Merken,
Korrigieren, Konfliktabwehr, privater Abruf und Löschen), einschließlich
abgewiesener Fremdzugriffe mit unverändertem Speicherzustand. Beide Prozesse
verwenden dasselbe Zeitfenster; eine getrennte Abfrage außerhalb dieses
Fensters belegt die Zeitfilterung. Kein weiterer CI-Container erforderlich.
