#!/bin/sh
set -eu

PLUGIN_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
case "${1:-all}" in
  --unit|all) ;;
  *) echo "Usage: $0 [--unit]" >&2; exit 2 ;;
esac
COMPILED_SCRIPT=$(mktemp "${TMPDIR:-/tmp}/negativecutter-captureone.XXXXXX.scpt")
trap 'rm -f -- "$COMPILED_SCRIPT"' EXIT HUP INT TERM

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PLUGIN_ROOT" /usr/bin/python3 \
  -m unittest discover -s "$PLUGIN_ROOT/tests" -p 'test_*.py' -v

if [ "${1:-all}" = --unit ]; then
  echo "Capture One pure tests: PASS (host compilation not requested)"
  exit 0
fi

osacompile -o "$COMPILED_SCRIPT" \
  "$PLUGIN_ROOT/scripts/NegativeCutter - 检测与批量处理.applescript"
osacompile -o "$COMPILED_SCRIPT" "$PLUGIN_ROOT/scripts/worker.applescript"
osacompile -o "$COMPILED_SCRIPT" \
  "$PLUGIN_ROOT/scripts/NegativeCutter - 框位拖拽微调.applescript"

echo "Capture One adapter tests: PASS"
