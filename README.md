# NABU

NABU ist der persönliche Sprach- und KI-Assistent im Heimgewebe. Dieses Repository enthält die fachlichen Quellen, Tests und Dokumentation; der gegenwärtige Ausführungsort ist der Heim-PC.

## Repository-Grenze

- Home-Assistant-Custom-Component `nabu_web`, LLM- und Werkzeuglogik, Browserintegration, native Assist-Grammatik und Modell-Evaluation liegen hier.
- Hardware, MOTU-Anbindung, Quadlets und systemd-Units, private Home-Assistant-Konfiguration, persistenter Zustand sowie NixOS-Aktivierung und Recovery bleiben bei der Host-Integration in [heim-pc](https://github.com/heimgewebe/heim-pc).
- Modelle, Zugangsdaten, private Prompts und Browserprofile gehören nicht in Git.

Die anfänglich beibehaltene Struktur `nixos/system/nabu/` ist ein Kompatibilitätspfad aus der Extraktion, keine Zuständigkeit für den Host. Pfade werden erst geändert, wenn das einen belegbaren Nutzen bringt.

## Entwicklung

Benötigt werden Python 3, Node.js (für die Browser-Tests) und die Python-Testabhängigkeiten.

```sh
python3 -m pip install -r requirements.txt
node --version
python3 -m unittest discover -s nixos/system/tests -p 'test_nabu*.py'
```

Der Testlauf benötigt weder private Konfiguration noch einen laufenden Home Assistant oder eine LLM-API. Die Modell-Evaluation in `scripts/nabu_qwen_eval.py` ist ein separates Werkzeug; Live-Evaluation ist kein CI-Schritt.

## Migration und Betrieb

Die initiale Historie wurde aus dem öffentlichen Quellstand `heimgewebe/heim-pc@78f105973ca8c015f664320442c53b02fe5fc8bf` gefiltert. Sie umfasst ausschließlich ausgewählte NABU-Pfade. Die Migration ändert zunächst weder die produktive Konfiguration noch den aktiven Softwarestand.

Bis zur bestätigten Umstellung bleibt `heim-pc` die produktive Quellautorität. Die Heim-PC-PRs #476 und #468 sind integriert; alle 37 extrahierten Fachpfade wurden gegen den öffentlichen Heim-PC-Commit `1fca2b62f3c4c46953c469d9646f3d20d00be350` abgeglichen. Der einzige Unterschied ist eine bereits CI-geprüfte Testportabilitätskorrektur für aiohttp. Die Host-Integration soll einen unveränderlichen NABU-Commit konsumieren; keine parallele unabhängige Pflege derselben Quellen.

Das bestehende `scripts/nabu_deploy.py` ist das transaktionale Deployment-Werkzeug für die allowlist-gebundenen Custom-Component-Dateien. Die Host-Integration kann einen von der NixOS-Generation erzeugten, unveränderlichen Release-Deskriptor (`revision`, `source`) mit `--pinned-release` verwenden; der Git-basierte Pfad bleibt kompatibel. Ein Rollback kann den Deskriptor einer älteren Generation nutzen. Das Skript ersetzt keine automatische Aktivierung aller NABU-Oberflächen. Es ist kein vollständiger Host-Rollout und ersetzt keine Wiederherstellungs- oder Nutzerprobe. Produktive Freigabe erfordert einen belegten Sprach-/Werkzeugpfad und Restart-/Recovery-Verifikation.

Fachliche Dokumentation: [Musik](docs/nabu-music.md), [Modell-Evaluation](docs/nabu-qwen-finetuning-plan.md), [Assist-Profil](nixos/system/nabu/assist_profile/README.md).
### Optionales Gesprächsgedächtnis

Der lokale Assist-Gesprächsspeicher wird ausschließlich über die explizite Benutzer- und Pipeline-Freigabe aktiviert. Siehe [Gesprächsgedächtnis](docs/nabu-conversation-memory.md) für Konfiguration, Abruf, Sprecherkorrektur, Grenzen und Abnahme.
