"""Optional LaMa line-repair component, installed on demand.

The shipped apps stay dependency-light (cv2 + numpy).  Content-crossing
scanner lines are better filled by LaMa, so that model and its torch runtime
live in a separate component bundle the user installs once.  This module
locates the component, verifies/installs its ZIP, and drives it through a
small file-based protocol (patch/mask PNGs in, filled PNG out).

Without the component, callers fall back to the classical narrow repair in
:mod:`negativecutter_core.tilted_stripes`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import cv2
import numpy as np

from . import dust, tilted_stripes

COMPONENT_VERSION = 1
HELPER_NAME = "lama_helper"
MODEL_NAME = "big-lama.pt"


def component_root() -> Path:
    override = os.environ.get("NEGATIVECUTTER_LAMA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        return base / "NegativeCutter" / "LaMaComponent"
    return (Path.home() / "Library" / "Application Support"
            / "NegativeCutter" / "LaMaComponent")


def helper_path(root: Path | None = None) -> Path:
    name = HELPER_NAME + (".exe" if sys.platform == "win32" else "")
    return (root or component_root()) / name


def model_path(root: Path | None = None) -> Path:
    return (root or component_root()) / MODEL_NAME


def is_installed(root: Path | None = None) -> bool:
    if sys.platform != "darwin":
        return False
    root = Path(root) if root else component_root()
    helper, model = helper_path(root), model_path(root)
    manifest = root / "manifest.json"
    if not (helper.is_file() and model.is_file() and manifest.is_file()):
        return False
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return payload.get("componentVersion") == COMPONENT_VERSION


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install_bundle(zip_path: str | Path, root: Path | None = None) -> Path:
    """Verify and install a component ZIP; returns the install directory."""
    if sys.platform != "darwin":
        raise ValueError("LaMa 组件当前仅提供 macOS 版本；Windows 使用基础细线修复")
    root = Path(root) if root else component_root()
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        for required in ("manifest.json", HELPER_NAME, MODEL_NAME):
            if required not in names:
                raise ValueError(f"组件包缺少 {required}")
        payload = json.loads(archive.read("manifest.json").decode("utf-8"))
        if payload.get("componentVersion") != COMPONENT_VERSION:
            raise ValueError(
                f"组件版本不匹配: {payload.get('componentVersion')} "
                f"(需要 {COMPONENT_VERSION})")
        for name, expected in payload.get("sha256", {}).items():
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise ValueError(f"组件校验失败: {name}")
        staging = Path(tempfile.mkdtemp(prefix="nc_lama_install_"))
        try:
            # zipfile does not restore the symlinks a PyInstaller onedir bundle
            # relies on; ditto preserves them on macOS.
            subprocess.run(["ditto", "-x", "-k", str(zip_path), str(staging)],
                           check=True)
            helper = staging / HELPER_NAME
            helper.chmod(helper.stat().st_mode | stat.S_IXUSR
                         | stat.S_IXGRP | stat.S_IXOTH)
            if root.exists():
                shutil.rmtree(root)
            root.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staging), str(root))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return root


_LINE_CHANNELS = {"green": (1, (0, 2)), "red": (2, (0, 1)),
                  "blue": (0, (1, 2))}

# A near-vertical scanner line on an upright polaroid sits at 2-3 degrees:
# past the strict vertical gate and far from horizontal.  Only a long, strong,
# narrow track is repaired this way, because at that angle busy content
# (water streaks, fabric, foliage) produces the same shape.  A blurred line
# measures 11-13 px wide, so wide tracks are accepted only with clearly
# stronger evidence than the 1-2 px ones.
_STEEP_MIN_SLOPE = 0.03
_STEEP_MAX_SLOPE = 0.06
_STEEP_MIN_STRENGTH = 15.0
_STEEP_NARROW_WIDTH = 10
_STEEP_MAX_WIDTH = 13
_STEEP_WIDE_MIN_STRENGTH = 20.0
# The LaMa component fills in fixed row blocks, so a wide line can survive at
# a block seam.  The classical narrow band interpolates along the trajectory
# row by row and is not affected, so wide steep tracks always take it.
_STEEP_CLASSICAL_WIDTH = 11


def _steep_vertical_tracks(array):
    """Track near-vertical lines that the strict vertical pass rejects."""
    tracks = tilted_stripes.detect_tilted_stripes(
        array, min_dev=4.5, min_span_ratio=0.5,
        min_strength=_STEEP_MIN_STRENGTH, max_step_bad_ratio=0.8,
        max_slope=_STEEP_MAX_SLOPE, seg_rows=128)
    found = []
    for track in tracks:
        if not _STEEP_MIN_SLOPE < abs(track.slope) < _STEEP_MAX_SLOPE:
            continue
        width = int(track.width)
        if width > _STEEP_MAX_WIDTH:
            continue
        if width > _STEEP_NARROW_WIDTH \
                and track.strength < _STEEP_WIDE_MIN_STRENGTH:
            continue
        found.append(track)
    return found


def line_mask(array, tracks):
    """Mask only pixels that carry a detected line's colour.

    Each row is judged against its own local chroma baseline, so the mask
    follows drifting lines and stays empty where they fade.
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


def split_tracks(array, tracks, flat_range=22.0):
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


def _repair_classically(image, tracks, stats):
    """Fill each track with the classical narrow band and count the pixels."""
    for track in tracks:
        image, mask = tilted_stripes.repair_tilted_stripes(
            image, [track],
            band_halfwidth=max(5, int(track.width) // 2 + 5),
            return_mask=True)
        stats["classicalTracks"] += 1
        stats["maskedPixels"] += int(mask.sum())
    return image


def _duplicates(track, others, width):
    """True when another pass already tracked this same line."""
    return any(
        abs(track.slope - other.slope) < 0.0025
        and abs(track.intercept - other.intercept) < max(12.0, 0.004 * width)
        and not (track.y1 < other.y0 or other.y1 < track.y0)
        for other in others)


def _fill_mask(array, mask, helper, chunk=1024, timeout=1800):
    height, width = mask.shape
    rows = np.flatnonzero(mask.any(axis=1))
    if rows.size == 0:
        return array, 0, 0
    pad, side, xstep = 96, 160, 1024
    workdir = Path(tempfile.mkdtemp(prefix="nc_lama_"))
    tasks, plans = [], []
    try:
        index = 0
        for cs in range(int(rows[0]), int(rows[-1]) + 1, chunk):
            ce = min(int(rows[-1]) + 1, cs + chunk)
            block = mask[cs:ce]
            if not block.any():
                continue
            cols = np.flatnonzero(block.any(axis=0))
            px0 = max(0, int(cols[0]) - side)
            px1 = min(width, int(cols[-1]) + 1 + side)
            py0, py1 = max(0, cs - pad), min(height, ce + pad)
            for cx0 in range(px0, px1, xstep):
                cx1 = min(px1, cx0 + xstep)
                if not mask[cs:ce, cx0:cx1].any():
                    continue
                qx0 = max(0, cx0 - 64)
                qx1 = min(width, cx1 + 64)
                patch_path = workdir / f"patch_{index}.png"
                mask_path = workdir / f"mask_{index}.png"
                out_path = workdir / f"out_{index}.png"
                cv2.imwrite(str(patch_path), array[py0:py1, qx0:qx1])
                cv2.imwrite(str(mask_path), mask[py0:py1, qx0:qx1])
                tasks.append({"patch": str(patch_path), "mask": str(mask_path),
                              "out": str(out_path)})
                plans.append((py0, py1, cx0, cx1, qx0, qx1, out_path))
                index += 1
        if not tasks:
            return array, 0, 0
        task_path = workdir / "tasks.json"
        task_path.write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
        result = subprocess.run([str(helper), str(task_path)],
                                capture_output=True, text=True,
                                timeout=timeout)
        if result.returncode != 0:
            raise RuntimeError(f"LaMa 组件失败: {result.stderr[-400:]}")
        for py0, py1, cx0, cx1, qx0, qx1, out_path in plans:
            filled = cv2.imread(str(out_path), cv2.IMREAD_COLOR)
            if filled is None or filled.shape[:2] != (py1 - py0, qx1 - qx0):
                raise RuntimeError(f"LaMa 组件输出无效: {out_path}")
            filled = filled.astype(array.dtype)
            local = mask[py0:py1, cx0:cx1]
            target = array[py0:py1, cx0:cx1]
            band = local.astype(bool)
            patch = filled[:, cx0 - qx0:cx1 - qx0]
            target[band] = patch[band]
        return array, len(plans), int(np.count_nonzero(mask))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def repair_all_lines(array, *, chunk=1024, flat_range=22.0,
                      timeout=1800, root: Path | None = None):
    """Repair vertical and horizontal scanner lines on a finished card.

    A polaroid export rotates the card so the thick border faces down; a
    scanner line that was vertical in the scan becomes horizontal here.
    Run the same detector on the transposed image for those lines and
    process both orientations.  Colored full-width lines are recognised by
    a relaxed span/strength gate that also accepts a few degrees of tilt,
    with shorter row segments so such a line stays a narrow peak.  A third
    pass covers near-vertical lines at 1.7-3.4 degrees on the upright card,
    which both of those passes reject; it accepts long, strong, narrow tracks
    and needs stronger evidence from a wide (11-13 px) one so busy content is
    not mistaken for a line.  A line both passes tracked is repaired once,
    by the steep pass.  Flat backgrounds use the classical fill, content
    areas go through the optional LaMa component; a wide (11 px and up)
    steep track always takes the classical narrow band, which follows the
    trajectory row by row instead of leaving a residue at a LaMa block seam.
    """
    root = Path(root) if root else component_root()
    installed = is_installed(root)
    stats = {"classicalTracks": 0, "lamaChunks": 0, "maskedPixels": 0}
    busy = np.zeros(array.shape[:2], np.uint8)
    height, width = array.shape[:2]

    def _process(image, tracks, transpose_mask=False):
        flat, busy_tracks = split_tracks(image, tracks, flat_range)
        image = _repair_classically(image, flat, stats)
        if busy_tracks:
            if installed:
                mask = line_mask(image, busy_tracks)
                busy[:] |= mask.T if transpose_mask else mask
            else:
                image = _repair_classically(image, busy_tracks, stats)
        return image

    vertical = tilted_stripes.detect_tilted_stripes(array)
    steep = _steep_vertical_tracks(array)
    if steep:
        vertical = [t for t in vertical if not _duplicates(t, steep, width)]
    array = _repair_classically(
        array, [t for t in steep if int(t.width) >= _STEEP_CLASSICAL_WIDTH],
        stats)
    narrow = [t for t in steep if int(t.width) < _STEEP_CLASSICAL_WIDTH]
    array = _process(array, vertical + narrow)

    horizontal = np.ascontiguousarray(array.transpose(1, 0, 2))
    tracks_h = tilted_stripes.detect_tilted_stripes(
        horizontal, min_dev=4.5, min_span_ratio=0.5,
        min_strength=4.5, max_step_bad_ratio=0.8,
        max_slope=0.06, seg_rows=128)
    if tracks_h:
        horizontal = _process(horizontal, tracks_h, transpose_mask=True)
        array[:] = horizontal.transpose(1, 0, 2)

    if installed and busy.any():
        array, chunks, pixels = _fill_mask(
            array, busy, helper_path(root), chunk=chunk, timeout=timeout)
        stats["lamaChunks"] = chunks
        stats["maskedPixels"] += pixels
    return array, stats


def repair_lines(array, tracks, *, chunk=1024, flat_range=22.0,
                 timeout=1800, root: Path | None = None):
    """Repair tilted line tracks: classical on flat, LaMa on busy content.

    Returns ``(array, stats)`` where stats has ``classicalTracks``,
    ``lamaChunks`` and ``maskedPixels``.
    """
    root = Path(root) if root else component_root()
    if tracks and not is_installed(root):
        raise RuntimeError("LaMa 组件未安装")
    flat, busy = split_tracks(array, tracks, flat_range)
    stats = {"classicalTracks": len(flat), "lamaChunks": 0,
             "maskedPixels": 0}
    for track in flat:
        array, tmask = tilted_stripes.repair_tilted_stripes(
            array, [track],
            band_halfwidth=max(5, int(track.width) // 2 + 5),
            return_mask=True)
        stats["maskedPixels"] += int(tmask.sum())
    if busy:
        mask = line_mask(array, busy)
        array, chunks, pixels = _fill_mask(
            array, mask, helper_path(root), chunk=chunk, timeout=timeout)
        stats["lamaChunks"] = chunks
        stats["maskedPixels"] += pixels
    return array, stats
