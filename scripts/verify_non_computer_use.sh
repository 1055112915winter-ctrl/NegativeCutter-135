#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
. "$ROOT/scripts/dev_env.sh"
CACHE_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/filmcrop-verify.XXXXXX")
trap 'rm -rf "$CACHE_ROOT"' EXIT INT TERM

usage() {
  cat <<'EOF'
Usage: scripts/verify_non_computer_use.sh [quick|fixtures|all]

  quick     deterministic Python/Lua tests, syntax, compile, and diff checks
  fixtures  real 135/DNG/120 fixtures, including 120 pixel truth bands
  all       run quick and fixtures (default)
EOF
}

run_quick() {
  echo "==> deterministic tests"
  PYTHONDONTWRITEBYTECODE=1 "$ROOT/scripts/run_unit_tests.sh"

  echo "==> shell syntax"
  bash -n \
    "$ROOT/scripts/run_unit_tests.sh" \
    "$ROOT/scripts/run_fixture_tests.sh" \
    "$ROOT/scripts/verify_non_computer_use.sh" \
    "$ROOT/APP/scripts/build_app.sh" \
    "$ROOT/APP/scripts/package_app.sh" \
    "$ROOT/APP/scripts/sign_app.sh" \
    "$ROOT/NegativeCutter-135.lrplugin/build.sh" \
    "$ROOT/NegativeCutter-135.lrplugin/install.sh"
  bash -n "$ROOT/NegativeCutter-CaptureOne/run_tests.sh" \
    "$ROOT/NegativeCutter-CaptureOne/install.sh" \
    "$ROOT/NegativeCutter-CaptureOne/build_developer_preview.sh" \
    "$ROOT/scripts/dev_env.sh"

  echo "==> Python compile"
  PYTHONPYCACHEPREFIX="$CACHE_ROOT/pycache" python3 -m compileall -q \
    "$ROOT/src" \
    "$ROOT/APP/filmcrop" \
    "$ROOT/NegativeCutter-135.lrplugin/filmcrop"
  PYTHONPYCACHEPREFIX="$CACHE_ROOT/pycache" python3 -m compileall -q \
    "$ROOT/NegativeCutter-CaptureOne/negativecutter_captureone"

  echo "==> diff check"
  git -C "$ROOT" diff --check
}

run_fixtures() {
  echo "==> real fixture tests"
  PYTHONDONTWRITEBYTECODE=1 "$ROOT/scripts/run_fixture_tests.sh"
}

mode=${1:-all}
case "$mode" in
  quick)
    run_quick
    ;;
  fixtures)
    run_fixtures
    ;;
  all)
    run_quick
    run_fixtures
    ;;
  -h|--help)
    usage
    ;;
  *)
    echo "ERROR: unknown mode: $mode" >&2
    usage >&2
    exit 2
    ;;
esac
