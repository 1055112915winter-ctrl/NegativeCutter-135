#!/usr/bin/env python3
"""Fill masked line patches with LaMa for process_polaroid_batch.

Run with an interpreter that has torch + simple-lama-inpainting (the system
python3 on this machine does).  Usage: ``python3 lama_line_helper.py tasks.json``
where tasks.json is ``{"tasks": [{"patch", "mask", "out"}, ...]}``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dust"))

from instant_dust_remover import lama_fill, load_lama  # noqa: E402


def main() -> int:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    model = load_lama()
    for task in payload["tasks"]:
        patch = cv2.imread(task["patch"], cv2.IMREAD_COLOR)
        mask = cv2.imread(task["mask"], cv2.IMREAD_GRAYSCALE)
        if patch is None or mask is None:
            raise SystemExit(f"missing patch/mask: {task}")
        filled = lama_fill(patch, mask, model)
        if not cv2.imwrite(task["out"], filled):
            raise SystemExit(f"cannot write {task['out']}")
    print(json.dumps({"filled": len(payload["tasks"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
