#!/usr/bin/env bash
# Setup script for assistant-tinyASR (Pop!_OS / Ubuntu / Debian Linux).
#
# Creates .venv, installs Python dependencies, checks (and optionally installs)
# system packages, verifies input-group access for evdev hotkeys, pre-caches
# the selected TinyASR model pack, and installs/enables the systemd user unit.
#
# Usage:
#   ./setup.sh [options]
#
# Run `./setup.sh --help` for all options.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
SERVICE_NAME="tinyasr-dictate.service"
SERVICE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_PATH="${SERVICE_DIR}/${SERVICE_NAME}"

# Defaults (override via flags or environment variables)
HOTKEY="${TINYASR_HOTKEY:-insert}"
MODEL="${TINYASR_MODEL:-en-es-it-pt}"
LANGUAGE="${TINYASR_LANGUAGE:-en}"
THREADS="${TINYASR_THREADS:-4}"
INSTALL_APT=false
SKIP_APT_CHECK=false
SKIP_DOWNLOAD=false
SKIP_SERVICE=false
START_SERVICE=true
ADD_INPUT_GROUP=false

usage() {
    cat <<EOF
Usage: ./setup.sh [options]

Options:
  --hotkey KEY        Push-to-talk hotkey for systemd daemon (default: ${HOTKEY})
  --model PACK        TinyASR model pack ID or path (default: ${MODEL})
  --language CODE     Language code inside pack, or 'auto' (default: ${LANGUAGE})
  --threads N         CPU inference threads (default: ${THREADS})
  --install-deps      Install missing apt packages (uses sudo)
  --skip-apt-check    Skip checking/installing system apt packages
  --add-input-group   Add \$USER to the 'input' group if missing (uses sudo)
  --no-download       Do not pre-download the model pack into ~/.cache/tinyasr/
  --skip-service      Do not write or enable ${SERVICE_NAME}
  --no-start          Write and enable the service, but do not start/restart it
  -h, --help          Show this help message and exit

Examples:
  ./setup.sh
  ./setup.sh --install-deps --add-input-group
  ./setup.sh --hotkey rightalt --model en-ru-uk --language auto
  ./setup.sh --skip-service --no-download
EOF
}

log()  { printf "\033[1;34m==>\033[0m %s\n" "$*"; }
ok()   { printf "  \033[1;32m[ok]\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m[warn]\033[0m %s\n" "$*" >&2; }
err()  { printf "  \033[1;31m[error]\033[0m %s\n" "$*" >&2; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hotkey)          HOTKEY="$2"; shift 2 ;;
        --model)           MODEL="$2"; shift 2 ;;
        --language)        LANGUAGE="$2"; shift 2 ;;
        --threads)         THREADS="$2"; shift 2 ;;
        --install-deps)    INSTALL_APT=true; shift ;;
        --skip-apt-check)  SKIP_APT_CHECK=true; shift ;;
        --add-input-group) ADD_INPUT_GROUP=true; shift ;;
        --no-download)     SKIP_DOWNLOAD=true; shift ;;
        --skip-service)    SKIP_SERVICE=true; shift ;;
        --no-start)        START_SERVICE=false; shift ;;
        -h|--help)         usage; exit 0 ;;
        *)
            err "Unknown option: $1"
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "$(uname -s)" != "Linux" ]]; then
    err "This setup script currently supports Linux only (detected: $(uname -s))."
    exit 1
fi

if ! [[ "$THREADS" =~ ^[0-9]+$ ]] || (( THREADS < 1 || THREADS > 64 )); then
    err "--threads must be an integer between 1 and 64 (got: $THREADS)."
    exit 2
fi

SESSION_TYPE="${XDG_SESSION_TYPE:-unknown}"
if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
    SESSION_TYPE="wayland"
fi
log "Project: ${SCRIPT_DIR}"
log "Session: ${SESSION_TYPE} | Hotkey: ${HOTKEY} | Model: ${MODEL} | Lang: ${LANGUAGE} | Threads: ${THREADS}"

# ---------------------------------------------------------------------------
# 1. System package checks
# ---------------------------------------------------------------------------
check_system_deps() {
    log "Checking system dependencies..."
    local missing_pkgs=()

    if command -v python3 >/dev/null 2>&1; then
        ok "python3: $(python3 --version 2>&1)"
    else
        err "python3 is required."
        missing_pkgs+=("python3")
    fi

    if python3 -c "import venv" >/dev/null 2>&1; then
        ok "python3-venv module available"
    else
        warn "python3-venv is missing"
        missing_pkgs+=("python3-venv")
    fi

    # Audio capture (at least one required)
    if command -v pw-record >/dev/null 2>&1; then
        ok "Audio capture: pw-record"
    elif command -v parecord >/dev/null 2>&1; then
        ok "Audio capture: parecord"
    elif command -v arecord >/dev/null 2>&1; then
        ok "Audio capture: arecord"
    else
        warn "No supported audio recorder found (pw-record / parecord / arecord)"
        missing_pkgs+=("pipewire-bin")
    fi

    # Clipboard + typing based on display server
    if [[ "$SESSION_TYPE" == "wayland" ]]; then
        if command -v wl-copy >/dev/null 2>&1; then
            ok "Wayland clipboard: wl-copy"
        else
            warn "wl-copy missing (needed for Wayland clipboard copy)"
            missing_pkgs+=("wl-clipboard")
        fi

        if command -v wtype >/dev/null 2>&1; then
            ok "Wayland typing: wtype"
        else
            warn "wtype missing (needed for Wayland typing into active window)"
            missing_pkgs+=("wtype")
        fi
    else
        if command -v xclip >/dev/null 2>&1; then
            ok "X11 clipboard: xclip"
        else
            warn "xclip missing (needed for X11 clipboard copy)"
            missing_pkgs+=("xclip")
        fi

        if command -v xdotool >/dev/null 2>&1; then
            ok "X11 typing: xdotool"
        else
            warn "xdotool missing (needed for X11 typing into active window)"
            missing_pkgs+=("xdotool")
        fi
    fi

    # Overlay pill dependencies (system Python PyGObject + gtk-layer-shell)
    if /usr/bin/python3 -c "import gi; gi.require_version('Gtk', '3.0')" >/dev/null 2>&1; then
        ok "Overlay pill GTK3 bindings (system PyGObject)"
    else
        warn "System python3-gi / GTK3 bindings missing (needed for indicator.py)"
        missing_pkgs+=("python3-gi" "gir1.2-gtk-3.0")
    fi

    if [[ -e /usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0 ]]; then
        ok "Overlay pill layer-shell library (libgtk-layer-shell0)"
    else
        warn "libgtk-layer-shell.so.0 missing (overlay pill may not float without focus steal)"
        missing_pkgs+=("libgtk-layer-shell0")
    fi

    # Optional notifications for --toggle mode
    if command -v notify-send >/dev/null 2>&1; then
        ok "Notifications: notify-send"
    else
        warn "Optional: notify-send (libnotify-bin) not installed (only used in --toggle mode)"
    fi

    # Install missing packages if requested
    if (( ${#missing_pkgs[@]} > 0 )); then
        # Deduplicate package list
        local unique_pkgs=()
        mapfile -t unique_pkgs < <(printf "%s\n" "${missing_pkgs[@]}" | awk '!seen[$0]++')
        if $INSTALL_APT; then
            if command -v apt-get >/dev/null 2>&1; then
                log "Installing missing apt packages: ${unique_pkgs[*]}"
                sudo apt-get update
                sudo apt-get install -y "${unique_pkgs[@]}"
            else
                err "apt-get not found; install manually: ${unique_pkgs[*]}"
                exit 1
            fi
        else
            warn "Missing system packages: ${unique_pkgs[*]}"
            warn "Re-run with --install-deps or run:"
            warn "  sudo apt install ${unique_pkgs[*]}"
        fi
    fi
}

if ! $SKIP_APT_CHECK; then
    check_system_deps
fi

# ---------------------------------------------------------------------------
# 2. Input group check (needed for evdev global hold-to-talk in daemon.py)
# ---------------------------------------------------------------------------
log "Checking input-group permissions for evdev hotkeys..."
NEED_RELOGIN=false
if id -nG "$USER" | tr ' ' '\n' | grep -qx "input"; then
    ok "User '${USER}' is in the 'input' group"
else
    if $ADD_INPUT_GROUP; then
        log "Adding '${USER}' to the 'input' group..."
        sudo usermod -aG input "$USER"
        ok "Added '${USER}' to 'input' (log out and log back in to apply)"
        NEED_RELOGIN=true
    else
        warn "User '${USER}' is NOT in the 'input' group."
        warn "Push-to-talk daemon needs it to read /dev/input/event*."
        warn "Fix with: sudo usermod -aG input \"\$USER\" (then log out & back in),"
        warn "or re-run this script with --add-input-group."
        warn "Alternatively, use 'dictate.py --toggle' bound to an OS shortcut."
    fi
fi

# ---------------------------------------------------------------------------
# 3. Executable bits on scripts
# ---------------------------------------------------------------------------
chmod +x "${SCRIPT_DIR}/daemon.py" "${SCRIPT_DIR}/dictate.py" "${SCRIPT_DIR}/indicator.py"

# ---------------------------------------------------------------------------
# 4. Python virtual environment & dependencies
# ---------------------------------------------------------------------------
log "Setting up Python virtual environment at ${VENV_DIR}..."
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    python3 -m venv "$VENV_DIR"
    ok "Created virtual environment"
else
    ok "Reusing existing virtual environment"
fi

log "Installing Python requirements..."
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null
"${VENV_DIR}/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"
ok "Installed requirements from requirements.txt"

# ---------------------------------------------------------------------------
# 5. Pre-download / verify TinyASR model cache
# ---------------------------------------------------------------------------
if ! $SKIP_DOWNLOAD; then
    log "Ensuring TinyASR model pack '${MODEL}' is cached (~/.cache/tinyasr/)..."
    "${VENV_DIR}/bin/python" - "$MODEL" "$THREADS" <<'PY'
import sys
from tinyasr import Model
model_id, threads = sys.argv[1], int(sys.argv[2])
m = Model(model_id, threads=threads)
print(f"  [ok] Model '{model_id}' ready. Languages: {', '.join(m.languages)}")
PY
else
    log "Skipping model pre-download (--no-download)."
fi

# ---------------------------------------------------------------------------
# 6. Install & enable systemd user service
# ---------------------------------------------------------------------------
if ! $SKIP_SERVICE; then
    log "Configuring systemd user service (${SERVICE_PATH})..."
    mkdir -p "$SERVICE_DIR"

    EXEC_FLAGS="--offline --hotkey ${HOTKEY} --model ${MODEL} --language ${LANGUAGE} --threads ${THREADS} --no-log-text --no-clipboard"
    if $SKIP_DOWNLOAD; then
        # Avoid breaking startup if the user skipped caching the model.
        EXEC_FLAGS="--hotkey ${HOTKEY} --model ${MODEL} --language ${LANGUAGE} --threads ${THREADS} --no-log-text --no-clipboard"
    fi

    cat > "$SERVICE_PATH" <<EOF
[Unit]
Description=TinyASR Push-to-Talk Dictation Daemon
After=graphical-session.target pipewire.service
PartOf=graphical-session.target

[Service]
Type=simple
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${VENV_DIR}/bin/python ${SCRIPT_DIR}/daemon.py ${EXEC_FLAGS}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target default.target
EOF
    ok "Wrote ${SERVICE_PATH}"

    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload
        systemctl --user enable "$SERVICE_NAME" >/dev/null
        ok "Enabled ${SERVICE_NAME}"

        if $START_SERVICE && ! $NEED_RELOGIN; then
            systemctl --user restart "$SERVICE_NAME"
            sleep 1
            if systemctl --user is-active --quiet "$SERVICE_NAME"; then
                ok "Service is active and running"
            else
                warn "Service did not stay active. Check logs with:"
                warn "  journalctl --user -u ${SERVICE_NAME} -n 30 --no-pager"
            fi
        elif $NEED_RELOGIN; then
            warn "Skipped starting ${SERVICE_NAME} until you log out and back in for 'input' group."
        else
            ok "Skipped starting service (--no-start)"
        fi
    else
        warn "systemctl not found; start manually with:"
        warn "  ${VENV_DIR}/bin/python ${SCRIPT_DIR}/daemon.py --hotkey ${HOTKEY}"
    fi
else
    log "Skipping systemd service setup (--skip-service)."
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
printf "\n\033[1;32mSetup complete!\033[0m\n"
cat <<EOF
  Hold [${HOTKEY}] to dictate, release to copy & type into the active window.

Useful commands:
  Status:    systemctl --user status ${SERVICE_NAME}
  Logs:      journalctl --user -u ${SERVICE_NAME} -f
  Restart:   systemctl --user restart ${SERVICE_NAME}
  Packs:     ${VENV_DIR}/bin/python ${SCRIPT_DIR}/dictate.py --list-models
  Docs:      ${SCRIPT_DIR}/DOCUMENTATION.md
EOF
