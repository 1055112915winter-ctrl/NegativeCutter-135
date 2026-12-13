#!/bin/sh
# Source after setting ROOT to the repository root. Never install implicitly.
if [ -n "${NEGATIVECUTTER_PYTHON:-}" ]; then
  DEV_PYTHON="$NEGATIVECUTTER_PYTHON"
elif [ -x "$ROOT/.venv/bin/python3" ]; then
  DEV_PYTHON="$ROOT/.venv/bin/python3"
elif [ -x "$ROOT/.venv-build312/bin/python3" ]; then
  DEV_PYTHON="$ROOT/.venv-build312/bin/python3"
else
  DEV_PYTHON=$(command -v python3)
fi
"$DEV_PYTHON" "$ROOT/scripts/check_dev_environment.py" || exit 1
# Existing build/test subprocesses invoke python3; give them this environment.
PATH="$(dirname "$DEV_PYTHON"):$PATH"
export PATH
export PYTHONDONTWRITEBYTECODE=1
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"
