#!/usr/bin/env bash
# Integrity and runtime preflight checks happen before the installed target is
# moved. A failed preflight leaves the previous plugin untouched.
set -euo pipefail
umask 077

SOURCE="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/NegativeCutter-135.lrplugin}"
MODULES_DIR="${NEGATIVECUTTER_MODULES_DIR:-$HOME/Library/Application Support/Adobe/Lightroom/Modules}"
[[ -d "$SOURCE" && ! -L "$SOURCE" ]] || { echo "ERROR: source must be a real directory" >&2; exit 1; }
[[ -d "$MODULES_DIR" && ! -L "$MODULES_DIR" ]] || { echo "ERROR: Modules directory must be a real directory" >&2; exit 1; }
NAME="$(basename "$SOURCE")"
TARGET="$MODULES_DIR/$NAME"
STAGED="$MODULES_DIR/.${NAME}.staged"
BACKUP="$MODULES_DIR/.${NAME}.backup"
[[ ! -e "$STAGED" && ! -e "$BACKUP" ]] || { echo "ERROR: staging or backup already exists" >&2; exit 1; }
[[ ! -e "$TARGET" || ( -d "$TARGET" && ! -L "$TARGET" ) ]] || { echo "ERROR: target must be a real directory" >&2; exit 1; }
ENGINE="$SOURCE/NegativeCutter/NegativeCutter"
[[ -x "$ENGINE" ]] || { echo "ERROR: engine is missing or not executable: $ENGINE" >&2; exit 1; }

verify_manifest() {
  python3 - "$1" <<'PY'
import hashlib, re, sys
from pathlib import Path
root = Path(sys.argv[1]); manifest = root / 'RELEASE-MANIFEST.sha256'
if not manifest.is_file() or manifest.is_symlink(): raise SystemExit('ERROR: missing manifest')
seen=set(); expected=set(); root_real=root.resolve()
for line in manifest.read_text(encoding='utf-8').splitlines():
    target=None
    if line.startswith('link  '): rel, sep, target=line[6:].partition(' -> '); digest=None; assert sep
    else:
        m=re.fullmatch(r'([0-9a-f]{64})  ([^/][^\n]*)', line)
        if not m: raise SystemExit('ERROR: malformed manifest')
        digest, rel=m.groups()
    if rel.startswith('/') or '..' in Path(rel).parts or rel in seen: raise SystemExit('ERROR: unsafe manifest path')
    seen.add(rel); expected.add(rel); path=root/rel
    if target is not None:
        if not path.is_symlink() or Path(target).is_absolute() or not (path.parent / target).resolve().is_relative_to(root_real): raise SystemExit('ERROR: unsafe manifest symlink')
    elif not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest: raise SystemExit('ERROR: manifest checksum mismatch')
actual={p.relative_to(root).as_posix() for p in root.rglob('*') if (p.is_file() or p.is_symlink()) and p.name != manifest.name}
if actual != expected: raise SystemExit('ERROR: manifest exact release file set mismatch')
PY
}

rollback() {
  if [[ -e "$BACKUP" ]]; then
    # A second rename may already have placed the new target.  Preserve the
    # previous plugin deterministically until backup removal marks commit.
    rm -rf "$TARGET"
    mv "$BACKUP" "$TARGET"
  fi
  rm -rf "$STAGED"
}
committed=0
finish() {
  status=$?
  if [[ "$committed" != 1 ]]; then rollback; echo "Install failed; staged=$STAGED target=$TARGET" >&2; fi
  exit "$status"
}
trap finish EXIT
trap 'exit 1' INT TERM
verify_manifest "$SOURCE"
[[ "${NEGATIVECUTTER_TEST_SKIP_CODESIGN:-0}" == 1 ]] || codesign --verify --deep --strict "$SOURCE/NegativeCutter/NegativeCutter"

self_test() {
  local root="$1" engine="$1/NegativeCutter/NegativeCutter" output
  output="$("$engine" --self-test 2>&1)" || {
    echo "ERROR: engine preflight failed before installation: $output" >&2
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

self_test "$SOURCE"
ditto "$SOURCE" "$STAGED"
verify_manifest "$STAGED"
[[ "${NEGATIVECUTTER_TEST_SKIP_CODESIGN:-0}" == 1 ]] || codesign --verify --deep --strict "$STAGED/NegativeCutter/NegativeCutter"
self_test "$STAGED"
if [[ -e "$TARGET" ]]; then mv "$TARGET" "$BACKUP"; fi
if [[ "${NEGATIVECUTTER_TEST_FAIL_SECOND_RENAME:-0}" == 1 ]]; then false; fi
mv "$STAGED" "$TARGET"
if [[ "${NEGATIVECUTTER_TEST_FAIL_AFTER_SWAP:-0}" == 1 ]]; then false; fi
rm -rf "$BACKUP"
committed=1
trap - EXIT INT TERM
echo "Installed $NAME into $MODULES_DIR"
echo "Installed plugin path: $TARGET"
echo "Restart Lightroom to load the updated plugin."
