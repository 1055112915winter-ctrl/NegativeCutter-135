#!/bin/sh
set -eu

PLUGIN_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$PLUGIN_ROOT/.." && pwd)
CAPTURE_ONE_APP="/Applications/Capture One 23.app"
if [ -n "${NEGATIVECUTTER_CAPTUREONE_ENGINE_SOURCE:-}" ]; then
  ENGINE_SOURCE="$NEGATIVECUTTER_CAPTUREONE_ENGINE_SOURCE"
elif [ -x "$PLUGIN_ROOT/engine/NegativeCutter" ]; then
  ENGINE_SOURCE="$PLUGIN_ROOT/engine"
else
  ENGINE_SOURCE="$REPOSITORY_ROOT/NegativeCutter-135.lrplugin/NegativeCutter"
fi
ENGINE_EXECUTABLE="$ENGINE_SOURCE/NegativeCutter"
TARGET_PARENT="$HOME/Library/Application Support"
TARGET_ROOT="$TARGET_PARENT/NegativeCutter Capture One"
SCRIPTS_ROOT="$HOME/Library/Scripts/Capture One Scripts"
SCRIPT_NAME="NegativeCutter - 自动检测与批量处理.scpt"
SCRIPT_TARGET="$SCRIPTS_ROOT/$SCRIPT_NAME"
REVIEW_SCRIPT_NAME="NegativeCutter - 框位拖拽微调.scpt"
REVIEW_SCRIPT_TARGET="$SCRIPTS_ROOT/$REVIEW_SCRIPT_NAME"
LEGACY_SCRIPT_TARGET="$SCRIPTS_ROOT/NegativeCutter - 检测与批量处理.scpt"
BRIDGE_SOURCE="${NEGATIVECUTTER_CAPTUREONE_BRIDGE:-$PLUGIN_ROOT/bin/negativecutter-captureone}"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
TEMP_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/negativecutter-captureone-install.XXXXXX")
STAGED_ROOT="$TEMP_ROOT/NegativeCutter Capture One"
STAGED_SCRIPT="$TEMP_ROOT/$SCRIPT_NAME"
STAGED_REVIEW_SCRIPT="$TEMP_ROOT/$REVIEW_SCRIPT_NAME"
STAGED_WORKER="$STAGED_ROOT/worker.scpt"
TARGET_BACKUP=""
SCRIPT_BACKUP=""
REVIEW_SCRIPT_BACKUP=""
LEGACY_SCRIPT_BACKUP=""
TARGET_INSTALLED=0
SCRIPT_INSTALLED=0
REVIEW_SCRIPT_INSTALLED=0
INSTALL_COMMITTED=0

cleanup() {
  exit_code=$?
  trap - EXIT HUP INT TERM
  if [ "$INSTALL_COMMITTED" -ne 1 ] && [ "$exit_code" -ne 0 ]; then
    if [ "$SCRIPT_INSTALLED" -eq 1 ] && [ -e "$SCRIPT_TARGET" ]; then
      mv "$SCRIPT_TARGET" "$SCRIPT_TARGET.failed-$TIMESTAMP"
    fi
    if [ -n "$SCRIPT_BACKUP" ] && [ -e "$SCRIPT_BACKUP" ]; then
      mv "$SCRIPT_BACKUP" "$SCRIPT_TARGET"
    fi
    if [ "$REVIEW_SCRIPT_INSTALLED" -eq 1 ] && [ -e "$REVIEW_SCRIPT_TARGET" ]; then
      mv "$REVIEW_SCRIPT_TARGET" "$REVIEW_SCRIPT_TARGET.failed-$TIMESTAMP"
    fi
    if [ -n "$REVIEW_SCRIPT_BACKUP" ] && [ -e "$REVIEW_SCRIPT_BACKUP" ]; then
      mv "$REVIEW_SCRIPT_BACKUP" "$REVIEW_SCRIPT_TARGET"
    fi
    if [ -n "$LEGACY_SCRIPT_BACKUP" ] && [ -e "$LEGACY_SCRIPT_BACKUP" ]; then
      mv "$LEGACY_SCRIPT_BACKUP" "$LEGACY_SCRIPT_TARGET"
    fi
    if [ "$TARGET_INSTALLED" -eq 1 ] && [ -e "$TARGET_ROOT" ]; then
      mv "$TARGET_ROOT" "$TARGET_ROOT.failed-$TIMESTAMP"
    fi
    if [ -n "$TARGET_BACKUP" ] && [ -e "$TARGET_BACKUP" ]; then
      mv "$TARGET_BACKUP" "$TARGET_ROOT"
    fi
    echo "Installation failed; previous adapter and menu script were restored." >&2
  fi
  if [ -n "${TEMP_ROOT:-}" ] && [ -d "$TEMP_ROOT" ]; then
    rm -rf -- "$TEMP_ROOT"
  fi
  exit "$exit_code"
}
trap cleanup EXIT
trap 'exit 130' HUP INT TERM

if [ ! -d "$CAPTURE_ONE_APP" ]; then
  echo "Capture One 23 not found at: $CAPTURE_ONE_APP" >&2
  exit 1
fi
if [ ! -x "$ENGINE_EXECUTABLE" ]; then
  echo "Built NegativeCutter engine not found at: $ENGINE_EXECUTABLE" >&2
  echo "Build/verify the shared engine before installing this adapter." >&2
  exit 1
fi
if [ ! -x "$BRIDGE_SOURCE" ]; then
  echo "Frozen Capture One bridge not found at: $BRIDGE_SOURCE" >&2
  exit 1
fi

mkdir -p "$STAGED_ROOT/bin"
cp "$BRIDGE_SOURCE" "$STAGED_ROOT/bin/negativecutter-captureone"
if [ -x "$PLUGIN_ROOT/bin/NegativeCutterReview" ]; then
  cp "$PLUGIN_ROOT/bin/NegativeCutterReview" "$STAGED_ROOT/bin/NegativeCutterReview"
elif [ -f "$REPOSITORY_ROOT/scripts/build_review_helper.sh" ]; then
  "$REPOSITORY_ROOT/scripts/build_review_helper.sh" "$STAGED_ROOT/bin/NegativeCutterReview"
fi
if [ ! -x "$STAGED_ROOT/bin/NegativeCutterReview" ]; then
  echo "Native review helper not found and could not be built." >&2
  exit 1
fi
/usr/bin/ditto "$ENGINE_SOURCE" "$STAGED_ROOT/engine"
chmod 755 "$STAGED_ROOT/bin/negativecutter-captureone" "$STAGED_ROOT/bin/NegativeCutterReview" "$STAGED_ROOT/engine/NegativeCutter"

/usr/bin/codesign --verify --deep --strict "$STAGED_ROOT/engine/NegativeCutter"
"$STAGED_ROOT/engine/NegativeCutter" --self-test >/dev/null
"$STAGED_ROOT/bin/NegativeCutterReview" --self-test >/dev/null
"$STAGED_ROOT/bin/negativecutter-captureone" self-test \
  --engine "$STAGED_ROOT/engine/NegativeCutter" >/dev/null

osacompile -o "$STAGED_SCRIPT" \
  "$PLUGIN_ROOT/scripts/NegativeCutter - 检测与批量处理.applescript"
osacompile -o "$STAGED_REVIEW_SCRIPT" \
  "$PLUGIN_ROOT/scripts/NegativeCutter - 框位拖拽微调.applescript"
osacompile -o "$STAGED_WORKER" "$PLUGIN_ROOT/scripts/worker.applescript"

mkdir -p "$TARGET_PARENT" "$SCRIPTS_ROOT"

if [ -e "$TARGET_ROOT" ]; then
  TARGET_BACKUP="$TARGET_ROOT.backup-$TIMESTAMP"
  mv "$TARGET_ROOT" "$TARGET_BACKUP"
  echo "Previous adapter preserved at: $TARGET_BACKUP"
fi
if [ -e "$SCRIPT_TARGET" ]; then
  SCRIPT_BACKUP="$TARGET_PARENT/NegativeCutter Capture One Menu Script.backup-$TIMESTAMP.scpt"
  mv "$SCRIPT_TARGET" "$SCRIPT_BACKUP"
  echo "Previous menu script preserved at: $SCRIPT_BACKUP"
fi
if [ -e "$REVIEW_SCRIPT_TARGET" ]; then
  REVIEW_SCRIPT_BACKUP="$TARGET_PARENT/NegativeCutter Capture One Review Menu Script.backup-$TIMESTAMP.scpt"
  mv "$REVIEW_SCRIPT_TARGET" "$REVIEW_SCRIPT_BACKUP"
  echo "Previous review menu script preserved at: $REVIEW_SCRIPT_BACKUP"
fi
if [ -e "$LEGACY_SCRIPT_TARGET" ]; then
  LEGACY_SCRIPT_BACKUP="$TARGET_PARENT/NegativeCutter Capture One Legacy Menu.backup-$TIMESTAMP.scpt"
  mv "$LEGACY_SCRIPT_TARGET" "$LEGACY_SCRIPT_BACKUP"
  echo "Legacy menu script preserved at: $LEGACY_SCRIPT_BACKUP"
fi

mv "$STAGED_ROOT" "$TARGET_ROOT"
TARGET_INSTALLED=1
mv "$STAGED_SCRIPT" "$SCRIPT_TARGET"
SCRIPT_INSTALLED=1
mv "$STAGED_REVIEW_SCRIPT" "$REVIEW_SCRIPT_TARGET"
REVIEW_SCRIPT_INSTALLED=1

"$TARGET_ROOT/bin/negativecutter-captureone" self-test >/dev/null
INSTALL_COMMITTED=1

echo "Installed Capture One adapter: $TARGET_ROOT"
echo "Installed menu script: $SCRIPT_TARGET"
echo "Installed review menu script: $REVIEW_SCRIPT_TARGET"
echo "In Capture One, use Scripts > Update Scripts, then run NegativeCutter - 自动检测与批量处理 or NegativeCutter - 框位拖拽微调."
