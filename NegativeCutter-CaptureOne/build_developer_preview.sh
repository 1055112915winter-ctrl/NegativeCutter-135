#!/usr/bin/env bash
# Build an explicitly unnotarized Capture One developer-preview archive.
# This is a host-acceptance candidate, not a Developer ID distribution build.
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPOSITORY_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="$(PYTHONPATH="$SCRIPT_DIR" /usr/bin/python3 -c 'from negativecutter_captureone import __version__; print(__version__)')"
TARGET_ARCH="${PYI_TARGET_ARCH:-$(uname -m)}"
MIN_MACOS_VERSION="${NEGATIVECUTTER_MIN_MACOS_VERSION:-14.0}"
OUTPUT_ZIP="${NEGATIVECUTTER_CAPTUREONE_OUTPUT_ZIP:-$REPOSITORY_ROOT/release/NegativeCutter-CaptureOne-v${VERSION}-macos-${TARGET_ARCH}-UNNOTARIZED-DEVELOPER-PREVIEW.zip}"
FIXTURE_135="${NEGATIVECUTTER_RELEASE_135_FIXTURE:-$REPOSITORY_ROOT/test_files/52191.tif}"
FIXTURE_EXIF5="${NEGATIVECUTTER_RELEASE_EXIF5_FIXTURE:-$REPOSITORY_ROOT/test_files/未标题(1).tif}"
FIXTURE_EXIF7="${NEGATIVECUTTER_RELEASE_EXIF7_FIXTURE:-$REPOSITORY_ROOT/test_files/Untitled (3).tif}"
TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/negativecutter-captureone-release.XXXXXX")"
STAGE="$TEMP_ROOT/NegativeCutter-CaptureOne"
EXTRACTED="$TEMP_ROOT/extracted"
ARCHIVE_ROOT="$TEMP_ROOT/archive-root"
BUILD_COMPLETE=0

cleanup() {
  exit_code=$?
  if [[ "$BUILD_COMPLETE" -ne 1 && "$exit_code" -ne 0 ]]; then
    rm -f -- "$OUTPUT_ZIP"
  fi
  rm -rf -- "$TEMP_ROOT"
}
trap cleanup EXIT HUP INT TERM

[[ "$TARGET_ARCH" == arm64 ]] || {
  echo "ERROR: the declared Capture One developer-preview baseline is arm64" >&2
  exit 2
}
for fixture in "$FIXTURE_135" "$FIXTURE_EXIF5" "$FIXTURE_EXIF7"; do
  [[ -f "$fixture" && ! -L "$fixture" ]] || {
    echo "ERROR: missing or symlinked release fixture: $fixture" >&2
    exit 1
  }
done

ENGINE_SOURCE="${NEGATIVECUTTER_CAPTUREONE_ENGINE_SOURCE:-}"
if [[ -z "$ENGINE_SOURCE" ]]; then
  export MACOSX_DEPLOYMENT_TARGET="$MIN_MACOS_VERSION"
  export PYI_TARGET_ARCH="$TARGET_ARCH"
  python3 -m PyInstaller --noconfirm --clean \
    --distpath "$TEMP_ROOT/dist" --workpath "$TEMP_ROOT/work" \
    "$REPOSITORY_ROOT/NegativeCutter-135.lrplugin/NegativeCutter.spec"
  ENGINE_SOURCE="$TEMP_ROOT/dist/NegativeCutter"
fi
[[ -x "$ENGINE_SOURCE/NegativeCutter" ]] || {
  echo "ERROR: built engine is missing: $ENGINE_SOURCE/NegativeCutter" >&2
  exit 1
}

mkdir -p "$STAGE/bin" "$STAGE/negativecutter_captureone" "$STAGE/scripts" "$STAGE/engine"
cp "$SCRIPT_DIR/install.sh" "$SCRIPT_DIR/README.md" "$SCRIPT_DIR/HOST_CAPABILITIES.md" \
  "$REPOSITORY_ROOT/packaging/unnotarized/READ-ME-FIRST.txt" "$STAGE/"
# Freeze the host bridge so the package does not need /usr/bin/python3 or
# Command Line Tools on the target Mac.
BRIDGE_ROOT="$TEMP_ROOT/bridge"
python3 -m PyInstaller --noconfirm --clean \
  --distpath "$BRIDGE_ROOT/dist" --workpath "$BRIDGE_ROOT/work" \
  "$SCRIPT_DIR/negativecutter-captureone.spec"
cp "$BRIDGE_ROOT/dist/negativecutter-captureone" "$STAGE/bin/negativecutter-captureone"
"$REPOSITORY_ROOT/scripts/build_review_helper.sh" "$STAGE/bin/NegativeCutterReview"
cp "$SCRIPT_DIR/negativecutter_captureone/"*.py "$STAGE/negativecutter_captureone/"
cp "$SCRIPT_DIR/scripts/"*.applescript "$STAGE/scripts/"
/usr/bin/ditto "$ENGINE_SOURCE" "$STAGE/engine"
chmod 755 "$STAGE/install.sh" "$STAGE/bin/negativecutter-captureone" "$STAGE/engine/NegativeCutter"

"$REPOSITORY_ROOT/scripts/verify_macos_artifact.sh" \
  --root "$STAGE/engine" --arch "$TARGET_ARCH" \
  --min-macos "$MIN_MACOS_VERSION" --allow-adhoc
/usr/bin/codesign --verify --deep --strict "$STAGE/engine/NegativeCutter"
codesign_details="$(/usr/bin/codesign -dvvv "$STAGE/engine/NegativeCutter" 2>&1)"
grep -q '^Signature=adhoc$' <<<"$codesign_details" || {
  echo "ERROR: developer preview must be explicitly ad-hoc signed" >&2
  exit 1
}

"$STAGE/engine/NegativeCutter" --self-test >/dev/null
"$STAGE/bin/negativecutter-captureone" self-test >/dev/null
/usr/bin/osacompile -o "$TEMP_ROOT/NegativeCutter - 检测与批量处理.scpt" \
  "$STAGE/scripts/NegativeCutter - 检测与批量处理.applescript"
/usr/bin/osacompile -o "$TEMP_ROOT/worker.scpt" "$STAGE/scripts/worker.applescript"
/usr/bin/osacompile -o "$TEMP_ROOT/NegativeCutter - 框位拖拽微调.scpt" \
  "$STAGE/scripts/NegativeCutter - 框位拖拽微调.applescript"
"$STAGE/bin/NegativeCutterReview" --self-test >/dev/null

smoke_bridge() {
  local root="$1" image="$2" width="$3" height="$4" frames="$5" format="$6" output
  output="$("$root/bin/negativecutter-captureone" detect \
    --image "$image" --c1-width "$width" --c1-height "$height" \
    --frames "$frames" --format "$format" --protocol json)"
  /usr/bin/python3 - "$output" "$frames" <<'PY'
import json, sys
payload = json.loads(sys.argv[1])
expected = int(sys.argv[2])
if payload.get("ok") is not True or len(payload.get("frames", [])) != expected:
    raise SystemExit("ERROR: packaged Capture One bridge smoke failed")
PY
}

smoke_all() {
  local root="$1"
  smoke_bridge "$root" "$FIXTURE_135" 4764 42888 6 35mm
  smoke_bridge "$root" "$FIXTURE_EXIF5" 16886 5208 4 645
  smoke_bridge "$root" "$FIXTURE_EXIF7" 16746 5301 4 645
}
smoke_all "$STAGE"

/usr/bin/python3 - "$STAGE" <<'PY'
import hashlib, sys
from pathlib import Path
root = Path(sys.argv[1])
entries = []
for path in sorted(root.rglob("*")):
    if path.is_file() and path.name != "RELEASE-MANIFEST.sha256":
        rel = path.relative_to(root).as_posix()
        entries.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {rel}\n")
(root / "RELEASE-MANIFEST.sha256").write_text("".join(entries), encoding="utf-8")
PY

mkdir -p "$(dirname "$OUTPUT_ZIP")"
rm -f -- "$OUTPUT_ZIP"
mkdir -p "$ARCHIVE_ROOT"
/usr/bin/ditto "$STAGE" "$ARCHIVE_ROOT/NegativeCutter-CaptureOne"
(cd "$ARCHIVE_ROOT" && COPYFILE_DISABLE=1 /usr/bin/zip -y -q -r "$OUTPUT_ZIP" NegativeCutter-CaptureOne -x "*.DS_Store" "*/._*" "._*" "__MACOSX/*")
mkdir -p "$EXTRACTED"
/usr/bin/ditto -x -k "$OUTPUT_ZIP" "$EXTRACTED"

/usr/bin/python3 - "$EXTRACTED/NegativeCutter-CaptureOne" <<'PY'
import hashlib, re, sys
from pathlib import Path
root = Path(sys.argv[1])
manifest = root / "RELEASE-MANIFEST.sha256"
seen = set()
for line in manifest.read_text(encoding="utf-8").splitlines():
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if not match:
        raise SystemExit("ERROR: malformed release manifest")
    digest, rel = match.groups()
    if ".." in Path(rel).parts or rel in seen:
        raise SystemExit("ERROR: unsafe release manifest path")
    seen.add(rel)
    path = root / rel
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit("ERROR: release manifest mismatch: " + rel)
actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name != manifest.name}
if actual != seen:
    raise SystemExit("ERROR: release manifest inventory mismatch")
for forbidden in ("marketing", ".claude", "tests", "task_plan.md", "findings.md", "progress.md", "AGENTS.md"):
    if any(forbidden in Path(rel).parts for rel in actual):
        raise SystemExit("ERROR: forbidden release component: " + forbidden)
PY

/usr/bin/codesign --verify --deep --strict "$EXTRACTED/NegativeCutter-CaptureOne/engine/NegativeCutter"
"$EXTRACTED/NegativeCutter-CaptureOne/engine/NegativeCutter" --self-test >/dev/null
"$EXTRACTED/NegativeCutter-CaptureOne/bin/negativecutter-captureone" self-test >/dev/null
smoke_all "$EXTRACTED/NegativeCutter-CaptureOne"

BUILD_COMPLETE=1
echo "Built developer preview: $OUTPUT_ZIP"
echo "SHA-256: $(shasum -a 256 "$OUTPUT_ZIP" | awk '{print $1}')"
echo "BLOCKED FOR PUBLIC DISTRIBUTION: Developer ID signature and notarization are not present."
