#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${PROJECT_DIR}/.venv"
BIN_DIR="${VOID_BIN_DIR:-${HOME}/.local/bin}"
CONFIG_ROOT="${XDG_CONFIG_HOME:-${HOME}/.config}"
CONFIG_DIR="${CONFIG_ROOT}/void-monitor"
DEV_MODE=0

print_distro_python_help() {
    echo "       Installationshinweise je nach Linux-Distribution:" >&2
    echo "         Linux Mint / Ubuntu / Debian:" >&2
    echo "           sudo apt update && sudo apt install -y python3 python3-venv python3-pip" >&2
    echo "         Fedora:" >&2
    echo "           sudo dnf install -y python3 python3-pip" >&2
    echo "         Arch Linux:" >&2
    echo "           sudo pacman -S --needed python" >&2
}

for arg in "$@"; do
    case "${arg}" in
        --dev)
            DEV_MODE=1
            ;;
        -h|--help)
            cat <<'EOF'
VOID System Monitor — Installationsskript

Verwendung:
  ./install.sh          Standardinstallation im Benutzerkontext (~/.local/bin)
  ./install.sh --dev    Entwicklerinstallation (editable + pytest)

Umgebungsvariablen:
  VOID_BIN_DIR          Zielverzeichnis für Startbefehle (Standard: ~/.local/bin)
  XDG_CONFIG_HOME       Konfigurationsbasis (Standard: ~/.config)
EOF
            exit 0
            ;;
        *)
            echo "[VOID] FEHLER: Unbekannte Option '${arg}'. Hilfe mit: ./install.sh --help" >&2
            exit 1
            ;;
    esac
done

echo "[VOID] Installiere VOID System Monitor aus: ${PROJECT_DIR}"

if [ "$(uname -s)" != "Linux" ]; then
    echo "[VOID] FEHLER: VOID System Monitor unterstützt derzeit ausschließlich Linux." >&2
    exit 1
fi

if [ ! -f "${PROJECT_DIR}/pyproject.toml" ] || [ ! -d "${PROJECT_DIR}/src/void_monitor" ]; then
    echo "[VOID] FEHLER: Unvollständiges Paketverzeichnis (${PROJECT_DIR})." >&2
    echo "       Bitte das vollständige Archiv entpacken und ./install.sh im entpackten Ordner ausführen." >&2
    exit 1
fi

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "[VOID] HINWEIS: Installation als root erkannt. VOID benötigt keine dauerhaften Root-Rechte" >&2
    echo "       und sollte regulär als normaler Benutzer installiert werden." >&2
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "[VOID] FEHLER: python3 wurde nicht gefunden." >&2
    print_distro_python_help
    exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY_VER="$(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
    echo "[VOID] FEHLER: Python >= 3.10 erforderlich (gefunden: ${PY_VER})." >&2
    print_distro_python_help
    exit 1
fi

if ! python3 -c 'import venv, ensurepip' >/dev/null 2>&1; then
    echo "[VOID] FEHLER: Das Python-Modul 'venv'/'ensurepip' fehlt für eine isolierte Umgebung." >&2
    print_distro_python_help
    exit 1
fi

# Recreate broken or missing virtual environment cleanly (idempotent on re-run)
if [ -d "${VENV_DIR}" ] && [ ! -x "${VENV_DIR}/bin/pip" ]; then
    echo "[VOID] Bestehende unvollständige Umgebung wird neu erstellt..."
    rm -rf "${VENV_DIR}"
fi

if [ ! -d "${VENV_DIR}" ]; then
    echo "[VOID] Erstelle isolierte virtuelle Python-Umgebung in ${VENV_DIR}..."
    python3 -m venv "${VENV_DIR}"
fi

echo "[VOID] Aktualisiere Paketwerkzeuge (pip, setuptools, wheel)..."
if ! "${VENV_DIR}/bin/pip" install --quiet --upgrade pip "setuptools>=77.0.0" wheel; then
    echo "[VOID] FEHLER: Paketwerkzeuge konnten nicht installiert/aktualisiert werden." >&2
    echo "       Für die Erstinstallation wird eine aktive Internetverbindung (PyPI) benötigt." >&2
    exit 1
fi

if [ "${DEV_MODE}" -eq 1 ]; then
    echo "[VOID] Installiere VOID im Entwicklermodus (inkl. Test-Abhängigkeiten)..."
    if ! "${VENV_DIR}/bin/pip" install --quiet --editable "${PROJECT_DIR}[dev]"; then
        echo "[VOID] FEHLER: Entwicklerinstallation fehlgeschlagen (Netzwerk-/PyPI-Zugriff prüfen)." >&2
        exit 1
    fi
else
    echo "[VOID] Installiere VOID System Monitor und Abhängigkeiten isoliert in .venv..."
    if ! "${VENV_DIR}/bin/pip" install --quiet --upgrade "${PROJECT_DIR}"; then
        echo "[VOID] FEHLER: Abhängigkeiten konnten nicht installiert werden." >&2
        echo "       Bitte Internetverbindung prüfen und ./install.sh erneut ausführen." >&2
        exit 1
    fi
fi

mkdir -p "${BIN_DIR}"
ln -sfn "${VENV_DIR}/bin/void-monitor" "${BIN_DIR}/void-monitor"
ln -sfn "${VENV_DIR}/bin/vsm" "${BIN_DIR}/vsm"

if [ ! -f "${CONFIG_DIR}/config.toml" ] && [ -f "${PROJECT_DIR}/config/default.toml" ]; then
    mkdir -p "${CONFIG_DIR}"
    cp "${PROJECT_DIR}/config/default.toml" "${CONFIG_DIR}/config.toml"
    echo "[VOID] Standardkonfiguration angelegt: ${CONFIG_DIR}/config.toml"
fi

INSTALLED_VER="$("${BIN_DIR}/void-monitor" --version)"
echo "[VOID] Installation erfolgreich abgeschlossen: ${INSTALLED_VER}"
echo "       Startbefehle: void-monitor  |  vsm"

case ":${PATH}:" in
    *":${BIN_DIR}:"*)
        echo "[VOID] ${BIN_DIR} ist bereits im PATH enthalten."
        ;;
    *)
        echo "[VOID] HINWEIS: ${BIN_DIR} ist aktuell nicht in deinem PATH."
        echo "       Direktstart sofort möglich über: ${BIN_DIR}/void-monitor"
        echo "       Für dauerhaften Start als 'void-monitor' folgende Zeile in ~/.bashrc oder ~/.zshrc ergänzen:"
        echo "         export PATH=\"${BIN_DIR}:\${PATH}\""
        ;;
esac
