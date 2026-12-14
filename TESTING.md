# VOID System Monitor — Anleitung für Beta-Tester (`v1.0.0b1`)

Vielen Dank fürs Testen von **VOID System Monitor**! Diese Anleitung führt dich Schritt für Schritt durch Installation, Kernfunktionen und Deinstallation.

> **Hinweis zum Datenschutz:** VOID System Monitor arbeitet vollständig lokal. Es werden **keine** Systemdaten, Absturzberichte oder Telemetriedaten automatisch übertragen.

---

## 1. Installation prüfen

Im entpackten Ordner `void-system-monitor-beta/`:

```bash
chmod +x install.sh
./install.sh
```

Prüfe danach:
- [ ] Keine Fehlermeldung bei `./install.sh` (auch bei wiederholtem Ausführen).
- [ ] Version wird korrekt ausgegeben:
  ```bash
  void-monitor --version
  vsm --version
  ```
- [ ] Falls `~/.local/bin` noch nicht im `PATH` ist, funktioniert der Direktstart über `~/.local/bin/void-monitor`.

---

## 2. Startverhalten & Oberfläche

Starte die Anwendung im Terminal:

```bash
void-monitor
```

Prüfe:
- [ ] Sofortiger Start im Vollbild (Alternate Screen Buffer) ohne vorgeschaltetes Menü.
- [ ] Cursor ist während der Laufzeit ausgeblendet.
- [ ] Noir-Farbschema, Rahmen, Braille-Verlaufskurven und Spalten sind gut lesbar.
- [ ] Obere Leiste zeigt OS, Kernel, Uptime und laufende Uhrzeit.

---

## 3. Systemmetriken auf Plausibilität prüfen

Vergleiche die angezeigten Werte stichprobenartig mit Standard-Linux-Werkzeugen (`free -h`, `df -h`, `top`/`htop`, `sensors`, `nvidia-smi` sofern vorhanden):

- [ ] **CPU:** Gesamtlast (%), Temperatur (°C oder `N/A`), Taktfrequenz und Verlaufskurve reagieren realistisch auf Last.
- [ ] **GPU:** Erkannter Hersteller/Name (NVIDIA / AMD / Intel) bzw. ehrliches `N/A`, wenn Sensoren vom Treiber nicht bereitgestellt werden.
- [ ] **RAM & Swap:** Verwendeter/gesamter Arbeitsspeicher (`MemTotal − MemAvailable`) und Swap-Anzeige plausibel.
- [ ] **Datenträger:** Typ (`NVMe SSD` / `SSD` / `HDD`), Belegung (%) sowie Lese-/Schreibdurchsatz beim Kopieren/Öffnen von Dateien.
- [ ] **Netzwerk:** Download-/Upload-Raten reagieren bei Netzwerkverkehr ohne offensichtliche Doppelzählung durch VPN/Docker.

---

## 4. Prozessliste, Scrollen & Auswahlstabilität

- [ ] **Einzelklick:** Klick auf einen Prozess markiert ihn genau einmal.
- [ ] **Kein Auto-Follow:** Wenn sich die CPU-/RAM-Sortierung ändert, springt die Ansicht **nicht** unkontrolliert dem ausgewählten Prozess hinterher.
- [ ] **Mausrad & Tastatur:** Scrollen per Mausrad, `↑`/`↓`, `PgUp`/`PgDn` funktioniert flüssig; Scrollposition bleibt über die 1-Sekunden-Updates stabil.
- [ ] **Suche (`F3`):** Filtert live nach PID, Name, Benutzer oder Befehl; `Esc` schließt die Suche.
- [ ] **Ansichten & Sortierung:**
  - `F6` schaltet zwischen Listen- und Prozessbaum-Ansicht um.
  - `F7` ändert die Sortierung (`CPU`, `RAM`, `GPU`, `Disk I/O`, `PID`, `Name`, `Laufzeit`).
  - `F8` filtert (`Alle`, `Eigene`, `Aktiv`, `RAM ≥ 1%`, `Root`, Kernel-Threads).

---

## 5. Prozessaktionen & Sicherheit (mit ungefährlichem Testprozess!)

Starte zum gefahrlosen Testen in einem **zweiten** Terminal einen harmlosen Schlafprozess:

```bash
sleep 300 & echo "Test-PID: $!"
```

Suche diese Test-PID in VOID (`F3`) und teste über das Aktionsmenü (`F2` oder rechte Seitenleiste):

- [ ] **Prozessdetails (`Enter`):** Vollständige Kommandozeile, Pfad, CWD, RAM, CPU und Startzeit werden angezeigt.
- [ ] **Prozessbaum:** Eltern-/Kindbeziehung wird übersichtlich dargestellt.
- [ ] **Priorität ändern (`nice`):** Wert auf z. B. `+10` erhöhen funktioniert ohne Root; negativer Wert (z. B. `-5`) meldet als normaler Benutzer sauber fehlende Berechtigung.
- [ ] **Pausieren (`SIGSTOP`) & Fortsetzen (`SIGCONT`):** Status wechselt auf `T` (Pausiert); Aktionsmenü aktiviert dynamisch „Fortsetzen" und deaktiviert „Pausieren".
- [ ] **Beenden (`SIGTERM`, `F4`):** Sicherheitsabfrage erscheint vor dem Senden; nach Bestätigung wird der Testprozess beendet.
- [ ] **Systemschutz:** Bei PID `1` oder VOID selbst sind destruktive Aktionen deaktiviert/geschützt.

---

## 6. Systemd-Dienste (`F9`)

- [ ] Unten rechts werden aktive Systemdienste angezeigt.
- [ ] `F9` öffnet den vollständigen Dienst-Dialog inkl. Suche, Status (`aktiv` / `inaktiv` / `fehlgeschlagen`), Protokollansicht (`journalctl`) und Wechsel zwischen System- und User-Diensten.
- [ ] Privilegierte Aktionen frieren die TUI als normaler Benutzer nicht ein (melden fehlende Berechtigung oder nutzen Polkit/`sudo -n`).

---

## 7. Terminalgröße, Resize & sauberes Beenden

- [ ] **Fenstergröße ändern:** Vergrößere und verkleinere das Terminalfenster (z. B. von schmal ~`80×22` bis groß/Vollbild). Bei schmalen Terminals wird die rechte Seitenleiste ausgeblendet; `F2` öffnet das Aktionsmenü weiterhin als Dialog.
- [ ] **Beenden über `Q` oder `F10`:** Terminal kehrt sauber zum ursprünglichen Shell-Puffer zurück, Cursor ist wieder sichtbar, Tastatureingabe (`echo test`) funktioniert normal.
- [ ] **Abbruch per `Strg+C` (`SIGINT`):** Saubere Wiederherstellung des Terminals ohne defektes Layout oder ausgeblendeten Cursor.

---

## 8. Deinstallation prüfen

Im entpackten Ordner `void-system-monitor-beta/`:

```bash
./uninstall.sh
# oder inkl. Entfernen von ~/.config/void-monitor:
./uninstall.sh --purge
```

- [ ] `~/.local/bin/void-monitor`, `~/.local/bin/vsm` und `.venv/` wurden sauber entfernt.
- [ ] Standard-`./uninstall.sh` behält `~/.config/void-monitor` bei; `--purge` entfernt sie zusätzlich.

---

## Rückmeldung geben

Falls dir ein Fehler, eine ungenaue Messanzeige, ein Anzeigeproblem in deinem Terminalemulator oder eine Verbesserungsidee auffällt, nutze bitte die Vorlage in **`BUG_REPORT.md`** und sende sie manuell per E-Mail, Chat oder Issue zurück.
