#!/usr/bin/env bash
# JS8-tracker installer for Linux Mint / Ubuntu / Debian.
#
#   ./install.sh                 set up (or update) everything in this folder
#   ./install.sh --fcc           also build the offline US callsign database
#   ./install.sh --canada        also build the offline Canadian callsign database
#   ./install.sh --sdr           also get the tools for listening to online SDRs (KiwiSDR)
#   ./install.sh --service       also start JS8-tracker automatically at login (systemd)
#   ./install.sh --dev           also install the test tools (pytest)
#   ./install.sh --call KE8SWO --grid EN82   set your station without being asked
#
# Safe to run again: it keeps your database and settings and only brings the
# Python packages up to date. It never touches JS8Call or anything outside
# this folder, except ~/.config/systemd/user/ when you ask for --service.

set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")"
HERE="$(pwd)"

WANT_FCC=0 WANT_CANADA=0 WANT_SERVICE=0 WANT_DEV=0 WANT_SDR=0
CALL="" GRID=""

usage() { sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --fcc) WANT_FCC=1 ;;
    --canada) WANT_CANADA=1 ;;
    --sdr) WANT_SDR=1 ;;
    --service) WANT_SERVICE=1 ;;
    --dev) WANT_DEV=1 ;;
    --call) CALL="${2:-}"; shift ;;
    --grid) GRID="${2:-}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1"; echo; usage; exit 1 ;;
  esac
  shift
done

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# ── 1. Python ─────────────────────────────────────────────
say "Checking Python"
command -v python3 >/dev/null || fail "python3 is not installed. Run: sudo apt install python3 python3-venv"
python3 - <<'EOF' || fail "JS8-tracker needs Python 3.11 or newer (found $(python3 --version 2>&1))."
import sys
sys.exit(0 if sys.version_info >= (3, 11) else 1)
EOF
echo "$(python3 --version) OK"

# Linux Mint and Ubuntu leave out the venv module until python3-venv is installed.
if ! python3 -c "import ensurepip, venv" >/dev/null 2>&1; then
  say "Installing python3-venv (needs your password once)"
  command -v apt-get >/dev/null || fail "Install the Python venv module for your system, then run this again."
  sudo apt-get update
  sudo apt-get install -y python3-venv python3-pip
fi

# ── 2. Virtual environment and packages ───────────────────
if [ ! -x venv/bin/python ]; then
  say "Creating the virtual environment (venv/)"
  python3 -m venv venv
else
  say "Using the existing virtual environment (venv/)"
fi

say "Installing Python packages"
venv/bin/python -m pip install --quiet --upgrade pip
venv/bin/python -m pip install --quiet -r requirements.txt
if [ "$WANT_DEV" = 1 ]; then
  venv/bin/python -m pip install --quiet -r requirements-dev.txt
fi
venv/bin/python -c "import fastapi, uvicorn, requests, pydantic, multipart" \
  || fail "Python packages did not install. Scroll up for pip's message."
echo "Packages OK"

chmod +x js8t-backup 2>/dev/null || true

# ── 3. Your station ───────────────────────────────────────
if [ ! -f station_config.json ]; then
  if [ -z "$CALL" ] && [ -t 0 ]; then
    say "Your station"
    read -r -p "Your callsign (Enter to skip and set it later in Settings): " CALL
    if [ -n "$CALL" ]; then
      read -r -p "Your grid, e.g. EN82 (Enter to look it up automatically): " GRID
    fi
  fi
  if [ -n "$CALL" ]; then
    CALL="$(echo "$CALL" | tr '[:lower:]' '[:upper:]' | tr -d ' ')"
    GRID="$(echo "$GRID" | tr -d ' ')"
    if venv/bin/python - "$CALL" "$GRID" <<'EOF'
import json, re, sys
call, grid = sys.argv[1], sys.argv[2]
if not re.match(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,3}[A-Z](/[A-Z0-9]{1,4})?$", call):
    sys.exit(f"'{call}' does not look like a callsign; skipped. Set it in Settings instead.")
if grid and not re.fullmatch(r"[A-Ra-r]{2}[0-9]{2}([A-Xa-x]{2})?", grid):
    print(f"'{grid}' does not look like a grid; it will be looked up instead.")
    grid = ""
with open("station_config.json", "w") as f:
    json.dump({"callsign": call, "grid": grid}, f)
print(f"Saved station_config.json: {call} {grid}".rstrip())
EOF
    then :; else true; fi
  fi
else
  say "Keeping your existing station_config.json"
fi

# ── 4. Optional offline callsign databases ────────────────
if [ "$WANT_FCC" = 1 ]; then
  say "Building the offline FCC database (about 35 MB download, 1-2 minutes)"
  venv/bin/python setup_fcc_db.py
fi
if [ "$WANT_CANADA" = 1 ]; then
  say "Building the offline Canadian database"
  venv/bin/python setup_canada_db.py
fi

# ── 5. Optional tools for online SDRs ─────────────────────
if [ "$WANT_SDR" = 1 ]; then
  say "Getting the online SDR tools (about 11 MB download)"
  venv/bin/python setup_sdr.py
fi

# ── 6. Optional start at login ────────────────────────────
if [ "$WANT_SERVICE" = 1 ]; then
  say "Installing the systemd user service"
  mkdir -p "$HOME/.config/systemd/user"
  sed -e "s#/home/milton/radio/js8-tracker#$HERE#g" setup/js8tracker.service \
    > "$HOME/.config/systemd/user/js8tracker.service"
  systemctl --user daemon-reload
  systemctl --user enable --now js8tracker
  echo "Started. Check it with: systemctl --user status js8tracker"
  echo "Note: if your start_radio.sh also starts the tracker, use one or the other, not both."
fi

# ── Done ──────────────────────────────────────────────────
say "JS8-tracker is installed in $HERE"
cat <<EOF

To run it:
  cd "$HERE"
  venv/bin/python js8_tracker_backend.py
then open http://127.0.0.1:5000 in your browser.

Still to do by hand (see README, "Configure JS8Call"):
  - JS8Call: File > Settings > Reporting: UDP Server 127.0.0.1 port 2237
  - JS8Call: enable the UDP Server API on 127.0.0.1 port 2239
EOF
[ -f fcc_offline.db ] || echo "  - Optional: ./install.sh --fcc for offline US callsign lookups"
[ -f "$HOME/.config/js8_gt_bridge/hamqth.json" ] || echo "  - Optional: HamQTH login for non-US grid lookups (README, "HamQTH credentials")"
echo
