# Beitragen zu VOID System Monitor

Vielen Dank für dein Interesse an **VOID System Monitor**! Fehlerberichte, Verbesserungsvorschläge und Pull Requests sind herzlich willkommen.

## Entwicklungsumgebung einrichten

```bash
git clone https://github.com/chriisz633/void-monitor.git
cd void-monitor
./install.sh --dev
```

## Tests ausführen

Bitte stelle vor jedem Pull Request sicher, dass die vollständige Testsuite ohne Fehler durchläuft:

```bash
.venv/bin/pytest -v
```

Neue Funktionen oder Bugfixes sollten nach Möglichkeit passende automatisierte Tests in `tests/` enthalten.

## Architektur & Leitlinien

- **Modulare Trennung:** Halte UI (`src/void_monitor/ui/`), Echtzeitdatenerfassung (`src/void_monitor/telemetry/`), Prozessverwaltung (`src/void_monitor/processes/`) und `systemd`-Integration (`src/void_monitor/services/`) sauber getrennt.
- **Echte Systemdaten:** Keine simulierten oder erfundenen Messwerte — fehlende Sensoren werden konsistent als `N/A` dargestellt.
- **Nicht-blockierende UI:** System- und `systemctl`-Aufrufe laufen asynchron bzw. in Worker-Threads.
- **Noir-Design:** Ruhige, kontrastreiche Darstellung ohne überladene Effekte oder unnötige Animationen.
- **Sicherheit:** Keine dauerhaften Root-Rechte voraussetzen und kritische Systemprozesse weiterhin schützen.

## Fehler melden

Nutze für Bugs bitte das [Bug-Report-Template](.github/ISSUE_TEMPLATE/bug_report.md) und gib dabei Distribution, Kernel-Version, Python-Version, Terminalemulator sowie Schritte zur Reproduktion an.

## Pull-Request-Ablauf

1. Forke das Repository und erstelle einen beschreibenden Feature- oder Fix-Branch ausgehend von `main`.
2. Halte Commits fokussiert und nachvollziehbar.
3. Führe `.venv/bin/pytest -v` lokal aus.
4. Erstelle einen Pull Request mit kurzer Beschreibung der Änderung und der getesteten Umgebung.
