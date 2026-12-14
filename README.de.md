# VOID System Monitor (Deutsch)

> 🇬🇧 **English:** For the English documentation, see **[README.md](README.md)**.

**VOID System Monitor** (`v1.0.0b1` Beta) ist ein schneller, übersichtlicher Linux-Terminal-Task-Manager mit integriertem Speicher-Analysator (**Storage Manager**), nativer Software-Deinstallation und `systemd`-Dienstverwaltung auf Basis von Python, [Textual](https://textual.textualize.io/) und [Rich](https://github.com/Textualize/rich) im kontrastreichen **Noir-Design**.

Das Programm startet direkt im **Alternate Screen Buffer** des Terminals (wie `htop`), liest ausschließlich echte Linux-Systemdaten (`/proc`, `/sys`, `systemd`) ohne geschätzte oder künstlich geglättete Werte, benötigt für den normalen Betrieb **kein `sudo`** und stellt beim Beenden den ursprünglichen Terminalzustand sauber wieder her.

---

## Für wen ist VOID gedacht?

- **Linux-Einsteiger & Desktop-Nutzer** (Linux Mint, Ubuntu, Debian, Fedora, Arch), die in einem einzigen Werkzeug sehen möchten, *welche Prozesse CPU/RAM belegen*, *wohin der Festplattenspeicher verschwunden ist* und *welche Systemdienste laufen*.
- **Entwickler & Administratoren**, die eine präzise Tastatur- und Maussteuerung, unverfälschte Linux-Metriken und eine flüssige Darstellung von kompakten `80×22`-Fenstern bis zu großen Monitoren schätzen.

> **Beta-Status (`v1.0.0b1`):** Direkt entwickelt und getestet unter Linux Mint 21.3 / Ubuntu (Python 3.10+). VOID arbeitet zu 100 % lokal — keine Telemetrie, keine Cloud-Anbindung, keine Hintergrund-Daemons.

---

## Funktionen nach Bereichen

### 1. System Monitor (Hauptansicht)

- **CPU:** Gesamtauslastung und Einzelkern-Balken direkt aus `/proc/stat` (ohne Doppelzählung von KVM-Guest-Jiffies), Taktfrequenz, Temperatur (`hwmon` / `coretemp` / `k10temp`), Load Average (`1 / 5 / 15 Min.`) und Live-Braille-Verlaufskurve.
- **GPU:** Automatische Erkennung für **NVIDIA** (`pynvml` / NVML), **AMD** (`/sys/class/drm` `sysfs` & `hwmon`) und **Intel** (`i915` RC6-Residency & Takt). Nicht verfügbare Sensoren werden ehrlich als `N/A` angezeigt.
- **RAM & Swap:** Verwendeter Speicher nach Linux-Semantik (`MemTotal − MemAvailable`), verfügbarer und gesamter RAM, Auslastungsbalken sowie Swap-Belegung.
- **Datenträger & Physischer Disk-I/O:** Laufwerkstyp (`NVMe SSD`, `SSD`, `HDD`), Speicherbelegung sowie Live-Lese-/Schreibraten physischer Blockgeräte (ohne Doppelzählung durch Partitionen, Loop-Devices oder `dm-*`/`md*`-Schichten).
- **Netzwerk:** Live-Download- und Upload-Raten physischer Schnittstellen (ohne Loopback oder virtuelle VPN-/Container-Interfaces).
- **Prozessverwaltung:**
  - 7-Spalten-Tabelle (`PID | Prozess | CPU % | RAM | GPU % | Disk I/O | Status`) mit stabiler PID-Auswahl (kein ungewolltes Nachspringen bei wechselnder CPU-Last) und flüssigem Mausrad-Scrolling.
  - Live-Suche (`F3`), Listen- oder Prozessbaum-Ansicht (`F6`), Sortierung (`F7`) und Filter (`F8`: Alle, Eigene, Aktiv, `RAM ≥ 1%`, Root, Kernel-Threads).
  - Kontextabhängiges **Prozess-Aktionsmenü (`F2` oder rechte Seitenleiste):** Prozessdetails (`Enter`), Beenden (`SIGTERM`, `F4`), Erzwingen (`SIGKILL`), Pausieren (`SIGSTOP`), Fortsetzen (`SIGCONT`), Priorität ändern (`nice`), Prozesspfad und Prozessbaum — inklusive Bestätigungsdialogen und Schutz für PID `1`, Kernel-Threads und VOID selbst.
- **Systemübersicht rechts:** Top-5-CPU- und Top-5-RAM-Prozesse, Prozess-/Dienstzähler und Netzwerkstatus (blendet sich unter `106` Spalten automatisch aus, damit `80×22` voll lesbar bleibt).

### 2. Storage Manager (`S` oder obere Navigationsleiste)

- **`1` Laufwerke & Partitionen:** Eingehängte Dateisysteme, Gerätemodell, Gesamt-/Belegt-/Frei-Speicher, Auslastungsbalken, Read-Only-/Wechselmedium-Status und Typ (`NVMe SSD`, `SSD`, `HDD`, `Virtuell`).
- **`2` Speicheranalyse:**
  - Schneller, iterativer und jederzeit abbrechbarer (`X` oder Button **Abbruch**) Verzeichnis-Scanner mit Anzeige der **logischen Dateigröße** und des **tatsächlich belegten Speichers** (`st_blocks × 512`, präzise auch bei Sparse-Dateien) sowie Hardlink-Deduplizierung.
  - **Sichere Standardregeln ohne `sudo`:** Schließt Pseudo-Dateisysteme (`/proc`, `/sys`, `/dev`, `/run`, `cgroup`, `tracefs`, `debugfs`, `efivarfs`, `gvfs` usw.), Symlinks (Schleifenschutz) und fremde Mountpoints standardmäßig aus.
  - **Saubere Fehler- & Hinweistrennung:** Trennt erwartbare *Keine Berechtigung*-Ordner (`PermissionError` bei geschützten `0700`-Systemverzeichnissen), *während des Scans verschwundene Dateien* (`FileNotFoundError`) und *echte Dateisystemfehler*, kennzeichnet unvollständige Summen transparent (`≥ … (unvollständig)`) und bietet eine gruppierte Ansicht aller Hinweise/Fehler direkt in der Oberfläche (`E`).
  - **Speicherübersicht & 2D-Treemap:** Anklickbare Schnellauswahl für größte Datei und größten Ordner, Top-10-Listen, 9 Inhaltskategorien sowie eine interaktive **2D-Treemap** (`V` wechselt zwischen Split, Treemap und Tabelle; in schmalen Terminals automatischer Fallback auf proportionale Speicherbalken).
  - **Live-Detailinspektor:** Zeigt für jede ausgewählte Datei bzw. jeden Ordner Dateiname, vollständigen Pfad, belegten & logischen Speicher, Dateityp, Änderungsdatum und Elternordner — mit Direktaktionen für **Datei öffnen**, **Ordner im Browser öffnen**, **Im Dateimanager anzeigen**, **Pfad kopieren** und **Löschen (`Del`)**.
- **`3` Dateibrowser:** Sicheres Navigieren durch Ordner (`Enter` öffnen, `Backspace` zurück), Kennzeichnung geschützter Systempfade, bedarfsgesteuerte Berechnung von Unterordnergrößen und Live-Inspektor ohne Verfolgen von Symlinks.
- **`4` Software Manager & Direkte Paket-Deinstallation:**
  - Erkennt installierte Anwendungen über native Paketmanager: **APT / DPKG**, **DNF / RPM**, **Pacman**, **Flatpak** und **Snap** (auch direkt in der Speicheranalyse unter `📦 Apps` auswählbar).
  - Normale Dateien werden strikt von Paketen getrennt und niemals als Anwendung behandelt.
  - **`D` (Deinstallieren)** führt vorab zwingend einen **Dry-Run** aus, listet mitentfernte abhängige Pakete auf (mit Pflicht-Zustimmungs-Checkbox), blockiert kritische Basissystempakete (`systemd`, `bash`, `libc6`, `sudo`, Kernel, `grub` usw.) und startet Paketmanager sicher ohne `shell=True`.
- **`5` Speicherbereinigung:** Findet prüfbare Speicherfresser (`~/.cache`-Unterordner, eigene `/tmp`-Einträge, Papierkorb, verwaiste Flatpak-Daten, große Downloads, rotierte Logs) zur manuellen Einzelbestätigung — niemals automatische Pauschallöschung.

### 3. Systemdienste (`F9`)

- Zeigt aktive, inaktive und fehlgeschlagene `systemd`-Systemdienste sowie `--user`-Dienste.
- Starten, Stoppen, Neustarten, Autostart umschalten und `journalctl`-Protokolle direkt im Dialog einsehen.
- Privilegierte Aktionen nutzen Polkit (`pkexec`) oder passwortloses `sudo -n`, ohne das Terminal durch unsichtbare Passwortabfragen einzufrieren.

---

## ⚠️ Wichtiger Warnhinweis zu Löschen & Deinstallieren

VOID System Monitor führt nach Bestätigung eines Sicherheitsdialogs **echte Systemaktionen** aus:

1. **Endgültiges Löschen (`Del` & Bereinigung):** Bestätigte Löschaktionen entfernen Dateien und Ordner **dauerhaft vom Datenträger** (`os.unlink` / `os.rmdir`) — sie landen **nicht** im Desktop-Papierkorb und können nicht rückgängig gemacht werden.
2. **Systempfad- & Symlink-Schutz:** Geschützte Systemverzeichnisse (`/`, `/etc`, `/usr`, `/boot`, `/efi`, `/var`, `/timeshift`, `/srv`, `/snap`, `/opt` usw.), das Home-Wurzelverzeichnis, `~/.ssh` / `~/.gnupg` sowie Symlink-Umgehungen über Elternordner sind gesperrt. Beim Löschen eines symbolischen Links wird **ausschließlich der Link selbst entfernt**, niemals das verknüpfte Ziel.
3. **Echte Paket-Deinstallation (`D`):** Nach Bestätigung wird der native Paketmanager (`apt-get`, `dnf`, `rpm`, `pacman`, `flatpak` oder `snap`) ausgeführt. Prüfe vor dem Bestätigen stets den angezeigten Paketnamen und alle zusätzlichen Abhängigkeiten im Dry-Run-Dialog.

---

## Voraussetzungen

- **Betriebssystem:** Linux mit `/proc`, `/sys` und `systemd` (getestet auf **Linux Mint 21.3** / **Ubuntu**; kompatibel mit Debian, Fedora und Arch Linux).
- **Python:** Version `3.10` oder neuer inklusive `venv` (`ensurepip`).
- **Terminal:** UTF-8-fähiger Terminalemulator mit 256 Farben oder Truecolor (mindestens `80×22`, empfohlen ab `120×34`).

Falls Python oder `venv` noch fehlen:

```bash
# Linux Mint / Ubuntu / Debian
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip

# Fedora
sudo dnf install -y git python3 python3-pip

# Arch Linux
sudo pacman -S --needed git python
```

---

## Installation Schritt für Schritt

Es werden **keine Root-Rechte** benötigt. Alle Python-Abhängigkeiten (`textual`, `rich`, `psutil`, `nvidia-ml-py`, `tomli`) werden isoliert in `.venv/` im Projektordner installiert — globale System-Pakete bleiben unberührt.

```bash
git clone https://github.com/chriisz633/void-monitor.git
cd void-monitor
chmod +x install.sh
./install.sh
```

Was `./install.sh` automatisch erledigt:
1. Prüft Linux, Python `>= 3.10` und `venv`.
2. Erstellt die isolierte virtuelle Umgebung `.venv/` und installiert alle Abhängigkeiten.
3. Verlinkt die Startbefehle `void-monitor` und `vsm` nach `~/.local/bin/`.
4. Legt unter `~/.config/void-monitor/config.toml` eine Standardkonfiguration an (sofern noch nicht vorhanden).

> **Hinweis zu `PATH`:** Falls `~/.local/bin` noch nicht im `PATH` liegt, kannst du VOID sofort mit `~/.local/bin/void-monitor` starten oder folgende Zeile in `~/.bashrc` bzw. `~/.zshrc` ergänzen:
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```

---

## Programm starten & Optionen

```bash
void-monitor
# oder Kurzform:
vsm
```

| Parameter | Beschreibung |
|---|---|
| `-i, --interval <sek>` | Aktualisierungsintervall in Sekunden (Standard: `1.0`) |
| `-c, --config <pfad>` | Eigene TOML-Konfigurationsdatei verwenden |
| `--maximize` | Optionalen Terminal-Maximierungshinweis senden (emulatorabhängig) |
| `-V, --version` | Installierte Version anzeigen und beenden |
| `-h, --help` | Hilfe anzeigen und beenden |

---

## Tastenkürzel

### Hauptansicht (System Monitor)

| Taste | Aktion |
|---|---|
| `F1` | Hilfe und Tastenkürzel anzeigen |
| `F2` | Prozess-Aktionsmenü fokussieren (bzw. bei schmalen Terminals als Dialog öffnen) |
| `F3` | Prozesssuche öffnen (PID, Name, Benutzer, Befehl) |
| `F4` | Ausgewählten Prozess beenden (`SIGTERM` mit Sicherheitsabfrage) |
| `F5` | Systemdaten, Prozesse und Dienste sofort aktualisieren |
| `F6` | Ansicht wechseln (Liste ↔ Prozessbaum) |
| `F7` | Sortierung wechseln (`CPU`, `RAM`, `GPU`, `Disk I/O`, `PID`, `Name`, `Benutzer`, `Laufzeit`) |
| `F8` | Filter wechseln (`Alle`, `Eigene`, `Aktiv`, `RAM ≥ 1%`, `Root`, Kernel-Threads) |
| `F9` | `systemd`-Dienste verwalten & `journalctl`-Protokolle anzeigen |
| `S` | **Storage Manager** öffnen |
| `Enter` | Vollständige Prozessdetails anzeigen |
| `Esc` | Dialog oder Suche schließen |
| `F10` / `Q` | Programm sauber beenden und Terminal wiederherstellen |

### Storage Manager (`S`)

| Taste | Aktion |
|---|---|
| `1` – `5` | Bereich wechseln (`1` Laufwerke, `2` Analyse, `3` Dateibrowser, `4` Software, `5` Bereinigung) |
| `Enter` | Laufwerk scannen / Ordner öffnen / Dateidetails / Paket-Deinstallation prüfen |
| `Backspace` | Übergeordneter Ordner (Browser) bzw. zurück zur Kategorien-/Laufwerksliste |
| `V` | Analyse-Ansicht wechseln (`Split` → `Treemap` → `Tabelle`) |
| `E` | Gruppierte Hinweis- & Fehlerliste des Scans öffnen |
| `D` | Ausgewähltes installiertes Paket deinstallieren (mit Dry-Run & Bestätigung) |
| `Delete` | Ausgewählte normale Datei, Symlink oder Benutzerordner nach Bestätigung löschen |
| `F7` | Sortierung wechseln (`Größe`, `Typ`/`Name`, `Speicherort`/`Manager`, `Datum`) |
| `R` / `F5` | Aktiven Bereich aktualisieren bzw. Scan neu starten |
| `X` | Laufenden Dateisystem-Scan oder Ordnergrößenmessung abbrechen |
| `Esc` | Dialog schließen, Eingabefeld verlassen oder zurück zum System Monitor |

---

## Deinstallation

```bash
./uninstall.sh
# oder inklusive Entfernen von ~/.config/void-monitor:
./uninstall.sh --purge
```

---

## Bekannte Einschränkungen

- **Pro-Prozess-Disk-I/O ohne Root:** Linux erlaubt das Lesen von `/proc/<pid>/io` nur für eigene Prozesse; fremde/Root-Prozesse zeigen ehrlich `N/A`.
- **Integrierte Intel-GPUs (`i915`):** Viele Linux-Kernel stellen über `sysfs` keine separate iGPU-Temperatur, keinen dedizierten VRAM-Zähler (Shared Memory) und keine unprivilegierte pro-Prozess-GPU-Last bereit (`N/A`).
- **Scan von `/` ohne Root:** Reine Root-Ordner mit Modus `0700` (z. B. `/root`, `/var/lib/private`, `systemd-private-*` oder Timeshift-Snapshots) sind für normale Benutzer nicht lesbar. VOID zählt diese erwartbaren Fälle separat unter *Keine Berechtigung* (nicht als Programmfehler) und kennzeichnet die Gesamtsumme als Mindestwert (`≥ … (unvollständig)`).
- **Privilegierte Dienst- & Paketaktionen:** Systemweite `systemd`-Änderungen und Systempaket-Deinstallationen erfordern einen aktiven Polkit-Agenten (`pkexec`) oder passwortloses `sudo -n`.
- **Textual-Versionsbindung (`>=8.2.0,<8.3.0`):** `ProcessDataTable` nutzt abgesicherte interne Line-Cache-Attribute von Textual `8.2.x` für flackerfreie In-Place-Zeilenupdates (geprüft durch `tests/test_textual_compat.py`).

---

## Entwicklung & Tests

```bash
./install.sh --dev
.venv/bin/pytest -v
```

Sämtliche Löschtests arbeiten ausschließlich in isolierten temporären Testverzeichnissen (`tmp_path`); Paketmanager-Deinstallationstests nutzen Dry-Run-Ausgaben bzw. Mocks ohne Veränderungen am Host-System.

---

## Lizenz

Veröffentlicht unter der [MIT-Lizenz](LICENSE).
