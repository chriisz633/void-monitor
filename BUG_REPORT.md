# VOID System Monitor — Fehlerbericht (Beta-Feedback)

Bitte kopiere diese Vorlage, fülle die zutreffenden Felder aus und sende den Bericht manuell (z. B. per E-Mail, Chat oder privatem GitHub-Issue) zurück.

> **Hinweis:** VOID System Monitor überträgt **keine** Systemdaten automatisch. Du entscheidest selbst, welche Angaben du teilst. Bitte entferne vor dem Versenden ggf. persönliche Pfade, Benutzernamen oder Zugangsdaten aus eigenen Logs.

---

## Optionale Hilfsbefehle zum schnellen Auslesen der Systemdaten

Führe diese lokalen Befehle im Terminal aus, um die Basisinformationen direkt zu kopieren:

```bash
grep -E '^(PRETTY_NAME|VERSION)=' /etc/os-release
uname -r
python3 --version
void-monitor --version
echo "TERM=${TERM} | Größe: $(tput cols)x$(tput lines)"
```

---

## Fehlerbericht-Vorlage

### Systemumgebung
- **Linux-Distribution:** *(z. B. Linux Mint 21.3 / Ubuntu 24.04 / Debian 12 / Fedora 41 / Arch Linux)*
- **Kernel-Version (`uname -r`):**
- **Python-Version (`python3 --version`):**
- **VOID-Version (`void-monitor --version`):**
- **Terminalemulator & Fenstergröße (optional):** *(z. B. GNOME Terminal, Konsole, Alacritty, Kitty, tmux — `120×34`)*
- **GPU / Speicher-Setup (optional, falls relevant):** *(z. B. NVIDIA / AMD / Intel, LUKS/LVM)*

### Fehlermeldung
```text
(Hier genaue Fehlermeldung, Ausgabe von install.sh oder Python-Traceback einfügen — oder "Keine Fehlermeldung")
```

### Reproduktionsschritte
1. Starte `void-monitor` (oder `./install.sh`)
2. Navigiere zu / drücke Taste …
3. …
4. Problem tritt auf

### Erwartetes Verhalten
*(Was hätte passieren sollen?)*

### Tatsächliches Verhalten
*(Was ist stattdessen passiert?)*

### Zusätzliche Hinweise / Verbesserungsvorschläge (optional)
*(z. B. Häufigkeit des Fehlers, Lesbarkeit im Terminal, gewünschte Funktion)*
