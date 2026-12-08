#!/usr/bin/env python3
"""Batch polaroid crop + dust + tilted-stripe repair.

Pipeline per scan:
  1. v2.5.0 engine: ``--format instax`` finds card and photo quads.
  2. ``filmcrop.export.crop_and_save`` writes card/photo crops (production
     exporter used by the standalone APP).
  3. v2.5.0 engine: ``--dust-remove --stripes --sensitivity N`` repairs dust
     spots and vertical scanner stripes.
  4. ``negativecutter_core.tilted_stripes`` repairs tilted/coloured banding
     that the fixed-column stripe pass cannot see.
  5. Final JPEG q95 with the source ICC profile.

Each source is committed to ``manifest.json`` as soon as it finishes, so an
interrupted run can be resumed with the same command.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT / "APP"), str(ROOT / "src")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from PIL import Image

from filmcrop.export import crop_and_save
from negativecutter_core import dust, tilted_stripes

Image.MAX_IMAGE_PIXELS = None

MODES = {"photo": "仅照片", "card": "整张卡片"}
EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def _run_json(command, timeout):
    result = subprocess.run(command, capture_output=True, text=True,
                            timeout=timeout)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(f"engine produced no JSON: {result.stderr[-400:]}")
    return json.loads(lines[-1]), result


def _detect(engine: Path, source: Path, timeout: int):
    return _run_json(
        [str(engine), str(source), "--frames", "0", "--format", "instax",
         "--original", str(source)],
        timeout,
    )


def _dust(engine: Path, crop: Path, output: Path, sensitivity: int,
          timeout: int):
    return _run_json(
        [str(engine), "--dust-remove", "--input", str(crop),
         "--output", str(output), "--stripes",
         "--sensitivity", str(sensitivity)],
        timeout,
    )


def _process_source(source: Path, args, out_root: Path, stage_root: Path,
                    engine: Path, icc, manifest: dict) -> dict:
    started = time.time()
    record = {
        "file": source.name,
        "bytes": source.stat().st_size,
        "sha256": _sha256(source),
        "status": "running",
        "modes": {mode: [] for mode in args.modes},
        "errors": [],
    }
    with Image.open(source) as image:
        record["size"] = list(image.size)
        record["mode"] = image.mode

    detection_path = out_root / "detection" / (source.stem + ".json")
    detection_path.parent.mkdir(parents=True, exist_ok=True)
    if detection_path.exists() and not args.force:
        detection = json.loads(detection_path.read_text())
    else:
        detection, _ = _detect(engine, source, args.detect_timeout)
        _write_json(detection_path, detection)
    if not detection.get("frames") and args.allow_review:
        from negativecutter_core.detector import analyze_image
        from negativecutter_core.formats import format_aspect_ratio
        review = analyze_image(
            str(source), expected_frames=0,
            aspect_ratio=format_aspect_ratio("instax"),
            include_review_frames=True, film_format="instax")
        if review.get("frames"):
            detection = review
            _write_json(detection_path, detection)
    record["cards"] = int(detection.get("frameCount") or len(detection.get("frames") or []))
    record["detectionSeconds"] = detection.get("debug", {}).get("elapsedSeconds")
    if not detection.get("frames") or (
            detection.get("error") and not args.allow_review):
        record["status"] = "failed"
        record["errors"].append(
            detection.get("error") or "no frames detected")
        return record

    frames = detection["frames"]
    stage = stage_root / _safe_name(source.stem)
    if stage.exists():
        shutil.rmtree(stage)

    for mode in args.modes:
        crop_dir = stage / mode / "crop"
        dust_dir = stage / mode / "dust"
        crop_dir.mkdir(parents=True, exist_ok=True)
        dust_dir.mkdir(parents=True, exist_ok=True)
        try:
            crops = crop_and_save(str(source), frames, str(crop_dir),
                                  fmt="png", crop_target=mode)
        except Exception as exc:
            record["errors"].append(f"{mode}: export failed: {exc}")
            continue
        for crop_path in crops:
            crop_path = Path(crop_path)
            dusted = dust_dir / crop_path.name
            try:
                dust_report, _ = _dust(engine, crop_path, dusted,
                                       args.sensitivity, args.dust_timeout)
            except Exception as exc:
                record["errors"].append(f"{mode}/{crop_path.name}: dust: {exc}")
                continue
            if dust_report.get("ok") is not True:
                record["errors"].append(
                    f"{mode}/{crop_path.name}: dust: {dust_report.get('error')}")
                continue

            tracks = []
            hair_count = 0
            hair_pixels = 0
            try:
                array = dust.imread_any(dusted)
                tracks = tilted_stripes.detect_tilted_stripes(
                    array,
                    min_dev=args.tilted_min_dev,
                    min_span_ratio=args.tilted_min_span_ratio,
                )
                if tracks:
                    array, tilted_mask = tilted_stripes.repair_tilted_stripes(
                        array, tracks, return_mask=True)
                    dust.write_image(dusted, array)
                    tilted_pixels = int(tilted_mask.sum())
                    del tilted_mask
                else:
                    tilted_pixels = 0
                if args.hairs:
                    from negativecutter_core import hairs as hairs_mod
                    hair_result = hairs_mod.detect_hairs(array)
                    if hair_result.mask.any():
                        array = hairs_mod.repair_hairs(array, hair_result)
                        dust.write_image(dusted, array)
                        hair_count = hair_result.count
                        hair_pixels = int(hair_result.mask.sum())
                del array
            except Exception as exc:
                tilted_pixels = 0
                record["errors"].append(
                    f"{mode}/{crop_path.name}: tilted repair: {exc}")

            final = out_root / MODES[mode] / (crop_path.stem + ".jpg")
            final.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(dusted) as image:
                image = image.convert("RGB")
                kwargs = {"quality": args.quality}
                if icc:
                    kwargs["icc_profile"] = icc
                image.save(final, "JPEG", **kwargs)
                size = list(image.size)
            record["modes"][mode].append({
                "file": final.name,
                "sourceFrame": int(crop_path.stem.rsplit("_", 1)[-1]),
                "size": size,
                "bytes": final.stat().st_size,
                "sha256": _sha256(final),
                "spotCount": dust_report.get("spotCount"),
                "maskedPixels": dust_report.get("maskedPixels"),
                "stripeBands": dust_report.get("stripeBands"),
                "stripePixels": dust_report.get("stripePixels"),
                "tiltedBands": len(tracks),
                "tiltedPixels": tilted_pixels,
                "hairCount": hair_count,
                "hairPixels": hair_pixels,
            })
            crop_path.unlink(missing_ok=True)
            dusted.unlink(missing_ok=True)

    shutil.rmtree(stage, ignore_errors=True)
    record["status"] = "done" if record["modes"] else "failed"
    record["seconds"] = round(time.time() - started, 1)
    return record


def _safe_name(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch polaroid pipeline")
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--stage-dir", type=Path, default=Path("/tmp/nc_polaroid_batch"))
    parser.add_argument("--manifest", type=Path, default=None,
                        help="manifest path; shard workers use distinct files")
    parser.add_argument("--modes", default="photo,card")
    parser.add_argument("--sensitivity", type=int, default=30)
    parser.add_argument("--quality", type=int, default=95)
    parser.add_argument("--tilted-min-dev", type=float, default=4.5)
    parser.add_argument("--tilted-min-span-ratio", type=float, default=0.15)
    parser.add_argument("--detect-timeout", type=int, default=600)
    parser.add_argument("--dust-timeout", type=int, default=180)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--hairs", action="store_true",
                        help="repair soft dust hairs after tilted stripes")
    parser.add_argument("--allow-review", action="store_true",
                        help="fall back to core review frames when instax detection is low-confidence")
    args = parser.parse_args()
    args.modes = [m.strip() for m in args.modes.split(",") if m.strip() in MODES]

    if not args.engine.exists():
        raise SystemExit(f"engine not found: {args.engine}")
    sources = sorted(
        p for p in args.input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in EXTENSIONS
    )
    if args.limit:
        sources = sources[:args.limit]
    out_root = args.output_dir
    out_root.mkdir(parents=True, exist_ok=True)
    for mode in args.modes:
        (out_root / MODES[mode]).mkdir(exist_ok=True)
    manifest_path = args.manifest or (out_root / "manifest.json")
    manifest = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "engine": str(args.engine), "settings": {
                    "modes": args.modes, "sensitivity": args.sensitivity,
                    "quality": args.quality,
                    "tiltedMinDev": args.tilted_min_dev,
                    "tiltedMinSpanRatio": args.tilted_min_span_ratio,
                }, "sources": []}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
    done = {s["file"]: s for s in manifest["sources"]}
    args.stage_dir.mkdir(parents=True, exist_ok=True)

    start = time.time()
    for index, source in enumerate(sources, start=1):
        previous = done.get(source.name)
        if previous and previous.get("status") == "done" and not args.force:
            print(f"[{index}/{len(sources)}] skip {source.name}", flush=True)
            continue
        with Image.open(source) as image:
            icc = image.info.get("icc_profile")
        try:
            record = _process_source(source, args, out_root, args.stage_dir,
                                     args.engine, icc, manifest)
        except Exception as exc:
            record = {"file": source.name, "status": "failed",
                      "errors": [str(exc)], "modes": {}}
        manifest["sources"] = [s for s in manifest["sources"]
                               if s["file"] != source.name]
        manifest["sources"].append(record)
        manifest["sources"].sort(key=lambda s: s["file"])
        _write_json(manifest_path, manifest)
        outputs = sum(len(v) for v in record.get("modes", {}).values())
        spots = sum(o.get("spotCount", 0) for v in record.get("modes", {}).values()
                    for o in v)
        lines = sum(o.get("tiltedBands", 0) for v in record.get("modes", {}).values()
                    for o in v)
        print(f"[{index}/{len(sources)}] {source.name} status={record['status']} "
              f"cards={record.get('cards', 0)} outputs={outputs} "
              f"spots={spots} tilted={lines} "
              f"time={record.get('seconds', 0)}s", flush=True)

    elapsed = round(time.time() - start, 1)
    total_outputs = sum(len(v) for s in manifest["sources"]
                        for v in s.get("modes", {}).values())
    failed = [s["file"] for s in manifest["sources"]
              if s.get("status") != "done"]
    manifest["summary"] = {
        "sources": len(sources),
        "outputs": total_outputs,
        "failed": failed,
        "elapsedSeconds": elapsed,
    }
    _write_json(manifest_path, manifest)
    print(json.dumps(manifest["summary"], ensure_ascii=False), flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
