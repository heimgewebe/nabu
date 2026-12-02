# Private persönliche Erinnerungen

Die persönliche Gedächtnisschicht ergänzt die Gesprächshistorie im vorhandenen
privaten SQLite-Speicher. Sie ist standardmäßig deaktiviert. Aktivierung mit
`nabu_web.memory.semantic_memory: true` in der bestehenden expliziten
Owner- und Pipeline-Konfiguration; für Sprachabrufe ist weiterhin ein
freigegebener lokaler TTS-Pfad erforderlich.

## Explizite Befehle

- Merke dir privat zu Lernmethoden, dass Schaubilder helfen.
- Was weißt du privat über Lernmethoden?
- Korrigiere privat zu Lernmethoden, dass Beispiele helfen.

Ein Merk-Befehl überschreibt keine bestehende Erinnerung. Eine ausdrückliche
Korrektur aktualisiert den zuvor gelesenen Versionsstand; konkurrierende
Änderungen werden nicht still überschrieben. Themen werden normalisiert,
Groß-/Kleinschreibung wird beim Abruf ignoriert. Private Befehle werden im
unterstützten Assist-Hook vor dem allgemeinen Agenten bearbeitet und nicht
erneut in NABUs Gesprächshistorie gespeichert. Keine automatische Kontext-
Injektion in lokale oder externe Modelle. Nicht erkannte Formulierungen sind
gewöhnliche Assist-Anfragen; bei fehlendem kompatiblem HA-Hook stehen nur
die authentifizierten Dienste zur Verfügung. HA-Administratorzugriff,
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

Lokale Tests verwenden nur synthetische Aussagen. Für produktive Freigabe
sind Release-Integration, Host-Pin, Rollout und tatsächlicher autorisierter
Sprachdialog erforderlich. Keine privaten Inhalte oder Identitäten in Git,
Chronik oder CI. Die Speicherung und Löschung externer Backups ist separat
zu überprüfen.
