#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/NegativeCutter-135.lrplugin/NegativeCutterReview}"
mkdir -p "$(dirname "$OUT")"
/usr/bin/swiftc -O -swift-version 5 -target arm64-apple-macosx14.0 \
  "$ROOT/scripts/macos/ReviewCrops.swift" -o "$OUT"
codesign --force -s - "$OUT"
"$OUT" --self-test
