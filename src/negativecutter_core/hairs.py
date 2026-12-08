"""Detection and repair of soft, elongated dust hairs and scratches.

The round-spot channel in :mod:`negativecutter_core.dust` filters connected
components by ``max_bbox`` and rejects long, thin marks.  Fine hairs and soft
scratches are wider and lower-contrast than spots at full scan resolution, so
they survive both the spot pass and the vertical stripe pass.

This channel uses a multi-scale white top-hat (kernels larger than the hair's
blurred width), keeps components that are thin relative to their length, and
accepts them only when the immediate surrounding background is smooth and
dark-ish.  That rejects photo content, fabric texture and the bright fuzzy
edge of a subject while keeping isolated hairs on dark backgrounds.  The mask
is dilated to cover the soft glow before TELEA inpainting.
"""

from dataclasses import dataclass

import cv2
import numpy as np

from . import dust

_KERNELS = (31, 41, 61, 81)
_RING = 8
_RING_WINDOW = 15


@dataclass
class HairResult:
    image_width: int
    image_height: int
    sensitivity: int
    mask: np.ndarray
    count: int
    skipped: bool = False


def detect_hairs(img, *, sensitivity=30, min_area=50, max_length=400,
                 max_thickness=14.0, smooth_std=11.0, smooth_mean=80.0,
                 dilate=8, max_count=150):
    """Return a full-image mask of soft dust hairs.

    ``sensitivity`` follows the dust convention (higher = weaker marks
    accepted).  ``mask`` is uint8 0/1 and already dilated to cover the hair's
    soft glow.  Detection runs on an 8-bit copy; the caller repairs the
    original dtype.
    """
    bgr8, _ = dust.to_bgr8(img)
    gray = cv2.cvtColor(bgr8, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape

    response = np.zeros_like(gray, dtype=np.float32)
    for size in _KERNELS:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
        response = np.maximum(
            response, cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel))

    threshold = max(10.0, 28.0 - 0.20 * float(sensitivity))
    strong = (response >= threshold).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(strong, 8)

    xs, ys, ws, hs, areas = (stats[:, 0], stats[:, 1], stats[:, 2],
                             stats[:, 3], stats[:, 4])
    lengths = np.maximum(ws, hs)
    thickness = areas / np.maximum(lengths, 1)
    valid = ((areas >= min_area) & (lengths >= 20) & (lengths <= max_length)
             & (thickness <= max_thickness)
             & (lengths / np.maximum(thickness, 1) >= 3.5))
    valid[0] = False

    mean = cv2.blur(gray, (_RING_WINDOW, _RING_WINDOW)).astype(np.float32)
    square = cv2.blur(gray.astype(np.float32) ** 2,
                      (_RING_WINDOW, _RING_WINDOW))
    std = np.sqrt(np.maximum(square - mean * mean, 0))
    integral_std = cv2.integral(std)
    integral_gray = cv2.integral(gray.astype(np.float32))

    kept = 0
    for index in np.flatnonzero(valid):
        x, y = int(xs[index]), int(ys[index])
        w, h = int(ws[index]), int(hs[index])
        x0, y0 = max(0, x - _RING), max(0, y - _RING)
        x1, y1 = min(width, x + w + _RING), min(height, y + h + _RING)
        outer = (x1 - x0) * (y1 - y0)
        inner = w * h
        if outer <= inner:
            valid[index] = False
            continue
        outer_std = (integral_std[y1, x1] - integral_std[y0, x1]
                     - integral_std[y1, x0] + integral_std[y0, x0])
        inner_std = (integral_std[y + h, x + w] - integral_std[y, x + w]
                     - integral_std[y + h, x] + integral_std[y, x])
        outer_gray = (integral_gray[y1, x1] - integral_gray[y0, x1]
                      - integral_gray[y1, x0] + integral_gray[y0, x0])
        inner_gray = (integral_gray[y + h, x + w] - integral_gray[y, x + w]
                      - integral_gray[y + h, x] + integral_gray[y, x])
        ring_std = (outer_std - inner_std) / (outer - inner)
        ring_mean = (outer_gray - inner_gray) / (outer - inner)
        if ring_std > smooth_std or ring_mean > smooth_mean:
            valid[index] = False
        else:
            kept += 1

    if max_count and kept > max_count:
        # Content-rich cards (foliage, wires) can produce hundreds of thin
        # high-contrast edges; repairing them would erase real detail.
        return HairResult(width, height, int(sensitivity),
                          np.zeros((height, width), np.uint8), kept, True)
    lookup = np.zeros(count, bool)
    lookup[valid] = True
    mask = lookup[labels].astype(np.uint8)
    if dilate > 0 and mask.any():
        mask = cv2.dilate(mask, np.ones((dilate, dilate), np.uint8))
    return HairResult(width, height, int(sensitivity), mask, kept)


def repair_hairs(img, result_or_mask, *, radius=4, is_cancelled=None):
    """Repair detected hairs in place with TELEA inpainting."""
    mask = result_or_mask.mask if isinstance(result_or_mask, HairResult) \
        else result_or_mask
    if not np.any(mask):
        return img
    return dust.repair_image(img, mask, radius=radius,
                             is_cancelled=is_cancelled)
