#!/usr/bin/env python3
"""Remove soft dust hairs from existing card JPEGs in place.

The hair channel is intentionally applied after the normal dust/stripe pass:
round spots and vertical stripes are already repaired, and this pass only
adds the elongated/soft marks that the spot filter's max_bbox rejects.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image

from negativecutter_core import dust, hairs

Image.MAX_IMAGE_PIXELS = None


def main() -> int:
    parser = argparse.ArgumentParser(description="Remove soft dust hairs")
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    parser.add_argument("--quality", type=int, default=95)
    parser.add_argument("--min-pixels", type=int, default=200)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    files = sorted(args.input_dir.glob("*.jpg"))
    files = [f for i, f in enumerate(files) if i % args.shards == args.shard]
    if args.limit:
        files = files[:args.limit]
    changed = skipped = 0
    for index, path in enumerate(files, start=1):
        started = time.time()
        with Image.open(path) as image:
            icc = image.info.get("icc_profile")
        array = dust.imread_any(path)
        result = hairs.detect_hairs(array)
        pixels = int(result.mask.sum())
        if pixels < args.min_pixels:
            skipped += 1
            print(json.dumps({"file": path.name, "skip": True,
                              "pixels": pixels}, ensure_ascii=False), flush=True)
            continue
        repaired = hairs.repair_hairs(array.copy(), result)
        Image.fromarray(repaired[:, :, ::-1]).save(
            path, "JPEG", quality=args.quality, icc_profile=icc)
        changed += 1
        print(json.dumps({"file": path.name, "count": result.count,
                          "pixels": pixels,
                          "seconds": round(time.time() - started, 1)},
                         ensure_ascii=False), flush=True)
    print(json.dumps({"shard": args.shard, "files": len(files),
                      "changed": changed, "skipped": skipped}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
