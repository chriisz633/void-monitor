# VOID System Monitor

**VOID System Monitor** ist ein minimalistischer Linux-Terminal-Task-Manager im professionellen Noir-Design. Die Anwendung verbindet die Übersichtlichkeit moderner Task-Manager mit einer ruhigen, ressourcenschonenden Vollbild-Terminaloberfläche auf Basis von Python und Textual.

VOID startet direkt im **Terminal Alternate Screen Buffer** ohne vorgeschaltete Menüs, liest ausschließlich echte Linux-Systemdaten und stellt beim Beenden den ursprünglichen Terminalzustand zuverlässig wieder her.

---

## Funktionen

- **Echtzeit-Hardwareüberwachung (1-Sekunden-Intervall, asynchron & nicht-blockierend):**
  - **CPU:** Gesamtlast, Einzelkerne, Taktfrequenz, Temperatur (`coretemp`, `k10temp`, `hwmon`), Load Average und Live-Verlaufskurve.
  - **GPU:** Automatische Erkennung für **NVIDIA** (`pynvml`/NVML), **AMD** (`/sys/class/drm` sysfs & hwmon) und **Intel** (`i915` RC6-Residency & Taktfrequenz) inkl. Verlauf, Temperatur und VRAM (sofern vom Treiber bereitgestellt).
  - **RAM & Swap:** Gesamt, verwendet, verfügbar, Auslastungsbalken und Swap-Nutzung.
  - **Datenträger:** Automatische Erkennung (`NVMe SSD` / `SSD` / `HDD`), Belegung, Live-Lese-/Schreibgeschwindigkeit und I/O-Verlauf.
  - **Netzwerk:** Live-Download-/Upload-Raten, aktives Interface und Traffic-Verlauf.
- **Kompakte Prozessverwaltung:**
  - Klare 7-Spalten-Ansicht (`PID | Prozess | CPU % | RAM | GPU % | Disk I/O | Status`) mit dynamischer Spaltenanpassung.
  - Stabile PID-Auswahl ohne automatisches Nachspringen (Auto-Follow) und natives Mausrad-Scrolling.
  - Live-Suche, Filter (`Alle`, `Eigene`, `Aktiv`, `RAM ≥ 1%`, `Root`, Kernel-Threads), Sortierung und Listen-/Prozessbaum-Ansicht.
  - Kontextabhängiges **Prozessaktionsmenü** mit allen Kernaktionen: `Prozessdetails`, `Beenden` (`SIGTERM`), `Erzwingen` (`SIGKILL`), `Pausieren` (`SIGSTOP`), `Fortsetzen` (`SIGCONT`), `Priorität ändern` (`nice`), `Prozesspfad` und `Prozessbaum` (Eltern- & Kindprozesse).
  - Sicherheitsabfragen für destruktive Signale, automatischer Schutz für kritische Systemprozesse (PID 1, Kernel-Threads, VOID selbst) sowie dynamische Deaktivierung nicht verfügbarer Aktionen.
- **Systemübersicht rechts neben der Prozessliste:**
  - Top 5 CPU-Prozesse, Top 5 RAM-Prozesse, gesamte & laufende Prozessanzahl, aktive Systemdienste, Systemauslastung und Netzwerkaktivität.
- **Echte `systemd`-Integration:**
  - Auflistung aktiver, inaktiver und fehlgeschlagener System- und User-Dienste (`--user`).
  - Starten, Stoppen, Neustarten, Autostart aktivieren/deaktivieren sowie `journalctl`-Fehlerprotokolle.
  - Kein dauerhaftes Root erforderlich — privilegierte Aktionen nutzen bei Bedarf kontrolliert `sudo -n` oder `pkexec` (Polkit).
- **Responsive Noir-Oberfläche:**
  - Passt sich dynamisch an Terminalgrößen von `80×22` bis Ultrawide an.

---

## Voraussetzungen

- **Betriebssystem:** Linux (getestet und unterstützt auf **Linux Mint**, **Ubuntu** und **Debian**; grundsätzlich auf allen modernen Linux-Distributionen mit `procfs`/`sysfs` und `systemd`)
- **Python:** `3.10` oder neuer
- **Systempakete (Debian / Ubuntu / Linux Mint):**
  ```bash
  sudo apt update && sudo apt install -y git python3 python3-venv python3-pip
  ```
- **Terminal:** Moderner 256-Farben-/Truecolor-Terminalemulator mit UTF-8-Unterstützung (z. B. GNOME Terminal, Konsole, Alacritty, Kitty, Tilix, WezTerm, tmux).

---

## Installation

Repository klonen und das Installationsskript ausführen (keine Root-Rechte erforderlich):

```bash
git clone https://github.com/chriisz633/void-monitor.git
cd void-monitor
./install.sh
```

Das Skript:
1. prüft Python (`>= 3.10`) und `python3-venv`,
2. erstellt eine isolierte virtuelle Umgebung in `.venv/`,
3. installiert VOID System Monitor inklusive Abhängigkeiten,
4. verlinkt die Startbefehle `void-monitor` und `vsm` nach `~/.local/bin`,
5. legt eine anpassbare Standardkonfiguration unter `~/.config/void-monitor/config.toml` an (falls noch nicht vorhanden).

> **Hinweis zu `PATH`:** Falls `~/.local/bin` auf deinem System noch nicht im `PATH` liegt, füge folgende Zeile deiner `~/.bashrc` oder `~/.zshrc` hinzu und starte das Terminal neu:
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```

---

## Bedienung

Starten im Terminal:

```bash
void-monitor
# oder Kurzform:
vsm
```

### Optionale Startparameter

| Option | Beschreibung |
|---|---|
| `-i, --interval <sek>` | Aktualisierungsintervall in Sekunden (Standard: `1.0`) |
| `-c, --config <pfad>` | Benutzerdefinierte TOML-Konfigurationsdatei verwenden |
| `--maximize` | Optionalen Terminal-Maximierungshinweis senden (emulatorabhängig) |
| `-V, --version` | Installierte Version anzeigen |
| `-h, --help` | Hilfe anzeigen |

### Navigation & Interaktion

- **Maus:** Einzelklick wählt einen Prozess genau einmal aus; das Mausrad scrollt frei durch die Prozessliste ohne die Auswahl zu verändern.
- **Tastatur:** Vollständige Bedienung ohne Maus über `F1`–`F10`, Pfeiltasten, `Tab`, `Enter`, `Esc` und `Q`.
- **Konfiguration:** Einstellungen wie Aktualisierungsintervall, Standardsortierung, Schwellenwerte und Privilegienerhöhung lassen sich unter `~/.config/void-monitor/config.toml` anpassen (Vorlage: [config/default.toml](config/default.toml)).

---

## Tastenkürzel

| Taste | Aktion |
|---|---|
| `F1` | Hilfe und Tastenkürzel anzeigen |
| `F2` | Prozess-Aktionsmenü fokussieren (bzw. bei schmalen Terminals als Dialog öffnen) |
| `F3` | Prozesssuche öffnen (filtert nach PID, Name, Benutzer, Befehl) |
| `F4` | Ausgewählten Prozess beenden (`SIGTERM` mit Sicherheitsabfrage) |
| `F5` | Systemdaten, Prozesse und Dienste sofort aktualisieren |
| `F6` | Ansicht umschalten (Liste ↔ Prozessbaum) |
| `F7` | Sortierung wählen (`CPU`, `RAM`, `GPU`, `Disk I/O`, `PID`, `Name`, `Benutzer`, `Laufzeit`) |
| `F8` | Filter wählen (`Alle`, `Eigene`, `Aktiv`, `RAM ≥ 1%`, `Root`, Kernel-Threads) |
| `F9` | Systemdienste (`systemd`) verwalten und `journalctl`-Protokolle anzeigen |
| `F10` / `Q` | Sauber beenden und ursprünglichen Terminalzustand wiederherstellen |
| `↑` / `↓` / `PgUp` / `PgDn` | Navigieren |
| `Enter` | Prozessdetails anzeigen bzw. Aktion bestätigen |
| `Esc` | Dialog oder Suche schließen |

---

## Deinstallation

Im Projektverzeichnis ausführen:

```bash
./uninstall.sh
```

Entfernt `~/.local/bin/void-monitor`, `~/.local/bin/vsm` sowie `.venv/`.

Um zusätzlich die Benutzerkonfiguration (`~/.config/void-monitor`) zu entfernen:

```bash
./uninstall.sh --purge
```

Anschließend kann das geklonte Verzeichnis bei Bedarf gelöscht werden.

---

## Bekannte Einschränkungen

- **Pro-Prozess-Disk-I/O ohne Root:** Linux erlaubt das Auslesen von `/proc/<pid>/io` standardmäßig nur für Prozesse des eigenen Benutzers. Für Root- oder Fremdprozesse zeigt VOID ehrlich `N/A` statt geschätzter Werte an.
- **Integrierte Intel-GPUs (`i915`):** Je nach Kernel-Version stellen integrierte Intel-Grafiken keinen separaten GPU-Temperatursensor, keinen dedizierten VRAM-Zähler (Shared Memory) und keine unprivilegierte pro-Prozess-GPU-Auslastung über `sysfs` bereit. Fehlende Sensoren werden sauber als `N/A` dargestellt.
- **Privilegierte Aktionen ohne Root:** Das Signalisieren fremder/Root-Prozesse, das Erhöhen von Nice-Prioritäten (negative Nice-Werte) sowie systemweite `systemctl`-Änderungen erfordern entsprechende OS-Rechte. Ohne aktiven Polkit-Agenten (`pkexec`) oder passwortloses `sudo` meldet VOID den fehlenden Zugriff klar ohne einzufrieren.
- **Schmale Terminals (`< 106` Spalten):** Um die 7-Spalten-Prozesstabelle auch bei `80×22` vollständig lesbar zu halten, wird die rechte Seitenleiste automatisch ausgeblendet; das komplette Prozess-Aktionsmenü bleibt jederzeit über `F2` erreichbar.
- **Terminal-Maximierung (`--maximize`):** Hängt vom jeweiligen Terminalemulator ab; VOID nutzt unabhängig davon immer 100 % der verfügbaren Terminalfläche.

---

## Entwicklung & Tests

```bash
./install.sh --dev
.venv/bin/pytest -v          # tests always run against ./src (pytest `pythonpath`)
```

### Messmethodik & Benchmarks

Die Genauigkeits- und Performance-Messungen sind reproduzierbar (`benchmarks/`):

| Skript | Zweck |
|---|---|
| `benchmarks/run_pty_bench.py --src src --label NAME --out FILE.json` | Startet die echte Anwendung in einem PTY: Idle-CPU, RSS, ANSI-Ausgabe, Resize-Settle-Zeiten, SIGTERM-Latenz |
| `benchmarks/run_pty_soak.py --duration 900` | 15-Minuten-Dauerlauf des echten Prozesses (RSS, Threads, FDs, Kindprozesse) |
| `benchmarks/run_benchmark.py` | Headless-Mikrobenchmark (Telemetrie, Prozess-Sammlung, UI-Pipeline). Nicht mit echter Terminal-Last gleichzusetzen |

**Definitionen:** CPU % pro Prozess = CPU-Zeit-Delta aller Threads / Wanduhr-Intervall / logische Kerne (0–100 % des Gesamtsystems, wie der Windows-Task-Manager; `top` zeigt dagegen pro Kern bis `100 % × Kerne`). RAM „verwendet" = `MemTotal − MemAvailable` (Linux-Semantik; weicht bewusst von der `used`-Spalte von `free` ab). Netzwerk zählt nur physische Interfaces, damit VPN-/Docker-Tunnel nichts doppelt zählen.

### Textual-Kompatibilität

`ProcessDataTable` aktualisiert Zeilen in-place und nutzt dafür **private** Attribute von Textual (siehe `TEXTUAL_PRIVATE_DATATABLE_ATTRS` in `process_table.py`). Validiert ist ausschließlich **Textual 8.2.x**; die Abhängigkeit ist deshalb auf `>=8.2.0,<8.3.0` gepinnt, und `tests/test_textual_compat.py` schlägt bei Abweichungen laut fehl.

Hinweise zu Beiträgen und Fehlerberichten findest du in [CONTRIBUTING.md](CONTRIBUTING.md).
