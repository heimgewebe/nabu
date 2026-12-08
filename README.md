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

Die initiale Extraktion wurde gegen den öffentlichen Heim-PC-Commit `1fca2b62f3c4c46953c469d9646f3d20d00be350` abgeglichen (37 Fachpfade einschließlich der damaligen PRs #476 und #468). Die produktive Host-Integration konsumiert inzwischen einen unveränderlich gepinnten NABU-Commit. Dieses Repository ist die Fachquellautorität; keine parallele unabhängige Pflege derselben Quellen in `heim-pc`.

Das bestehende `scripts/nabu_deploy.py` ist das transaktionale Deployment-Werkzeug für die allowlist-gebundenen Custom-Component-Dateien. Die Host-Integration kann einen von der NixOS-Generation erzeugten, unveränderlichen Release-Deskriptor (`revision`, `source`) mit `--pinned-release` verwenden; der Git-basierte Pfad bleibt kompatibel. Ein Rollback kann den Deskriptor einer älteren Generation nutzen. Das Skript ersetzt keine automatische Aktivierung aller NABU-Oberflächen. Es ist kein vollständiger Host-Rollout und ersetzt keine Wiederherstellungs- oder Nutzerprobe. Produktive Freigabe erfordert einen belegten Sprach-/Werkzeugpfad und Restart-/Recovery-Verifikation.

Für einen konsistenten installierten Bestand zusätzlich `python3 scripts/nabu_deploy.py --check-all --revision <merged-commit>` ausführen (Git-Checkout) beziehungsweise `nabu-deploy --check-all`, sobald der Host-Wrapper den neuen Stand enthält. Der bisherige `--check` und sein Drift-Fingerprint betreffen unverändert nur das transaktional ausrollbare Component-Paket. Die Gesamtprüfung liest zusätzlich native Grammatik, die versionierten Handler im vorhandenen `intent_script:`-Mapping, öffentliche Senderdateien und die Metadaten privater Senderdateien. Exitcode 0 bedeutet Übereinstimmung in diesem begrenzten Umfang, 1 Abweichung/fehlende Installation, 2 nicht prüfbarer Zustand. Sie verändert weder Konfiguration noch Dienste. Keine Auflösung von privaten YAML-Includes, keine Schlüssel-/generierten Content-/Receipt-Inhalte, keine Aussage über geladenes Chrome-Addon, Modellkonfiguration, authentifizierten Dialog oder Audio-/Gerätewirkung.

Fachliche Dokumentation: [Musik](docs/nabu-music.md), [Modell-Evaluation](docs/nabu-qwen-finetuning-plan.md), [Assist-Profil](nixos/system/nabu/assist_profile/README.md).
### Optionales Gesprächsgedächtnis

Der lokale Assist-Gesprächsspeicher wird ausschließlich über die explizite Benutzer- und Pipeline-Freigabe aktiviert. Siehe [Gesprächsgedächtnis](docs/nabu-conversation-memory.md) für Konfiguration, Abruf, Sprecherkorrektur, Grenzen und Abnahme.
