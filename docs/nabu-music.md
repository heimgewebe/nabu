# Nabu-Musik auf dem Heim-PC

## Bestandteile und dauerhafte Pfade

Nabu benutzt Home Assistant (lokales Ollama/Assist), Music Assistant mit Qobuz und den
Sendspin-Player `Nabu-Musik-MOTU` am MOTU M2. Das tatsächlich erprobte LLM-Werkzeug
`nabu_web__play_music` in `llm.py` ruft `music_assistant.play_media` für
`media_player.nabu_musik_motu` auf. Der produktive Ollama-Assist-Test mit
„Spiele Bakerman von Laid Back über Qobuz am Heim-PC“ ergab einen ausgeführten
Service-Aufruf, `playing` und einen aktiven PipeWire-Stream zum MOTU M2
(20. November 2026).

Dieses Repository ist die fachliche Quellautorität. Die Host-Integration
konsumiert einen unveränderlich gepinnten NABU-Release; die Quellen sind
nicht die private Home-Assistant-Konfiguration.
Die produktiven Dateien liegen unter
`~/.local/share/heimgewebe/home-assistant/custom_components/nabu_web/`.
Home Assistant bindet das gesamte persistente
`~/.local/share/heimgewebe/home-assistant` als `/config` ein;
Music Assistant entsprechend `~/.local/share/heimgewebe/music-assistant`
als `/data`. Ein gewöhnlicher NixOS-Generationswechsel löscht diese
Host-Verzeichnisse nicht.

Die Qobuz-Anmeldung, Ollama-Konversationsoptionen und das in Home Assistant
eingestellte `llm_hass_api=["assist"]` liegen in **privater Runtime-Konfiguration**,
insbesondere in Home Assistants `.storage`. **Keine dieser Dateien oder
Zugangsdaten ins öffentliche Git-Repository kopieren.**

## Host-Audio und Recovery

Die vier MOTU-/Sendspin-Vorlagen, ihre Host-Tests, der private Gerätebezug
und der PortAudio-GC-Root gehören zur Heim-PC-Integration. Die maßgebliche
Anleitung steht in
[Heim-PC: NABU-Host-Integration und Audio-Recovery](https://github.com/heimgewebe/heim-pc/blob/main/docs/nabu-music.md).
Keine zweite Pflege dieser Host-Vorlagen im NABU-Repository.

## Browser: öffentliche Ziele ohne zusätzlichen Dienst

`nabu-browser.service` verwendet den ebenfalls versionierten
`nixos/system/nabu/browser_proxy.py` als **Launcher für den bisherigen Chrome**:
Die Unit startet denselben Chrome-Prozess mit den bisherigen Flags, aber über
`python3 .../browser_proxy.py -- .../google-chrome ...`.

Der Launcher öffnet einen **temporären, nur an Loopback gebundenen SOCKS5-Port**
im selben Prozess und konfiguriert Chrome für HTTP(S)-Requests mit
`--proxy-server=socks5://127.0.0.1:<dynamischer-port>`,
`--proxy-bypass-list=<-loopback>` und ohne direktes DNS, QUIC oder
unproxied WebRTC-UDP. Der Proxy löst Ziele selbst auf und verbindet
ausschließlich mit der **vorab geprüften, konkreten öffentlichen IP-Adresse**.
Private IPv4/IPv6-Adressen, numerische Kurzformen, gemischte DNS-Antworten,
LAN-Ziele sowie Redirects und Link-Klicks zu solchen Zielen werden verweigert.
Bei einem Proxy-Ausfall gibt es keinen `DIRECT`-Fallback für Chrome-HTTP(S).

**Wichtig:** Beim Wiederherstellen von `nabu-browser.service` den bestehenden
`ExecStart`-Chrome-Aufruf unter Beibehaltung seiner privaten lokalen
Startparameter in den Launcher einschließen. Der Launcher benötigt weder eine
statische Proxy-Portnummer noch eine zweite User-Unit. Ein Start von Chrome
**ohne Launcher** würde diese Browser-Netzgrenze umgehen. Die anlaufende
Browser-Unit muss den aktiven Launcher verwenden; der Git-Quellcode allein
ändert keinen laufenden Dienst.

Tests: `python3 nixos/system/tests/test_nabu_browser_proxy.py` für
private und gemischte DNS-Ziele, SOCKS5-Protokoll und öffentlichen Tunnel;
anschließend einen echten Headless-Chrome-Request zu einer öffentlichen Seite,
zu einer privaten Adresse und zu einem per Klick erreichbaren privaten Link
über den Chrome-Debugkanal prüfen. Die Netzgrenze gilt für den
Chrome-HTTP(S)-Browserweg, **nicht** als systemweite Firewall. Nabus
`nabu_web__play_music` benötigt diesen Browser-Proxy nicht.

## ChatGPT Plus (optional) und Grabowski-Operator (Nabu Assist)

Diese Integration ergänzt den vorhandenen lokalen Assistenten und
ersetzt ihn nicht. Der optionale Modus `answer` verwendet die **offizielle
OpenAI-SIWC-OAuth-Anmeldung** und `/v1/responses` mit `store=false,
stream=true`. Die Browsermodi verwenden hingegen die bereits bestehende
ChatGPT-Websitzung. **Kein** ChatGPT-Browser-Scraping, API-Key,
Client-Secret, Zugriff auf ChatGPT-Verläufe oder offene Portfreigabe.

**Einmalige persönliche Anmeldung am Heim-PC** (Browser muss auf demselben
Rechner wie die Loopback-Rückrufadresse laufen):

```sh
python3 -B /home/alex/.local/share/heimgewebe/home-assistant/nabu-chatgpt-login.py
```

Der Befehl öffnet den OpenAI-Anmeldedialog im Browser. Dort muss die betroffene
Person selbst den Account auswählen und die Berechtigung
`chatgpt.tokens.use.direct` freigeben. Ein iPad-Browser auf einem anderen
Gerät erreicht den `127.0.0.1`-Callback des Heim-PC **nicht**. Die
Anmeldung darf nicht im Hintergrund fingiert werden. Falls der Browser nicht
öffnet, zeigt das CLI die offizielle Autorisierungsadresse zum Öffnen **auf
dem Heim-PC**. Der Login verwendet die Python-Standardbibliothek. Die
RSA/JWKS-ID-Token-Signatur, Audience, Nonce, Issuer und Ablauf werden bei
der Rückgabe kontrolliert.

Das CLI speichert den stabilen Host-Identifier und OAuth-Tokens ausschließlich
in Owner-privaten Dateien unter
`~/.local/share/heimgewebe/home-assistant/`, insbesondere
`.nabu-chatgpt.json` (0600). Das ist der persistente Host-Pfad von
Home Assistants `/config`-Mount. Datei/Token niemals in Git, Terminalprotokolle
oder externe Dienste kopieren. Der eingeschränkte `nabu_web__chatgpt`-Aufruf
nutzt ein vom aktuellen Account gelistetes Modell, verlängert Tokens
bei Bedarf und akzeptiert nur vollständig bestätigte Streaming-Antworten.
Bei fehlender/abgelehnter Autorisierung, Limits oder API-Ausfall bleiben
die lokalen Modelle nutzbar.

### Textchat statt Sprachchat als Standard

**Vorhandenes persönliches Chrome-Profil:** Nabus Textchat und ausdrücklich
angeforderter Voice-Modus verwenden ausschließlich das bereits genutzte
Chrome-Profil `Default` (`--profile-directory=Default`). Nabu benutzt den
normalen Chrome-Profilspeicher unter `~/.config/google-chrome/Default` und
übergibt Links an die bestehende Sitzung, ohne einen anderen Profilspeicher,
ein neues Browserprofil oder ein neues Fenster zu erzwingen. Ein weiterer
Browserdienst ist nicht notwendig. Der KDE-Anwendungsstarter
`kstart --desktopfile nabu-chatgpt` übergibt Chrome an den normalen
Desktop-Lebenszyklus, statt einen neu gestarteten Browser mit dem Zeitlimit
des kurzlebigen Grabowski-Starttasks zu beenden.
Nabu benutzt weder `xdg-open` noch ein anderes Profil als Rückfallweg.
Der lokale Nabu-Headless-Browser für öffentliche Webrecherchen bleibt davon
separat; der OAuth-Antwortmodus bleibt ebenfalls unverändert.

Die vorhandene Anmeldung bei **dem gewünschten ChatGPT-Konto** bleibt
bestehen. Über den KDE-Starter **Nabu – ChatGPT** lässt sich genau dieses
Profil öffnen. Falls noch keine Anmeldung besteht, persönlich anmelden;
die Kontoidentität ist ansonsten nicht nachgewiesen;
ein Browserstart allein beweist weder Anmeldung noch richtige Kontoauswahl.
Das Profil kann auch einen ChatGPT-Kontowechsel enthalten, weshalb die
Kontozugehörigkeit im Browser geprüft werden muss.

Die lokale Erweiterung für signierte Nabu-Textaufträge wird **pro Chrome-Profil**
aktiviert. In **Default** `chrome://extensions` öffnen, Entwicklermodus
anschalten, »Entpackte Erweiterung laden« und das bereits vorbereitete
Verzeichnis `/home/alex/.local/share/heimgewebe/nabu-chatgpt-autosend-extension`
wählen. Anschließend ChatGPT neu laden und einen harmlosen Textauftrag
durch Nabu testweise übergeben. Der Nachweis umfasst richtige Kontoanzeige,
Einfügung und **einmaliges Absenden**. Die feste Profilbindung kann unabhängig davon aktiv sein; erst der
beobachtete Versand bestätigt die automatische Übergabe. Der PR alleine
ändert weder den laufenden Nabu noch eine geladene Chrome-Erweiterung.

Bei einem ausdrücklich an ChatGPT gerichteten Auftrag nutzt Nabu standardmäßig
`nabu_web__chatgpt` mit `mode=browser_chat` und dem gesprochenen Auftrag
als `question`. Dadurch öffnet Grabowski die **normale Desktop-Chrome-Sitzung**
mit `https://chatgpt.com/?prompt=<urlkodierter Auftrag>`. Dies ist ein
vorbereiteter Eingabeentwurf, **kein Beweis, dass ChatGPT die Nachricht
abgesendet, beantwortet oder mit einem Plugin bearbeitet hat**. Ohne den lokal aktivierten Chrome-Sendehelfer prüft der Nutzer
das Eingabefeld und betätigt **Senden** selbst. Der Link eröffnet
üblicherweise einen neuen Chat; er ist keine dauerhafte
Bidirektionalschnittstelle für eine bestimmte Chat-Unterhaltung.

Nur bei ausdrücklichem `ChatGPT Live`, `Voice` oder `Sprachmodus` verwendet
Nabu `mode=browser_voice`. Eine unmittelbar an Nabu gerichtete Antwort aus
dem verknüpften ChatGPT-Konto bleibt separat als `mode=answer` verfügbar.
Die vorhandenen Home-Assistant-Gerätewerkzeuge bleiben unverändert bei Nabu;
nach dem Absenden kann ChatGPT seine tatsächlich verbundenen Plugins selbst
aufrufen. Nabu liest keine ChatGPT-Webantworten oder Browserkonto-Daten aus.

**Vertraulichkeit:** Der vorbefüllte Auftrag erscheint als URL-Parameter und
kann in Chrome-Verlauf sowie lokalen Grabowski-Taskprotokollen auftauchen.
Keine Passwörter, Zugriffstokens oder andere Geheimnisse über diesen
Textlink übergeben. Die URL-Länge ist absichtlich begrenzt.

**Automatisches Senden im Nabu-Chrome-Profil:** Nabu signiert Textaufträge
nach Installation des lokalen Sendehelfers mit einer kurzlebigen HMAC-Signatur.
Die eigens für `https://chatgpt.com/*` gebaute Manifest-V3-Erweiterung
reagiert ausschließlich auf exakt signierte Nabu-Links, kontrolliert den
vorausgefüllten Text und die sichtbare Senden-Schaltfläche und klickt
höchstens einmal. Die signierten Parameter werden beim Dokumentstart erfasst,
damit eine spätere URL-Bereinigung des Web-Clients sie nicht verliert. Der
Sendehelfer wartet begrenzt auf sichtbare Konto-, Composer- und Sende-Elemente.
Ohne bestätigten Kontohinweis oder bei abweichendem Entwurf sendet er nicht.
Er speichert höchstens 64 kurzlebige, inhaltsfreie Statusbelege in seinem
Chrome-Speicher. `message_sent` bedeutet: Nach dem einmaligen Klick ist die
genau übergebene eigene Nachricht im Chat sichtbar. `click_attempted` oder
`send_unconfirmed` sind ausdrücklich kein Versandnachweis. Das ist weder eine
Bestätigung der Kontoidentität noch eine Bestätigung einer ChatGPT-Antwort
oder eines ausgeführten Plugins. Externe Links mit nur `?prompt=` können
keinen automatischen ChatGPT-Auftrag auslösen. Keine Auslese von Modellantworten,
keine Chrome-Cookies in Nabu und keine fremde Erweiterung.

Die lokale Installation auf dem Heim-PC erfolgt über den vorhandenen
gepinnten Release-Wrapper `nabu-install-sender`. Dieser führt den
Installer aus der unveränderlichen NABU-Fachquelle aus.
Sie bewahrt einen privaten Schlüssel in
`~/.local/share/heimgewebe/home-assistant/.nabu-chatgpt-autosend.key`
und erstellt die entpackte Chrome-Erweiterung unter
`/home/alex/.local/share/heimgewebe/nabu-chatgpt-autosend-extension`.
**Einmalig in der mit ChatGPT angemeldeten Chrome-Sitzung `Default`:**
`chrome://extensions` öffnen, Entwicklermodus einschalten,
**Entpackte Erweiterung laden** und genau diesen Verzeichnispfad wählen.
Danach die ChatGPT-Seite einmal neu laden. Dafür muss kein Browserprofil
kopiert, kein zusätzlicher Dienst geöffnet und kein Chrome-Prozess beendet
werden. Bei späteren Updates den Installer erneut ausführen und die bereits
installierte Erweiterung in `chrome://extensions` neu laden. Alternativ bietet
ihre eigene Erweiterungsseite `maintenance.html` einen Reload-Knopf und den
letzten Versandstatus. Diese Seite ist nicht für Webseiten freigegeben.

Bis die Erweiterung in Chrome aktiviert und ihr Sendeklick an einem echten
ChatGPT-Auftrag beobachtet wurde, ist **nur die Vorbereitung des Sendeversuchs**
nachgewiesen. Nabu behauptet keine tatsächlich gesendete Nachricht und
keine erfolgte Pluginaktion ohne entsprechenden Nachweis; der Nutzer kann
weiterhin manuell auf **Senden** klicken.

**Wetter** beantwortet `nabu_web__weather` direkt über Open-Meteo
(Geocoding plus 7-Tage-Vorhersage, ohne API-Schlüssel), nicht über
Websuche und Seitenlesen. Ohne Ortsangabe gilt der in Home Assistant
gesetzte Heimstandort. Das Werkzeug liefert eine vorlesbare
`zusammenfassung` (jetzt, heute, morgen) und Tageswerte für Folgetage.

**Grabowski** wird über den bestehenden lokalen Streamable-HTTP-MCP-Endpunkt
`http://127.0.0.1:18181/mcp` angesprochen. Dieser muss **aus dem aktiven
HA-Container-Netzkontext** erreichbar sein, nicht nur vom Host. Die
Nabu-Werkzeuge sind:

- `nabu_web__grabowski`: `status`, `tasks`, `task` mit exakter Task-ID;
  enthält nur begrenzte Statusfelder und bestätigte Receipts.
- `nabu_web__grabowski_request`: nur auf ausdrücklichen persönlichen Auftrag
  legt der bestehende Grabowski-Operator eine dauerhafte `operator-obligation`
  mit eindeutigem Ziel und überprüfbarem Erfolgskriterium an. Der bestehende
  `transport-roundtrip`-Grip bindet den exakten MCP-Zielaufruf einmalig;
  der Client prüft sowohl die Transport- als auch die Ziel-Receipt.
  **Registrierung ist nicht Ausführung**, kein automatisch gestarteter
  Agentenlauf und keine Bureau-Queue-Promotion. Dafür ist die spätere
  normale Operator-Bearbeitung nötig.

Ein neuer beliebiger Shell-/Git-/Root-Aufruf über Nabu ist absichtlich
nicht verfügbar. Sprachbefehl z. B. »Nabu, wie geht es Grabowski?« oder
»Nabu, beauftrage Grabowski mit einer Prüfung der nächsten offenen Nabu-Aufgabe;
Erfolg ist ein belegter Status mit Task-Referenz«. Erfolgreiche
Quell- und Unit-Tests allein ersetzen weder den frischen HA-Tool-Readback
noch einen echten Assist- und Authentifizierungsdurchlauf.

**Dateien für den bestehenden persistierten HA-`nabu_web`-Runtimepfad:**
Die vollständige versionierte Allowlist des transaktionalen
`nabu_deploy.py` ist maßgeblich; insbesondere gehören auch die Gedächtnis-
und Familienmodule zu aktuellen Releases. Keine manuelle Installation
nur der sechs historischen Component-Dateien. `siwc_login.py` bleibt das
Host-Loginprogramm und muss nicht in Home Assistant importiert werden.
Ein Git-Merge allein installiert diese Quellen nicht; den gewünschten
gepinnten Release prüfen, regulär ausrollen und die Laufzeit abnehmen.

## Internetradio

Live-Radio läuft über den nativen **RadioBrowser-Provider** von Music Assistant
auf demselben Player `media_player.nabu_musik_motu`; es gibt keinen zweiten
Audiostack, kein Abo und kein Login. `nixos/system/nabu/radio.py` ordnet
gesprochene Sender und Genres 30 kuratierten RadioBrowser-IDs zu, nicht
festen Stream-URLs. Andere Sender gehen mit `media_type=radio` als Namenssuche
an das RadioBrowser-Verzeichnis. Songs, Alben und Künstler bleiben bei Qobuz,
etwa „Radio Ga Ga“ oder Radiohead. `action=stop` stoppt die Wiedergabe.

Der Provider löst seinen API-Host per **SRV-DNS** auf. Die historische
Heim-PC-DNS-Besonderheit und die private Quadlet-Konfiguration sind in der
[Host-Recovery-Anleitung](https://github.com/heimgewebe/heim-pc/blob/main/docs/nabu-music.md)
beschrieben. Vor Änderung den tatsächlich aktiven DNS-Pfad prüfen.

## Kontrollierte Wiederherstellung

1. Die private HA-/Music-Assistant-Konfiguration und persistenten Daten
   aus einer verifizierten Sicherung wiederherstellen. Auf dem Heim-PC
   den gewünschten unveränderlichen Release über
   `/etc/heim-pc/nabu-release.json` und `/etc/heim-pc/nabu-source`
   auswählen bzw. überprüfen.
2. Paketbestand mit `nabu-deploy --check` prüfen; den erhaltenen
   Component-Fingerprint und denselben gepinnten Release für
   `nabu-deploy --apply --expect-drift <fingerprint>` verwenden.
   Keine private Konfiguration durch eine Quellkopie ersetzen.
3. Das [Assist-Profil](../nixos/system/nabu/assist_profile/README.md)
   selektiv abgleichen. `--check-all` unterstützt auf einem entsprechend
   aktualisierten Release-Wrapper die lesende Gesamtprüfung der
   Component-Dateien, nativen Handler und öffentlichen Senderdateien.
   Bei Bedarf den bestehenden Sender-Installer verwenden; die geladene
   Browser-Erweiterung gesondert prüfen.
4. Host-Audio- und Hotplug-Wiederherstellung nach der
   [Host-Recovery-Anleitung](https://github.com/heimgewebe/heim-pc/blob/main/docs/nabu-music.md).
   Home Assistant, Music Assistant und den tatsächlichen MOTU-Pfad
   prüfen. Einen authentifizierten Sprachauftrag und seine Gerätewirkung
   separat abnehmen: Queue/Playerzustand, Audiostream und hörbare Ausgabe
   sind unterschiedliche Nachweise.

Git, Dienst-Health und installierte Dateigleichheit ersetzen weder die
Nutzerabnahme noch die Wiederherstellung privater Daten.
