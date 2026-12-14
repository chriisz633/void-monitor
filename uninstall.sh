#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${VOID_BIN_DIR:-${HOME}/.local/bin}"
CONFIG_ROOT="${XDG_CONFIG_HOME:-${HOME}/.config}"
CONFIG_DIR="${CONFIG_ROOT}/void-monitor"
PURGE_CONFIG=0

for arg in "$@"; do
    case "${arg}" in
        --purge)
            PURGE_CONFIG=1
            ;;
        -h|--help)
            cat <<'EOF'
VOID System Monitor — Deinstallationsskript

Verwendung:
  ./uninstall.sh          Entfernt Startbefehle und virtuelle Umgebung (.venv)
  ./uninstall.sh --purge  Entfernt zusätzlich die Benutzerkonfiguration (~/.config/void-monitor)
EOF
            exit 0
            ;;
        *)
            echo "[VOID] FEHLER: Unbekannte Option '${arg}'. Hilfe mit: ./uninstall.sh --help" >&2
            exit 1
            ;;
    esac
done

echo "[VOID] Deinstalliere VOID System Monitor..."

for cmd in void-monitor vsm; do
    if [ -L "${BIN_DIR}/${cmd}" ] || [ -f "${BIN_DIR}/${cmd}" ]; then
        rm -f "${BIN_DIR}/${cmd}"
        echo "[VOID] Entfernt: ${BIN_DIR}/${cmd}"
    fi
done

if [ -d "${PROJECT_DIR}/.venv" ]; then
    rm -rf "${PROJECT_DIR}/.venv"
    echo "[VOID] Virtuelle Umgebung entfernt: ${PROJECT_DIR}/.venv"
fi

if [ "${PURGE_CONFIG}" -eq 1 ]; then
    if [ -d "${CONFIG_DIR}" ]; then
        rm -rf "${CONFIG_DIR}"
        echo "[VOID] Benutzerkonfiguration entfernt: ${CONFIG_DIR}"
    fi
else
    echo "[VOID] Hinweis: Benutzerkonfiguration (${CONFIG_DIR}) wurde beibehalten."
    echo "       Zum Mitlöschen der Konfiguration nutze: ./uninstall.sh --purge"
fi

echo "[VOID] Deinstallation abgeschlossen."
echo "       Das Repository-Verzeichnis (${PROJECT_DIR}) kann bei Bedarf manuell entfernt werden."
