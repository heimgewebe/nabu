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

Die normale Modellwahl bleibt für freie Formulierungen erhalten.
Bei einem klar benannten persönlichen Löschauftrag wie „Vergiss mein
NABU-Testwort“ übernimmt der vorhandene private Assist-Pfad die
Ausführung direkt, vor dem allgemeinen Agenten-ChatLog. Der authentifizierte
Benutzer, die freigegebene lokale Pipeline, die ChatSession und die
Satelliten-/TTS-Grenzen bleiben maßgeblich. Leerzeichen, Bindestrich und
Unterstrich gelten bei dieser Themenauflösung als gleichwertig.
Der Speicher löst ausschließlich einen eindeutigen Themenbezug im eigenen
Konto innerhalb derselben SQLite-Schreibtransaktion auf und löscht genau
diesen Eintrag. Keine Teiltreffer, keine Sammellöschung; bei Kollision,
fehlendem Thema oder Fehler keine Löschbestätigung. Nur eine erfolgreiche
Mutation erzeugt die bestätigende Antwort. Der private Löschdialog wird
nicht erneut als Gesprächsbeitrag erfasst. Kein zusätzlicher Sprachmodus,
keine neue Pipeline oder Datenbank.

Bei anderen Formulierungen können ASR und Modell weiterhin irren;
das Werkzeug verlangt dort weiterhin Thema und aktuelle Version.
Erfolg darf nur nach bestätigtem Werkzeugresultat gemeldet werden.
Automatische Ableitung neuer Erinnerungen aus beliebigen Gesprächen
ist noch nicht implementiert.

## Systemseitige Grenzen

`nabu_web.memory.semantic_memory: true` aktiviert die vorhandenen Dienste
und das Werkzeug für zugelassene Konten im normalen lokalen Ollama-Agenten
`conversation.nabu_ki_lokal`. Die konfigurierte Kontoidentität bestimmt
den Besitzer; keine frei übergebene Owner-ID, Stimmidentität oder
modellgenerierte Berechtigung. Andere Agenten, AI-Tasks, anonyme Sitzungen
und externe Werkzeugaufrufe erhalten das persönliche Werkzeug nicht.
Die Grenze wird beim Werkzeugaufruf erneut geprüft.

Alle Assist-Pipelines, die den lokalen NABU-Agenten verwenden, müssen in
der bestehenden Pipeline-Allowlist stehen und als Sprachdienste entweder
keinen Provider oder `stt.faster_whisper` und `tts.piper` verwenden. TTS
muss außerdem in briefing_tts_engines zugelassen sein. Erkannte registrierte
Assist-Satellitengeräte erhalten das persönliche Werkzeug nicht. Dies ist
eine systemseitige Prüfung der vorhandenen Pipeline- und Geräteidentität,
keine zweite Pipeline. Die tatsächlichen lokalen Endpunkte von Ollama
und Wyoming sowie die aktive Modellbindung vor der produktiven Freigabe
überprüfen; Namen allein beweisen keine Netzwerklokalität. Die Prüfung
verhindert Gedächtniszugriff über unzulässige Routen, nicht die allgemeine
Audioverarbeitung einer anderweitig konfigurierten HA-Pipeline.

Die vorhandene HA-Gesprächshistorie (ChatLog) begrenzt die
Werkzeugketten. Der erste zugelassene Gedächtnis- oder sonstige
NABU-Werkzeugaufruf reserviert seine Werkzeugfamilie synchron auf
dem tatsächlichen ChatLog vor dem ersten await. Damit kann kein
parallel gestarteter Aufruf der anderen Familie zwischen Zulassung
und Ergebnisablage durchrutschen. Auch bereits vorhandene Resultate
werden berücksichtigt; eine reine Kontextablehnung verändert die
zulässige Familie nicht. Alle übrigen von NABU registrierten Werkzeuge,
einschließlich Grabowski-Status und -Auftragsübergabe, werden standardmäßig
einbezogen. Das verhindert unter anderem, dass untrusted Toolresultate
Gedächtnisänderungen auslösen oder Erinnerungsinhalte an Grabowski-Aufträge
weitergereicht werden.

Die Reservierung bleibt bewusst auch bei leeren Resultaten oder Fehlern
bis zum Ende dieses HA-ChatLogs bestehen. Eine neue Unterhaltung desselben
Assistenten erlaubt wieder gewöhnliche externe oder Gedächtnisanfragen;
kein gesonderter Assistent nötig. Der Modellprompt erklärt die Grenze,
die Prüfung erfolgt im Code. Das ist eine konservative Einschränkung
gemischter Werkzeugketten, keine besondere Bediengrammatik.

Das ist bewusst keine allgemeine Informationsflussgarantie für beliebige
HA-Plugins, native Aktionen, Agentenwechsel oder vom Nutzer selbst
eingegebene Daten. Keine zusätzlichen Kontextregister oder persistente
Taint-Datenbank. HA-Administratorzugriff,
Pipeline-Debugdaten, lokaler TTS-Cache und Backups sind separate
Vertrauens- und Löschgrenzen. Normale Gedächtnisdialoge können entsprechend
der bestehenden Konfiguration in der Gesprächshistorie erscheinen.
Das Löschen eines Merkeintrags löscht nicht automatisch alle früheren
Gesprächsbeiträge oder Sicherungen, in denen sein Inhalt vorkommt.

## Authentifizierte Dienste

Alle drei Dienste verwenden ausschließlich die durch HA authentifizierte
und für NABU explizit freigegebene Kontoidentität.

- `nabu_web.personal_memory_put`: topic, value, expected_version
  (null beim erstmaligen Anlegen, sonst die zuletzt gelesene Version);
  optional kind und source_turn_id eines abgeschlossenen eigenen Gesprächsbeitrags.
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
Korrektur, Suche, Löschung und Persistenz. Zusätzlich prüft er
nicht zugelassene Sprachrouten sowie tatsächliche HA-ChatLog-Objekte:
synthetisch eingeschleuste Web- und Grabowski-Anweisungen können
Erinnerungen weder lesen noch ändern. Alle acht registrierten sonstigen
NABU-Werkzeuge werden vor ihrer Wirkung abgewiesen, sobald der Kontext
für Gedächtnis reserviert ist. Beide Parallelitätsreihenfolgen mit einem
noch nicht abgeschlossenen Aufruf sind an tatsächlichen HA-Objekten
getestet. Schnelle Unit-Tests ergänzen Argument-, Versions-,
Ablehnungs- und Parallelitätsregressionen. Eine frische Unterhaltung
bleibt für gewöhnliche externe Anfragen verfügbar. Der Test verwendet synthetische
Daten und keinen produktiven Modellaufruf oder Mikrofonpfad. Der reale authentifizierte
Assist-WebSocket-Test prüft zusätzlich den benannten Löschweg mit
Trennzeichenvarianten, fremdem Konto, unzulässigem Agenten, Kollision,
fehlendem Eintrag und unveränderter Gesprächshistorie. Für diese Probe
wird ausschließlich der lokale Agentenname in der isolierten Testinstanz
an deren vorhandenen nativen Agenten gebunden. Die
natürliche Modellwahl des Werkzeugs, lokale Audioverarbeitung und
autorisierte produktive Sprachabnahme sind getrennt nachzuweisen.

Für die alte, nie produktiv freigeschaltete separate Privatpipeline
werden keine Konfigurationsfelder mehr benötigt. Falls sie außerhalb
dieser Entwicklung eingerichtet wurde, diese Pipeline und die alten
private_pipelines-/private_stt_engines-Einträge entfernen; die
bestehende gewöhnliche NABU-Pipeline bleibt erhalten. Bei Rollback zur
Software vor semantic_memory dieses Feld aus der Konfiguration entfernen.
Keine privaten Inhalte oder Identitäten in Git, Chronik oder CI.
