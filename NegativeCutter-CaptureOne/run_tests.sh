#!/bin/sh
set -eu

PLUGIN_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
COMPILED_SCRIPT=$(mktemp "${TMPDIR:-/tmp}/negativecutter-captureone.XXXXXX.scpt")
trap 'rm -f -- "$COMPILED_SCRIPT"' EXIT HUP INT TERM

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PLUGIN_ROOT" /usr/bin/python3 \
  -m unittest discover -s "$PLUGIN_ROOT/tests" -p 'test_*.py' -v

osacompile -o "$COMPILED_SCRIPT" \
  "$PLUGIN_ROOT/scripts/NegativeCutter - 检测与批量处理.applescript"
osacompile -o "$COMPILED_SCRIPT" "$PLUGIN_ROOT/scripts/worker.applescript"

echo "Capture One adapter tests: PASS"
