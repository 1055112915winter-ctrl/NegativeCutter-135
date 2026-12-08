#!/usr/bin/env python3
"""Batch polaroid crop + dust + tilted-stripe repair.

Pipeline per scan:
  1. v2.5.0 engine: ``--format instax`` finds card and photo quads.
  2. ``filmcrop.export.crop_and_save`` writes card/photo crops (production
     exporter used by the standalone APP).
  3. v2.5.0 engine: ``--dust-remove --stripes --sensitivity N`` repairs dust
     spots and vertical scanner stripes.
  4. ``negativecutter_core.tilted_stripes`` repairs tilted/coloured banding
     that the fixed-column stripe pass cannot see. With ``--lama-lines`` the
     detected line pixels are instead filled by LaMa inpainting, which keeps
     patterned content intact (needs ``simple-lama-inpainting`` + torch).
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
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT / "APP"), str(ROOT / "src")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import cv2
import numpy as np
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
          timeout: int, protect_ring_std: float,
          dark_threshold_scale: float):
    return _run_json(
        [str(engine), "--dust-remove", "--input", str(crop),
         "--output", str(output), "--stripes",
         "--sensitivity", str(sensitivity),
         "--protect-ring-std", str(protect_ring_std),
         "--dark-threshold-scale", str(dark_threshold_scale)],
        timeout,
    )


def _process_source(source: Path, args, out_root: Path, stage_root: Path,
                    engine: Path, icc, manifest: dict, lama=None) -> dict:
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
                dust_report, _ = _dust(
                    engine, crop_path, dusted, args.sensitivity,
                    args.dust_timeout, args.protect_ring_std,
                    args.dark_threshold_scale)
            except Exception as exc:
                record["errors"].append(f"{mode}/{crop_path.name}: dust: {exc}")
                continue
            if dust_report.get("ok") is not True:
                record["errors"].append(
                    f"{mode}/{crop_path.name}: dust: {dust_report.get('error')}")
                continue

            tracks = []
            lama_chunks = 0
            tilted_pixels = 0
            classical_tracks = 0
            extra_spots = 0
            hair_count = 0
            hair_pixels = 0
            try:
                array = dust.imread_any(dusted)
                extra = 0
                for _ in range(max(0, args.dust_passes - 1)):
                    again = dust.detect_spots(
                        array, sensitivity=args.sensitivity,
                        protect_ring_std=args.protect_ring_std,
                        dark_threshold_scale=args.dark_threshold_scale)
                    if not again.spots:
                        break
                    dust.repair_image(array, again.mask)
                    extra += len(again.spots)
                extra_spots = extra
                if extra:
                    dust.write_image(dusted, array)
                tracks = tilted_stripes.detect_tilted_stripes(
                    array,
                    min_dev=args.tilted_min_dev,
                    min_span_ratio=args.tilted_min_span_ratio,
                    min_strength=args.tilted_min_strength,
                )
                flat_tracks, busy_tracks = _split_tracks(
                    array, tracks, args.lama_flat_range)
                if flat_tracks:
                    for track in flat_tracks:
                        array, tmask = tilted_stripes.repair_tilted_stripes(
                            array, [track],
                            band_halfwidth=max(5, int(track.width) // 2 + 5),
                            return_mask=True)
                        tilted_pixels += int(tmask.sum())
                        del tmask
                    classical_tracks += len(flat_tracks)
                if busy_tracks:
                    if (lama is not None and lama.get("mode") == "component"
                            and array.dtype == np.uint8):
                        from negativecutter_core import lama_component

                        array, stats = lama_component.repair_lines(
                            array, busy_tracks, chunk=args.lama_chunk)
                        lama_chunks += stats["lamaChunks"]
                        tilted_pixels += stats["maskedPixels"]
                    elif lama is not None and array.dtype == np.uint8:
                        line_mask = _tilted_line_mask(array, busy_tracks)
                        chunks, busy_pixels = _lama_repair_mask(
                            array, line_mask, lama, chunk=args.lama_chunk)
                        lama_chunks += chunks
                        tilted_pixels += busy_pixels
                        del line_mask
                    else:
                        array, tmask = tilted_stripes.repair_tilted_stripes(
                            array, busy_tracks, return_mask=True)
                        tilted_pixels += int(tmask.sum())
                        del tmask
                if tracks or extra:
                    dust.write_image(dusted, array)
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
                "classicalTracks": classical_tracks,
                "lamaChunks": lama_chunks,
                "extraSpots": extra_spots,
                "hairCount": hair_count,
                "hairPixels": hair_pixels,
            })
            crop_path.unlink(missing_ok=True)
            dusted.unlink(missing_ok=True)

    shutil.rmtree(stage, ignore_errors=True)
    record["status"] = "done" if record["modes"] else "failed"
    record["seconds"] = round(time.time() - started, 1)
    return record


_LINE_CHANNELS = {"green": (1, (0, 2)), "red": (2, (0, 1)),
                  "blue": (0, (1, 2))}


def _tilted_line_mask(array, tracks):
    """Mask only pixels that actually carry the detected line's colour.

    Each row is judged against its own local chroma baseline, so the mask
    follows the line where it drifts and stays empty where it fades.  This
    keeps the LaMa footprint minimal instead of masking a fixed corridor.
    """
    bgr8, _ = dust.to_bgr8(array)
    height, width = bgr8.shape[:2]
    mask = np.zeros((height, width), np.uint8)
    for track in tracks:
        channel, others = _LINE_CHANNELS.get(track.channel, (1, (0, 2)))
        half = max(2, int(track.width) // 2)
        for y in range(max(0, int(track.y0)), min(height, int(track.y1))):
            xc = int(round(track.slope * y + track.intercept))
            pad = half + 12
            x0, x1 = max(0, xc - pad), min(width, xc + pad + 1)
            if x1 - x0 < 12:
                continue
            excess = (
                bgr8[y, x0:x1, channel].astype(np.float32)
                - 0.5 * (bgr8[y, x0:x1, others[0]].astype(np.float32)
                         + bgr8[y, x0:x1, others[1]].astype(np.float32)))
            baseline = np.linspace(float(np.median(excess[:3])),
                                   float(np.median(excess[-3:])), x1 - x0)
            residual = excess - baseline
            xs = np.arange(x0, x1)
            core = np.abs(xs - xc) <= half + 2
            sign = 1.0 if float(np.median(residual[core])) >= 0 else -1.0
            hit = np.flatnonzero((residual * sign > 2.0)
                                 & (np.abs(xs - xc) <= half + 8))
            if hit.size:
                mask[y, x0 + int(hit[0]):x0 + int(hit[-1]) + 1] = 255
    if mask.any():
        mask = cv2.dilate(mask, np.ones((3, 5), np.uint8))
    return mask


def _lama_repair_mask(array, mask, lama, chunk=1024):
    """Inpaint the line mask in row chunks; returns (chunks, pixels).

    Patches are filled by ``scripts/lama_line_helper.py`` in a separate
    interpreter, so the batch itself does not need torch.
    """
    height, width = mask.shape
    rows = np.flatnonzero(mask.any(axis=1))
    if rows.size == 0:
        return 0, 0
    pad, side = 96, 160
    workdir = Path(tempfile.mkdtemp(prefix="nc_lama_"))
    tasks, plans = [], []
    try:
        for index, cs in enumerate(
                range(int(rows[0]), int(rows[-1]) + 1, chunk)):
            ce = min(int(rows[-1]) + 1, cs + chunk)
            block = mask[cs:ce]
            if not block.any():
                continue
            cols = np.flatnonzero(block.any(axis=0))
            px0 = max(0, int(cols[0]) - side)
            px1 = min(width, int(cols[-1]) + 1 + side)
            py0, py1 = max(0, cs - pad), min(height, ce + pad)
            patch_path = workdir / f"patch_{index}.png"
            mask_path = workdir / f"mask_{index}.png"
            out_path = workdir / f"out_{index}.png"
            cv2.imwrite(str(patch_path), array[py0:py1, px0:px1])
            cv2.imwrite(str(mask_path), mask[py0:py1, px0:px1])
            tasks.append({"patch": str(patch_path), "mask": str(mask_path),
                          "out": str(out_path)})
            plans.append((py0, py1, px0, px1, out_path))
        if not tasks:
            return 0, 0
        task_path = workdir / "tasks.json"
        task_path.write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
        result = subprocess.run(
            [lama["python"], lama["helper"], str(task_path)],
            capture_output=True, text=True, timeout=lama["timeout"])
        if result.returncode != 0:
            raise RuntimeError(f"LaMa helper failed: {result.stderr[-400:]}")
        for py0, py1, px0, px1, out_path in plans:
            filled = cv2.imread(str(out_path), cv2.IMREAD_COLOR)
            if filled is None or filled.shape[:2] != (py1 - py0, px1 - px0):
                raise RuntimeError(f"bad LaMa output: {out_path}")
            filled = filled.astype(array.dtype)
            local = mask[py0:py1, px0:px1]
            target = array[py0:py1, px0:px1]
            band = local.astype(bool)
            target[band] = filled[band]
            ring = cv2.dilate(local, np.ones((5, 5), np.uint8)).astype(bool) & ~band
            if ring.any():
                blended = (target[ring].astype(np.uint32)
                           + filled[ring].astype(np.uint32)) // 2
                target[ring] = blended.astype(array.dtype)
        return len(plans), int(np.count_nonzero(mask))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _split_tracks(array, tracks, flat_range):
    """Split tracks into flat backgrounds (classical) and busy (LaMa)."""
    if not tracks:
        return [], []
    bgr8, _ = dust.to_bgr8(array)
    gray = cv2.cvtColor(bgr8, cv2.COLOR_BGR2GRAY)
    window = np.ones((65, 65), np.uint8)
    spread = cv2.dilate(gray, window) - cv2.erode(gray, window)
    flat, busy = [], []
    for track in tracks:
        y0, y1 = max(0, int(track.y0)), min(gray.shape[0], int(track.y1))
        vals = []
        for y in range(y0, y1, 32):
            x = int(round(track.slope * y + track.intercept))
            a, b = max(0, x - 30), min(gray.shape[1], x + 31)
            if b > a:
                vals.append(float(spread[y, a:b].mean()))
        level = float(np.median(vals)) if vals else 0.0
        (flat if level < flat_range else busy).append(track)
    return flat, busy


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
    parser.add_argument("--tilted-min-strength", type=float, default=7.5)
    parser.add_argument("--detect-timeout", type=int, default=600)
    parser.add_argument("--dust-timeout", type=int, default=180)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--hairs", action="store_true",
                        help="repair soft dust hairs after tilted stripes")
    parser.add_argument("--lama-lines", action="store_true",
                        help="fill tilted line pixels with LaMa inpainting")
    parser.add_argument("--lama-python", default="python3",
                        help="interpreter with torch + simple-lama-inpainting")
    parser.add_argument("--lama-chunk", type=int, default=1024,
                        help="row chunk for LaMa line repair")
    parser.add_argument("--lama-flat-range", type=float, default=22.0,
                        help="tracks with a smaller 65px local range use classical fill")
    parser.add_argument("--dust-passes", type=int, default=1,
                        help="spot detection passes over the crop")
    parser.add_argument("--protect-ring-std", type=float, default=6.0,
                        help="texture protection threshold (8-bit std)")
    parser.add_argument("--dark-threshold-scale", type=float, default=0.45,
                        help="threshold scale for dark flat areas")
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
                    "tiltedMinStrength": args.tilted_min_strength,
                    "lamaLines": args.lama_lines,
                    "lamaPython": args.lama_python,
                    "lamaChunk": args.lama_chunk,
                    "lamaFlatRange": args.lama_flat_range,
                    "dustPasses": args.dust_passes,
                    "protectRingStd": args.protect_ring_std,
                    "darkThresholdScale": args.dark_threshold_scale,
                }, "sources": []}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
    done = {s["file"]: s for s in manifest["sources"]}
    args.stage_dir.mkdir(parents=True, exist_ok=True)

    lama = None
    if args.lama_lines:
        from negativecutter_core import lama_component

        if lama_component.is_installed():
            lama = {"mode": "component"}
        else:
            lama = {
                "mode": "dev",
                "python": args.lama_python,
                "helper": str(ROOT / "scripts" / "lama_line_helper.py"),
                "timeout": 1800,
            }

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
                                     args.engine, icc, manifest, lama=lama)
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
