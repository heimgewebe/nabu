# Private persönliche Erinnerungen

Die persönliche Gedächtnisschicht ergänzt die Gesprächshistorie im vorhandenen
privaten SQLite-Speicher. Sie ist standardmäßig deaktiviert. Aktivierung mit
`nabu_web.memory.semantic_memory: true` in der bestehenden expliziten
Owner- und Pipeline-Konfiguration aktiviert zunächst die authentifizierten
Textdienste. Ein eigener explizit gewählter Assist-Privatmodus ist zusätzlich
erforderlich, um persönliche Erinnerungen per Assist abzurufen oder zu ändern.

## Explizite Befehle

- Merke privat zu Lernmethoden, dass Schaubilder helfen.
- Was weißt du privat über Lernmethoden?
- Korrigiere privat zum Thema Lernmethoden, dass Beispiele helfen.

Die kürzere Merk-Formulierung und „zum Thema“ beim Korrigieren waren im
ersten lokalen synthetischen Piper-/ASR-Vergleich verständlicher. Wiederholte
Messungen zeigen jedoch weitere Präfix- und Themenfehler.
Die bisherigen Formulierungen bleiben möglich. Der Parser reserviert auch
die beobachtete ASR-Verwechslung „Merke die privat“ (mit optionalem Komma)
und akzeptiert das Homophon „das“ nur bei eindeutigem Kommatrenner.
Erkannte, aber mehrdeutige oder fehlerhaft getrennte Privatbefehle werden
lokal abgewiesen, ohne eine Themenidentität zu erraten. Die frühere
synthetische Wiederholungsmessung ergab 21/27 exakte bzw. sicher
abgewiesene Parserergebnisse. Präfixe und Themen können durch ASR
verfälscht werden. Deshalb ist die gewählte Pipeline, nicht ein erkanntes
Schlüsselwort, die Vertrauensgrenze.

## Expliziter Privatmodus

- In HA einen eigenen Assistenten „NABU Privat“ mit Conversation-Engine
  `conversation.nabu_private_memory`, `prefer_local_intents: false`, explizit
  lokalem STT und TTS einrichten. Kein Wake-Word- oder Shared-Satellite-Modus.
- In der bestehenden Memory-Konfiguration die ID dieser Pipeline sowohl in
  `pipelines` als auch in `private_pipelines` eintragen. `semantic_memory`
  muss true sein. Die tatsächlich lokal geprüften STT-Engine-IDs gehören
  in `private_stt_engines`, die lokalen TTS-Engine-IDs weiterhin in
  `briefing_tts_engines`. Leere Engine-Listen erlauben nur die entsprechende
  Textverarbeitung, nicht die Sprachstufe. Die normale Assist-Pipeline bleibt
  separat und kann keine semantischen Sprachbefehle ausführen.
- Vor der Äußerung den privaten Assistenten wählen. Der versionsgebundene
  HA-2026.11.2-Guard prüft Pipeline, Engine, Stage, Owner und STT-/TTS-Allowlist
  vor der Provider-Vorbereitung; der vorhandene pre-agent Hook fängt
  anschließend auch völlig unerkannte Sätze ab. Keine Satztrigger,
  lokale Hausautomations-Intents oder Weiterleitung an allgemeine Agenten.
  Der gesamte private Pipelinepfad ist von der Gesprächshistorie ausgeschlossen.
- Der dedizierte Conversation-Agent wird erst nach erfolgreicher Installation
  beider Guards registriert. Direkte Conversation-API-Aufrufe dieses
  Agenten verweigern den Gedächtniszugriff. Wenn die passende HA-Version
  oder der Hook fehlt, ist die Engine nicht verfügbar; bei Rollback
  keinesfalls durch einen allgemeinen Agenten ersetzen. Vor einer Rückkehr
  zur älteren Software die neuen Konfigurationsfelder entfernen.

Die Engine-Allowlist ist eine vertrauenswürdige lokale Administrationsbindung,
kein automatischer Nachweis des Netzwerkziels eines HA-Providers. Vor dem
produktiven Opt-in die effektiven lokalen Wyoming-Endpunkte, Pipeline-IDs,
Hook-Status und den tatsächlichen authentifizierten Sprachpfad verifizieren.
Der Service-Status private_recall_active meldet registrierten Guard/Agent,
nicht die erfolgreiche produktive Audio-Abnahme.

Ein Merk-Befehl überschreibt keine bestehende Erinnerung. Eine ausdrückliche
Korrektur aktualisiert den zuvor gelesenen Versionsstand; konkurrierende
Änderungen werden nicht still überschrieben. Themen werden normalisiert,
Groß-/Kleinschreibung wird beim Abruf ignoriert. Merk- und Korrekturbestätigung
nennen das tatsächlich gespeicherte Thema und den Inhalt; das ist eine
Rückmeldung nach der Änderung, keine Vorab-Bestätigung oder Garantie
fehlerfreier ASR. Für präzise Korrekturen die Textdienste verwenden.
Keine automatische Kontext-Injektion in lokale oder externe Modelle.
Außerhalb des gewählten Privatmodus besteht keine allgemeine
Vertraulichkeitsklassifikation: unerkannte Formulierungen können im
normalen Assist-Pfad landen. HA-Administratorzugriff,
Pipeline-Debugdaten, lokaler TTS-Cache und externe Backups sind separate
Vertrauens- und Löschgrenzen.

## Authentifizierte Dienste

Alle drei Dienste verwenden ausschließlich die durch HA authentifizierte
und für NABU explizit freigegebene Kontoidentität, niemals eine vom Aufrufer
übergebene Owner-ID oder eine Stimmidentität.

- `nabu_web.personal_memory_put`: topic, value, kind, expected_version
  (null beim erstmaligen Anlegen, sonst die zuletzt gelesene Version);
  optional source_turn_id eines abgeschlossenen eigenen Gesprächsbeitrags.
- `nabu_web.personal_memory_search`: optional text und limit (1–20).
  Liefert private Erinnerungen einschließlich Version und Herkunft sowie den
  Status des nativen privaten Abrufs.
- `nabu_web.personal_memory_delete`: topic und expected_version.
  Löscht nur den exakten aktuellen Eintrag im eigenen Konto.

Einträge sind explizite Nutzeraussagen (owner_assertion), keine verifizierten
Tatsachen. Kategorien: note, preference, decision, intention, question, claim.
Eine Intention ist keine ausführbare Aufgabe. Pro Konto höchstens 1000
Einträge; Thema maximal 160, Wert maximal 1600 Zeichen. Sprachliche Merk-
und Korrekturbefehle sind bewusst eng gefasst. Löschen erfolgt zunächst
über den authentifizierten Dienst mit exakter Versionsbindung.

Der optionale Quellenbezug wird innerhalb desselben Kontos geprüft. Löschen
eines verknüpften Gesprächsbeitrags entfernt zugehörige Erinnerungen auch bei
Rückkehr zur vorherigen Softwareversion. Eine explizite neue Aussage kann
ohne Quellenbindung gespeichert werden; kein Abgleich mit Commonthing und
keine automatische Ableitung aus Dialogen in dieser ersten Stufe.

## Abnahmegrenzen

Lokale Tests verwenden nur synthetische Aussagen. Der reale isolierte
HA-Neustarttest belegt die Trennung von normaler und privater Pipeline,
einen tatsächlich wirksamen Satztrigger als Positivkontrolle, dessen
Nichtausführung im Privatmodus, die Ablehnung nicht erlaubter Audio-Stufen
vor der Provider-Vorbereitung, den direkten Agentenpfad sowie die
Kontentrennung. Er verwendet keine produktive Mikrofonaufnahme und keinen
produktiven Provider im Privatmodus. Für produktive Freigabe sind
Release-Integration, Host-Pin, Rollout und tatsächlicher autorisierter
Sprachdialog erforderlich. Keine privaten Inhalte oder Identitäten in Git,
Chronik oder CI. Die Speicherung und Löschung externer Backups ist separat
zu überprüfen.
