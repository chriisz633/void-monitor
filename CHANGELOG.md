# Changelog

Alle wesentlichen Änderungen an **VOID System Monitor** werden in dieser Datei dokumentiert.

Das Format orientiert sich an [Keep a Changelog](https://keepachangelog.com/de/1.1.0/) und verwendet [Semantic Versioning](https://semver.org/).

## [1.0.0b1] - 2026-12-08

### Hinzugefügt (Storage Manager & Beta-Erweiterung)
- **Integrierter Storage Manager (`S` oder obere Navigationsleiste):**
  - **Laufwerke & Partitionen (`1`):** Übersicht über Mountpoints, Dateisysteme, Gesamtkapazität, Belegung, freien Speicher, grafische Balken sowie Hardware-Klassifizierung (`NVMe SSD`, `SSD`, `HDD`, `Virtuell`).
  - **Speicheranalyse (`2`):** Rekursive, iterative, abbrechbare (`X`) Dateisystemanalyse über `os.scandir`/`lstat` mit Unterscheidung von logischer und real belegter Größe (`st_blocks`), Hardlink-Deduplizierung, 9 Inhalts-Kategorien, anklickbarer Post-Scan-Zusammenfassung (`Größte Datei`, `Größter Ordner`, Kategorie-Anteile), direkt anklickbaren Top-10-Dateien/-Ordnern, 4 Sortiermodi (`Größe`, `Dateityp`, `Speicherort`, `Änderungsdatum`) und Schutz gegen virtuelle Dateisysteme (`/proc`, `/sys`, `/dev`, `/run`), Fremd-Mounts und Symlink-Schleifen.
  - **Live-Detailinspektor, Dateiaktionen & Grafische 2D-Treemap:**
    - Auswahl jede(r) Datei/Ordner in Analyse und Browser mit Echtzeit-Detailansicht (`Dateiname`, `Vollständiger Pfad`, `Dateigröße`, `Belegter Speicher`, `Dateityp`, `Änderungsdatum`, `Zugehöriger Ordner`) und direkten Aktionen (`Datei öffnen`, `Ordner öffnen`, `Im Dateimanager`, `Pfad kopieren`, `Löschen [Del]` inkl. Bestätigungsdialog `FileDeleteConfirmModal`).
    - Interaktive grafische 2D-Treemap (`StorageTreemap`, Ansichtsumschaltung `V`) mit bidirektionaler Tabellen-/Inspektor-Synchronisation sowie automatischem Fallback auf proportionale Speicherbalken in schmalen Terminals (`< 44` Spalten oder `< 6` Zeilen).
    - Eindeutige Trennung zwischen normalen Dateien (`[DATEI]`/`[ORDNER]`) und verifizierten installierten Paketen (`📦 Installierte Apps` / `[PAKET]`, `SoftwareManager.resolve_package_for_path`) inklusive direkter nativer Deinstallation (`DEINSTALLIEREN` / `D`) mit Dry-Run-Prüfung.
  - **Interaktiver Dateibrowser (`3`):** Sichere Verzeichnisnavigation (ohne blindes Symlink-Verfolgen), Kennzeichnung geschützter Systemverzeichnisse, bedarfsgesteuerte Unterordnergrößen-Berechnung, Größensortierung sowie Live-Detailinspektor.
  - **Nativer Software Manager (`4`):** Programmsuche und echte Deinstallation über native Paketmanager (`APT/DPKG`, `DNF/RPM`, `Pacman`, `Flatpak`, `Snap`) mit zwingendem Dry-Run, Anzeige zusätzlicher abhängiger Pakete, ausdrücklicher Zustimmungsprüfung, Basis-Systemschutz und sicherer `execve`-Ausführung ohne `shell=True`.
  - **Speicherbereinigung (`5`):** Erkennung konkreter Speicherfresser (Benutzer-Caches, eigene `/tmp`-Einträge, Papierkorb, verwaiste Flatpak-Daten, große Logs/Downloads) mit strikter Pfadprüfung, Einzelbestätigung und symlinksicherer Löschung.
- **Portables Linux-Beta-Paket (`void-system-monitor-beta.zip`):** Eigenständige Beta-Struktur ohne Entwicklungs- oder lokale Testartefakte.
- **Distributionsübergreifender Installer (`install.sh`):** Isolierte `.venv`-Installation ohne Eingriff in globale System-Python-Pakete (kompatibel mit PEP 668), verständliche Paketmanager-Hinweise für Linux Mint / Ubuntu / Debian (`apt`), Fedora (`dnf`) und Arch Linux (`pacman`) sowie idempotente Mehrfachausführung.
- **Tester-Dokumentation:** Neue Dateien `TESTING.md` (strukturierte Test-Checkliste) und `BUG_REPORT.md` (Fehlerberichtsvorlage ohne automatische Telemetrieübertragung).

## [1.0.0] - 2026-12-06 (Release-Kandidat-Basis)

### Hinzugefügt
- **Vollbild-Noir-Dashboard im Terminal:** Sofortiger Start im Alternate Screen Buffer (`void-monitor` / `vsm`), ausgeblendeter Cursor, dynamische Anpassung an Terminalgrößen (`80×22` bis Ultrawide) sowie zuverlässige Wiederherstellung des Terminalzustands bei regulärem Ende, `SIGINT` und `SIGTERM`.
- **Asynchrone Echtzeit-Telemetrie:**
  - CPU-Gesamtlast und Einzelkerne direkt aus `/proc/stat` (ohne KVM-Guest-Jiffies-Doppelzählung), Frequenz, gecachte `hwmon`/`coretemp`-Temperatur, Load Average und Braille-Verlaufskurve.
  - Automatische GPU-Erkennung für NVIDIA (`pynvml`), AMD (`sysfs`/`hwmon`) und Intel (`i915` RC6-Residency & Takt) mit ehrlicher `N/A`-Darstellung fehlender Sensoren.
  - RAM & Swap (`MemAvailable`-Semantik), Datenträgerbelegung & physischer I/O-Durchsatz (inkl. Ausschluss von Partitionen, Loop-Devices sowie LVM/LUKS-`dm-*`- und RAID-`md*`-Schichten gegen Doppelzählung) sowie physische Netzwerk-Download-/Upload-Raten.
- **Kompakte Prozessverwaltung:**
  - 7-Spalten-Prozesstabelle (`PID | Prozess | CPU % | RAM | GPU % | Disk I/O | Status`) mit kurzem Prozessnamen, stabiler PID-Auswahl ohne Auto-Follow, selektiver In-Place-Cache-Invalidierung und nativem Mausrad-Scrolling.
  - Direkte `/proc`-Prozesssammlung mit `(pid, starttime)`-Schutz gegen PID-Reuse, Suche (`F3`), Listen-/Prozessbaum-Ansicht (`F6`), Sortierung (`F7`) und Filter (`F8`).
  - Kontextabhängiges Prozess-Aktionsmenü (`Prozessdetails`, `Beenden`, `Erzwingen`, `Pausieren`, `Fortsetzen`, `Priorität ändern`, `Prozesspfad`, `Prozessbaum`) mit Sicherheitsabfragen, Systemschutz und dynamischer Deaktivierung nicht verfügbarer Aktionen.
- **Systemübersicht rechts neben der Prozessliste:** Live-Anzeige der Top-5-CPU- und Top-5-RAM-Prozesse, Prozess- und Dienstzähler, Systemlast und Netzwerkaktivität.
- **Systemd-Integration (`F9`):** Auflistung aktiver, inaktiver und fehlgeschlagener System- und User-Dienste, Start/Stop/Neustart, Autostart-Steuerung und `journalctl`-Protokollansicht ohne dauerhafte Root-Rechte.
- **TOML-Konfiguration & Installationsskripte:** Benutzerkonfiguration unter `~/.config/void-monitor/config.toml`, reproduzierbare Installation (`install.sh`) und saubere Deinstallation (`uninstall.sh`) für Linux Mint, Ubuntu und Debian.
- **Automatisierte Testsuite & Benchmarks:** 40 automatisierte Tests (Accuracy, Prozessaktionen, Berechtigungsfehler, `systemd`, Cache-/Scroll-/Auswahlstabilität, Textual-Kompatibilität, responsive Terminalgrößen und echte PTY-Wiederherstellung) sowie reproduzierbare PTY- und Soak-Benchmarks.
