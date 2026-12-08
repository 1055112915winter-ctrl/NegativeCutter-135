#!/usr/bin/env bash
# Install the NegativeCutter Dust Lightroom plugin with backup and rollback.
set -euo pipefail

SOURCE="$(cd "$(dirname "$0")" && pwd)"
NAME="NegativeCutter-Dust.lrplugin"
MODULES_DIR="${NEGATIVECUTTER_MODULES_DIR:-$HOME/Library/Application Support/Adobe/Lightroom/Modules}"
TARGET="$MODULES_DIR/$NAME"
STAGED="$MODULES_DIR/.${NAME}.staged"
BACKUP="$MODULES_DIR/.${NAME}.backup"
MANIFEST="RELEASE-MANIFEST.sha256"
committed=0

rollback() {
  if [[ -e "$TARGET" && -e "$BACKUP" ]]; then
    rm -rf "$TARGET"
    mv "$BACKUP" "$TARGET"
  fi
  rm -rf "$STAGED"
}

finish() {
  local status=$?
  if [[ "$committed" != 1 && $status -ne 0 ]]; then
    rollback
    echo "Install failed; previous plugin restored." >&2
  fi
  exit "$status"
}
trap finish EXIT
trap 'exit 1' INT TERM

[[ -d "$SOURCE/$NAME" ]] || {
  echo "ERROR: run install.sh from the extracted ZIP root." >&2
  exit 1
}
[[ -d "$MODULES_DIR" || ! -e "$MODULES_DIR" ]] || {
  echo "ERROR: Modules path is not a directory: $MODULES_DIR" >&2
  exit 1
}
mkdir -p "$MODULES_DIR"

verify_manifest() {
  local root="$1"
  [[ -f "$root/$MANIFEST" ]] || return 0
  python3 - "$root" "$MANIFEST" <<'PY'
import hashlib, re, sys
from pathlib import Path
root = Path(sys.argv[1])
manifest = root / sys.argv[2]
for line in manifest.read_text(encoding="utf-8").splitlines():
    if line.startswith("link  "):
        rel, target = line[6:].split(" -> ", 1)
        path = root / rel
        if not path.is_symlink() or str(path.readlink()) != target:
            raise SystemExit(f"ERROR: link mismatch: {rel}")
        continue
    digest, rel = line.split("  ", 1)
    path = root / rel
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit(f"ERROR: manifest mismatch: {rel}")
PY
}

self_test() {
  local engine="$1/NegativeCutter/NegativeCutter"
  local output
  output="$("$engine" --self-test 2>&1)" || {
    echo "ERROR: engine preflight failed: $output" >&2
    exit 1
  }
  python3 - "$output" "$(uname -m)" <<'PY'
import json, sys
payload = json.loads(sys.argv[1])
if payload.get("ok") is not True or payload.get("errorCode") != "OK":
    raise SystemExit("ERROR: engine self-test rejected release: " + str(payload))
expected = sys.argv[2]
actual = payload.get("architecture")
if expected in {"arm64", "x86_64"} and actual != expected:
    raise SystemExit(f"ERROR: engine architecture {actual!r} does not match host {expected!r}")
PY
}

verify_manifest "$SOURCE/$NAME"
codesign --verify --deep --strict "$SOURCE/$NAME/NegativeCutter/NegativeCutter"
self_test "$SOURCE/$NAME"

rm -rf "$STAGED"
ditto "$SOURCE/$NAME" "$STAGED"
verify_manifest "$STAGED"
self_test "$STAGED"

if [[ -e "$TARGET" ]]; then
  rm -rf "$BACKUP"
  mv "$TARGET" "$BACKUP"
fi
mv "$STAGED" "$TARGET"
committed=1
rm -rf "$BACKUP"
trap - EXIT INT TERM

echo "Installed $NAME into $MODULES_DIR"
echo "Restart Lightroom to load the updated plugin."
