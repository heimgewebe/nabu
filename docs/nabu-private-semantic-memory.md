# Persönliches Langzeitgedächtnis in NABU

Heimgewebe ist die private Vertrauensdomäne. NABU verwendet einen normalen
Assistenten und die vorhandene persönliche SQLite-Gedächtnisschicht. Kein
zweiter Sprachmodus, keine separate Assist-Pipeline, kein neuer Conversation-
Agent und keine reservierte Merkbefehl-Grammatik.

## Nutzung

- „Ich lerne am besten mit Schaubildern. Merk dir das.“
- „Wie lerne ich am besten?“
- „Das hat sich geändert: Beispiele helfen mir mehr als Schaubilder.“
- „Vergiss meine frühere Aussage über Lernmethoden.“

Das vorhandene lokale Gesprächsmodell wählt bei Bedarf das Werkzeug
`nabu_web__memory`: search, remember, correct, forget. Es sucht bei
relevanten Fragen und speichert ausdrücklich gewünschte dauerhafte
Erinnerungen. Es soll keine stillen Überschreibungen oder automatischen
Aufträge aus Erinnerungen ableiten. Korrektur und Löschen verlangen das
exakte Thema und die aktuelle Version aus der Suche. Die Registrierung
des Werkzeugs und sein Aufruf nutzen denselben authentifizierten HA-Kontext.

Die Integration erkennt Bedeutung statt fest vorgegebener Formulierungen.
ASR und Modell können weiterhin irren. Erfolg nur nach bestätigtem
Werkzeugresultat melden. Automatische Ableitung neuer Erinnerungen aus
beliebigen Gesprächen ist noch nicht implementiert.

## Systemseitige Grenzen

`nabu_web.memory.semantic_memory: true` aktiviert die vorhandenen Dienste
und das Werkzeug für zugelassene Konten im normalen lokalen Ollama-Agenten
`conversation.nabu_ki_lokal`. Die konfigurierte Kontoidentität bestimmt
den Besitzer; keine frei übergebene Owner-ID, Stimmidentität oder
modellgenerierte Berechtigung. Andere Agenten, AI-Tasks, anonyme Sitzungen
und externe Werkzeugaufrufe erhalten das persönliche Werkzeug nicht.
Die Grenze wird beim Werkzeugaufruf erneut geprüft.

Vor produktiver Freigabe den tatsächlichen lokalen Ollama-Endpunkt und
die aktive Modell-/Agentenbindung überprüfen. Eine Agenten-ID allein
beweist keine Netzwerklokalität. Die bestehenden Pipeline-Bindungen für
Gesprächsaufzeichnung und lokale Briefings bleiben unverändert.

Der Modellprompt untersagt eine Weitergabe persönlicher Inhalte an
Websuche oder externe KI ohne ausdrücklichen Benutzerwunsch. Das ist eine
Verhaltensvorgabe, keine deterministische Informationsflussgarantie:
Die vorhandenen Web- und ChatGPT-Werkzeuge bleiben verfügbar. Ihr
tatsächlicher Datenfluss und die lokale Modellantwort müssen vor
produktiver Freigabe geprüft werden. HA-Administratorzugriff,
Pipeline-Debugdaten, lokaler TTS-Cache und Backups sind separate
Vertrauens- und Löschgrenzen. Normale Gedächtnisdialoge können entsprechend
der bestehenden Konfiguration in der Gesprächshistorie erscheinen.
Das Löschen eines Merkeintrags löscht nicht automatisch alle früheren
Gesprächsbeiträge oder Sicherungen, in denen sein Inhalt vorkommt.

## Authentifizierte Dienste

Alle drei Dienste verwenden ausschließlich die durch HA authentifizierte
und für NABU explizit freigegebene Kontoidentität.

- `nabu_web.personal_memory_put`: topic, value, expected_version; optional kind
  (null beim erstmaligen Anlegen, sonst die zuletzt gelesene Version);
  optional source_turn_id eines abgeschlossenen eigenen Gesprächsbeitrags.
  Wird dieser Parameter bei einer Korrektur nicht mitgegeben, bleibt der
  vorhandene Quellenbezug erhalten. Explizites null löst die Verknüpfung.
  kind bleibt bei Korrekturen ohne Angabe unverändert (beim Anlegen Standard note).
- `nabu_web.personal_memory_search`: optional text und limit (1–20).
  Liefert Erinnerungen einschließlich Version und Herkunft sowie
  memory_tool_enabled (semantische Dienste konfiguriert; kein Nachweis
  der tatsächlichen Modell-/Sprachabnahme).
- `nabu_web.personal_memory_delete`: topic und expected_version.
  Löscht nur den exakten aktuellen Eintrag im eigenen Konto.

Einträge sind explizite Nutzeraussagen (owner_assertion), keine verifizierten
Tatsachen. Kategorien: note, preference, decision, intention, question, claim.
Eine Intention ist keine ausführbare Aufgabe. Pro Konto höchstens 1000
Einträge; Thema maximal 160, Wert maximal 1600 Zeichen. Der optionale
Quellenbezug wird innerhalb desselben Kontos geprüft. Löschen eines
verknüpften Gesprächsbeitrags entfernt zugehörige Erinnerungen auch bei
Rückkehr zur vorherigen Softwareversion. Keine automatische Übertragung
nach Commonthing.

## Abnahme und Rollback

Der echte isolierte HA-Neustarttest belegt die Registrierung des
Werkzeugs mit tatsächlichen HA-Kontextobjekten, zugelassene und
abgewiesene Agenten/Konten, Ausführungsprüfung, Konfliktabwehr,
Korrektur, Suche, Löschung und Persistenz. Er verwendet synthetische
Daten und keinen produktiven Modellaufruf oder Mikrofonpfad. Die
natürliche Modellwahl des Werkzeugs, lokale Audioverarbeitung und
autorisierte produktive Sprachabnahme sind getrennt nachzuweisen.

Für die alte, nie produktiv freigeschaltete separate Privatpipeline
werden keine Konfigurationsfelder mehr benötigt. Falls sie außerhalb
dieser Entwicklung eingerichtet wurde, diese Pipeline und die alten
private_pipelines-/private_stt_engines-Einträge entfernen; die
bestehende gewöhnliche NABU-Pipeline bleibt erhalten. Bei Rollback zur
Software vor semantic_memory dieses Feld aus der Konfiguration entfernen.
Keine privaten Inhalte oder Identitäten in Git, Chronik oder CI.
