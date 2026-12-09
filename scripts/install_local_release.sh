#!/bin/bash
# Install the newest developer-preview build locally (apps + Lightroom plugins).
# Run before every release. Old apps go to the Trash; plugin installers replace
# their bundles atomically with rollback.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RELEASE_DIR="${1:-}"
APPS_DIR="${APPS_DIR:-/Applications}"
MODULES_DIR="${NEGATIVECUTTER_MODULES_DIR:-$HOME/Library/Application Support/Adobe/Lightroom/Modules}"
LOG_DIR="$HOME/Library/Logs/NegativeCutter"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/install-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG") 2>&1

if [ -z "$RELEASE_DIR" ]; then
  RELEASE_DIR="$(ls -d "$ROOT"/release/v*-developer-preview 2>/dev/null | sort -V | tail -1)"
fi
[ -d "$RELEASE_DIR" ] || { echo "ERROR: release dir not found: $RELEASE_DIR"; exit 1; }
echo "Release: $RELEASE_DIR"

pick() { ls "$RELEASE_DIR"/$1 2>/dev/null | head -1; }
STD_ZIP="$(pick 'NegativeCutter-Standalone-*.zip')"
DUST_ZIP="$(pick 'NegativeCutter-Dust-v*.zip')"
LR_ZIP="$(pick 'NegativeCutter-Lightroom-*.zip')"
DUST_LR_ZIP="$(pick 'NegativeCutter-Dust-Lightroom-*.zip')"
for z in "$STD_ZIP" "$DUST_ZIP" "$LR_ZIP" "$DUST_LR_ZIP"; do
  [ -f "$z" ] || { echo "ERROR: missing ZIP: $z"; exit 1; }
done

osascript -e 'tell application "NegativeCutter" to quit' >/dev/null 2>&1 || true
osascript -e 'tell application "NegativeCutter Dust" to quit' >/dev/null 2>&1 || true
sleep 1

TMP="$(mktemp -d /tmp/nc_install.XXXXXX)"
cleanup() { trash "$TMP" >/dev/null 2>&1 || mv "$TMP" "$HOME/.Trash/" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

ditto -x -k "$STD_ZIP" "$TMP/standalone"
ditto -x -k "$DUST_ZIP" "$TMP/dust"
ditto -x -k "$LR_ZIP" "$TMP/lr"
ditto -x -k "$DUST_LR_ZIP" "$TMP/dustlr"

install_app() {
  local name="$1" src
  src="$(find "$TMP" -maxdepth 4 -name "$name" -type d | head -1)"
  [ -n "$src" ] || { echo "ERROR: $name not found in ZIP"; exit 1; }
  if [ -e "$APPS_DIR/$name" ]; then
    echo "Trashing old $APPS_DIR/$name"
    trash "$APPS_DIR/$name"
  fi
  echo "Installing $APPS_DIR/$name"
  ditto "$src" "$APPS_DIR/$name"
  xattr -dr com.apple.quarantine "$APPS_DIR/$name" 2>/dev/null || true
}
install_app "NegativeCutter.app"
install_app "NegativeCutter Dust.app"

echo "Installing Lightroom crop plugin"
( cd "$TMP/lr/NegativeCutter-Lightroom" && ./install.sh )
echo "Installing Lightroom dust plugin"
( cd "$TMP/dustlr/NegativeCutter-Dust-Lightroom" && ./install.sh )

echo "Verifying installed apps"
codesign --verify --deep --strict "$APPS_DIR/NegativeCutter.app"
codesign --verify --deep --strict "$APPS_DIR/NegativeCutter Dust.app"
echo "Verifying installed engines"
"$MODULES_DIR/NegativeCutter-135.lrplugin/NegativeCutter/NegativeCutter" --self-test | head -c 200; echo
"$MODULES_DIR/NegativeCutter-Dust.lrplugin/NegativeCutter/NegativeCutter" --self-test | head -c 200; echo

echo "Done. Restart Lightroom Classic to load the updated plugins."
echo "Log: $LOG"
