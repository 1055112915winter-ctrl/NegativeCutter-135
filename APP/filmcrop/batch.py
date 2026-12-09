"""Headless batch crop + dust pipeline for the standalone app.

Processes a folder of scans with the same production steps as the polaroid
batch tool: detect frames, crop to a temporary PNG, repair stripes, dust
spots (two passes in strong mode), hairs and tilted lines, then write the
final JPEG/TIFF with the source ICC profile.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from filmcrop.detector import analyze_image
from filmcrop.export import crop_and_save
from negativecutter_core import dust, hairs, lama_component, tilted_stripes
from negativecutter_core.formats import format_aspect_ratio

Image.MAX_IMAGE_PIXELS = None

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}

FORMAT_LABELS = {
    None: "自动判断",
    "35mm": "135 (35mm)",
    "645": "120 6×4.5",
    "6x6": "120 6×6",
    "6x7": "120 6×7",
    "6x8": "120 6×8",
    "6x9": "120 6×9",
    "instax": "Instax / 拍立得",
}


@dataclass
class BatchOptions:
    input_dir: Path | None
    output_dir: Path
    sources: list[Path] = field(default_factory=list)
    film_format: str | None = "instax"
    crop_target: str = "card"
    dust: bool = True
    strong: bool = True
    hairs: bool = True
    lines: bool = True
    fmt: str = "jpg"
    quality: int = 95


@dataclass
class BatchSummary:
    sources: int = 0
    outputs: int = 0
    failed: list[str] = field(default_factory=list)
    elapsed: float = 0.0


def _sensitivity(strong: bool) -> int:
    return 30


def _spot_options(strong: bool):
    if strong:
        return {"protect_ring_std": 10.0, "dark_threshold_scale": 0.30}
    return {}


def process_source(source: Path, options: BatchOptions, icc,
                   on_progress=None, is_cancelled=None) -> dict:
    """Crop and repair one scan; returns its manifest record."""
    record = {"file": source.name, "outputs": [], "errors": []}
    if is_cancelled is not None and is_cancelled():
        return record

    result = analyze_image(
        str(source),
        expected_frames=0,
        include_review_frames=True,
        aspect_ratio=format_aspect_ratio(options.film_format),
        film_format=options.film_format,
    )
    frames = result.get("frames") or []
    if not frames:
        record["errors"].append(result.get("error") or "未检测到可用帧")
        return record

    stage = Path(tempfile.mkdtemp(prefix="nc_app_batch_"))
    try:
        crops = crop_and_save(
            str(source), frames, str(stage), fmt="png",
            crop_target=options.crop_target,
        )
        total = max(1, len(crops))
        for index, crop in enumerate(crops, start=1):
            if is_cancelled is not None and is_cancelled():
                break
            crop_path = Path(crop)
            try:
                array = dust.imread_any(crop_path)
                _repair(array, options, is_cancelled)
                out_path = options.output_dir / (crop_path.stem + "." + options.fmt)
                _save(array, out_path, options, icc)
                record["outputs"].append(out_path.name)
            except Exception as exc:  # one bad card must not stop the batch
                record["errors"].append(f"{crop_path.name}: {exc}")
            if on_progress is not None:
                on_progress(index / total, crop_path.stem)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return record


def _repair(array, options: BatchOptions, is_cancelled) -> None:
    from negativecutter_core import dust as dust_mod

    sensitivity = _sensitivity(options.strong)
    if options.dust:
        stripes = dust_mod.detect_stripes(array, sensitivity=sensitivity)
        if stripes.bands:
            dust_mod.repair_stripes(array, stripes.mask)
        passes = 2 if options.strong else 1
        spot_opts = _spot_options(options.strong)
        for _ in range(passes):
            spots = dust_mod.detect_spots(
                array, sensitivity=sensitivity,
                is_cancelled=is_cancelled, **spot_opts)
            if not spots.spots:
                break
            dust_mod.repair_image(array, spots.mask, is_cancelled=is_cancelled)
    if options.hairs:
        hair_result = hairs.detect_hairs(array, sensitivity=sensitivity)
        if hair_result.mask.any():
            hairs.repair_hairs(array, hair_result, is_cancelled=is_cancelled)
    if options.lines:
        tracks = tilted_stripes.detect_tilted_stripes(
            array, min_dev=4.5, min_span_ratio=0.15)
        if tracks:
            if lama_component.is_installed():
                lama_component.repair_lines(
                    array, tracks, timeout=1800)
            else:
                tilted_stripes.repair_tilted_stripes(array, tracks)


def _save(array, out_path: Path, options: BatchOptions, icc) -> None:
    if array.dtype != np.uint8:
        array = (array >> 8).astype(np.uint8) if array.dtype == np.uint16 \
            else np.clip(array, 0, 255).astype(np.uint8)
    if options.fmt.lower() in ("jpg", "jpeg"):
        rgb = np.ascontiguousarray(array[:, :, ::-1]) \
            if array.ndim == 3 else array
        image = Image.fromarray(rgb)
        kwargs = {"quality": max(1, min(100, int(options.quality)))}
        if icc:
            kwargs["icc_profile"] = icc
        image.save(out_path, "JPEG", **kwargs)
    else:
        rgb = np.ascontiguousarray(array[:, :, ::-1]) \
            if array.ndim == 3 else array
        image = Image.fromarray(rgb)
        kwargs = {"compression": "tiff_lzw"}
        if icc:
            kwargs["icc_profile"] = icc
        image.save(out_path, "TIFF", **kwargs)


def _source_icc(source: Path):
    try:
        with Image.open(source) as image:
            return image.info.get("icc_profile")
    except Exception:
        return None


def run_batch(options: BatchOptions, on_progress=None, on_file=None,
              is_cancelled=None) -> BatchSummary:
    """Process every supported scan in ``options.input_dir``."""
    started = time.time()
    options.output_dir.mkdir(parents=True, exist_ok=True)
    if options.sources:
        sources = [Path(path) for path in options.sources
                   if Path(path).is_file()
                   and Path(path).suffix.lower() in SUPPORTED_EXTENSIONS]
    else:
        candidates = options.input_dir.iterdir() if options.input_dir else []
        sources = sorted(
            path for path in candidates
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
        )
    summary = BatchSummary(sources=len(sources))
    manifest = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "settings": {
                    "selectedFiles": len(options.sources),
                    "filmFormat": options.film_format,
                    "cropTarget": options.crop_target,
                    "dust": options.dust,
                    "strong": options.strong,
                    "hairs": options.hairs,
                    "lines": options.lines,
                    "format": options.fmt,
                    "quality": options.quality,
                },
                "sources": []}
    for index, source in enumerate(sources, start=1):
        if is_cancelled is not None and is_cancelled():
            break
        if on_progress is not None:
            on_progress((index - 1) / max(1, len(sources)),
                        f"正在处理 {source.name}")
        record = process_source(
            source, options, _source_icc(source),
            on_progress=(lambda fraction, name, i=index:
                         on_progress((i - 1 + fraction) / max(1, len(sources)),
                                     name) if on_progress else None),
            is_cancelled=is_cancelled,
        )
        manifest["sources"].append(record)
        summary.outputs += len(record["outputs"])
        if record["errors"]:
            summary.failed.append(source.name)
        if on_file is not None:
            on_file(record)
    manifest["summary"] = {
        "sources": summary.sources,
        "outputs": summary.outputs,
        "failed": summary.failed,
    }
    (options.output_dir / "batch_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    summary.elapsed = round(time.time() - started, 1)
    return summary
