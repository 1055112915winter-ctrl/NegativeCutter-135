#!/bin/bash
# Build the optional LaMa component (helper binary + big-lama.pt + manifest).
# Run with an interpreter that has torch + simple-lama-inpainting.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
BUILD="${BUILD_DIR:-/tmp/nc_lama_component}"
OUT="$ROOT/release/lama-component"
MODEL="${LAMA_MODEL:-$HOME/.cache/torch/hub/checkpoints/big-lama.pt}"

if ! "$PY" -c "import torch, simple_lama_inpainting" >/dev/null 2>&1; then
    echo "error: $PY needs torch + simple-lama-inpainting" >&2
    exit 1
fi
if [ ! -f "$MODEL" ]; then
    echo "error: model not found: $MODEL" >&2
    exit 1
fi
if ! "$PY" -m PyInstaller --version >/dev/null 2>&1; then
    "$PY" -m pip install --user --quiet pyinstaller
fi

rm -rf "$BUILD"
mkdir -p "$BUILD" "$OUT"
"$PY" -m PyInstaller \
    --noconfirm --clean --onedir --name lama_helper \
    --distpath "$BUILD/dist" --workpath "$BUILD/work" \
    --specpath "$BUILD" \
    --collect-all simple_lama_inpainting \
    "$ROOT/scripts/lama_helper_entry.py"

COMP="$BUILD/component"
mkdir -p "$COMP"
cp -R "$BUILD/dist/lama_helper/." "$COMP/"
cp "$MODEL" "$COMP/big-lama.pt"
chmod +x "$COMP/lama_helper"
if ! "$COMP/lama_helper" --self-test; then
    echo "error: bundled helper failed its self-test" >&2
    exit 1
fi

"$PY" - "$COMP" <<'PY'
import datetime, hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
payload = {
    "componentVersion": 1,
    "builtAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "arch": "arm64",
    "sha256": {
        "lama_helper": sha(root / "lama_helper"),
        "big-lama.pt": sha(root / "big-lama.pt"),
    },
}
(root / "manifest.json").write_text(
    json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload["sha256"], indent=2))
PY

ZIP="$OUT/NegativeCutter-LaMa-v1-macos-arm64.zip"
rm -f "$ZIP"
(cd "$COMP" && zip -qry "$ZIP" .)
shasum -a 256 "$ZIP" > "$ZIP.sha256"
echo "built: $ZIP"
du -sh "$ZIP"
