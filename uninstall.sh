#!/usr/bin/env bash
# Uninstall helper for assistant-tinyASR.
#
# By default, stops/disables/removes the systemd user service only.
# Pass --remove-venv and/or --remove-cache for a fuller cleanup.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/tinyasr"
SERVICE_NAME="tinyasr-dictate.service"
SERVICE_PATH="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/${SERVICE_NAME}"
PID_FILE="/tmp/tinyasr-dictate.pid"

REMOVE_VENV=false
REMOVE_CACHE=false

usage() {
    cat <<EOF
Usage: ./uninstall.sh [options]

Options:
  --remove-venv   Also delete ${VENV_DIR}
  --remove-cache  Also delete cached models under ${CACHE_DIR}
  --all           Same as --remove-venv --remove-cache
  -h, --help      Show this help message and exit
EOF
}

log() { printf "\033[1;34m==>\033[0m %s\n" "$*"; }
ok()  { printf "  \033[1;32m[ok]\033[0m %s\n" "$*"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --remove-venv)  REMOVE_VENV=true; shift ;;
        --remove-cache) REMOVE_CACHE=true; shift ;;
        --all)          REMOVE_VENV=true; REMOVE_CACHE=true; shift ;;
        -h|--help)      usage; exit 0 ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

log "Stopping and removing ${SERVICE_NAME}..."
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop "$SERVICE_NAME" 2>/dev/null || true
    systemctl --user disable "$SERVICE_NAME" 2>/dev/null || true
fi

if [[ -f "$SERVICE_PATH" ]]; then
    rm -f "$SERVICE_PATH"
    ok "Removed ${SERVICE_PATH}"
else
    ok "Service file not present (${SERVICE_PATH})"
fi

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || true
fi

if [[ -f "$PID_FILE" ]]; then
    rm -f "$PID_FILE"
    ok "Removed stale PID file (${PID_FILE})"
fi

if $REMOVE_VENV; then
    if [[ -d "$VENV_DIR" ]]; then
        rm -rf "$VENV_DIR"
        ok "Removed ${VENV_DIR}"
    else
        ok "Virtual environment not present (${VENV_DIR})"
    fi
fi

if $REMOVE_CACHE; then
    if [[ -d "$CACHE_DIR" ]]; then
        rm -rf "$CACHE_DIR"
        ok "Removed ${CACHE_DIR}"
    else
        ok "Model cache not present (${CACHE_DIR})"
    fi
fi

printf "\n\033[1;32mUninstall complete.\033[0m Project source files were left untouched.\n"
