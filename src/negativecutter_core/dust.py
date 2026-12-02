"""Dust spot detection and repair for scanned film images.

Canonical implementation shared by the standalone APP (preview overlay +
export-time repair) and the packaged engine CLI (--dust-remove). Ported from
the standalone development tool dust/instant_dust_remover.py; detection and
TELEA repair semantics are identical. LaMa inpainting stays in the development
tool: torch is too large to ship in the packaged binaries.

Pipeline: multi-scale morphological top-hat/black-hat finds small isolated
spots brighter or darker than their neighborhood; connected components are
filtered by area and bounding box so noise and real content are rejected;
remaining pixels are repaired with cv2.inpaint(TELEA). 8-bit and 16-bit,
gray, BGR and BGRA inputs keep their depth and alpha through repair.
"""

import os
from dataclasses import dataclass, field

import cv2
import numpy as np

cv2.setNumThreads(max(1, (os.cpu_count() or 4)))

TILE_SIZE = 2048
TILE_MARGIN = 64


class DustCancelledError(Exception):
    """Raised when the caller's is_cancelled callback fires mid-scan."""


@dataclass
class DustSpot:
    """One connected dust component in full-image pixel coordinates."""

    x: int  # centroid
    y: int
    width: int  # bounding box
    height: int
    area: int


@dataclass
class DustResult:
    image_width: int
    image_height: int
    sensitivity: int
    mask: np.ndarray  # full-image 0/1 uint8, includes dilation
    spots: list = field(default_factory=list)

    def active_mask(self, excluded=()) -> np.ndarray:
        """Copy of the mask with the given spot indices removed."""
        mask = self.mask.copy()
        exclude_spots(mask, self.spots, excluded)
        return mask


# --------------------------------------------------------------------- io
def imread_any(path):
    # POSIX cv2.imread handles UTF-8 paths natively and avoids the full
    # np.fromfile staging buffer (about 1 GB extra RSS at 200MP). The
    # fromfile+imdecode route remains the fallback for Windows paths.
    if os.name == "posix":
        img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if img is not None:
            return img
    data = np.fromfile(path, dtype=np.uint8)
    if data.size == 0:
        raise FileNotFoundError(f"读不到文件: {path}")
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"无法解码图片: {path}")
    return img


def write_image(path, arr):
    ext = os.path.splitext(path)[1].lower() or ".png"
    ok, buf = cv2.imencode(ext, arr)
    if not ok:
        raise ValueError(f"无法写出: {path}")
    buf.tofile(path)


def to_bgr8(img):
    """Normalize to 8-bit BGR for detection; returns (bgr8, was_gray)."""
    if img.dtype == np.uint8:
        a = img
    elif img.dtype == np.uint16:
        a = (img >> 8).astype(np.uint8)
    else:
        a = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)

    if a.ndim == 2:
        return cv2.cvtColor(a, cv2.COLOR_GRAY2BGR), True
    if a.shape[2] == 4:
        return cv2.cvtColor(a, cv2.COLOR_BGRA2BGR), False
    return a, False


# --------------------------------------------------------------- detection
def sensitivity_to_threshold(sens):
    sens = float(min(100, max(1, sens)))
    return max(4.0, 6.0 + (100.0 - sens) * 0.25)


def detect_mask(bgr8, thr):
    """0/1 uint8 mask; multi-scale top-hat + black-hat, gray and color dust."""
    gray = cv2.cvtColor(bgr8, cv2.COLOR_BGR2GRAY)
    mask = np.zeros(gray.shape, np.uint8)

    for k, t in ((5, thr * 1.5), (9, thr), (17, thr * 0.8)):
        ker = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
        top = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, ker)
        bot = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, ker)
        hot = (top > t).astype(np.uint8) | (bot > t).astype(np.uint8)
        mask |= hot

    # Color cast dust: strongest single-channel response, unified threshold
    ker = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    peak = np.zeros(gray.shape, np.uint16)
    for c in range(3):
        ch = bgr8[:, :, c]
        np.maximum(
            peak,
            cv2.max(
                cv2.morphologyEx(ch, cv2.MORPH_TOPHAT, ker),
                cv2.morphologyEx(ch, cv2.MORPH_BLACKHAT, ker),
            ),
            out=peak,
        )
    mask |= (peak > thr).astype(np.uint8)
    return mask


def filter_mask(mask, min_area, max_bbox):
    """Reject noise (too small) and real content (too large) by component."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return None
    keep = np.zeros(n, bool)
    for i in range(1, n):
        w, h, area = stats[i, 2], stats[i, 3], stats[i, 4]
        if area < min_area or w > max_bbox or h > max_bbox:
            continue
        keep[i] = True
    if not keep.any():
        return None
    return keep[lab].astype(np.uint8)


def _check_cancel(is_cancelled):
    if is_cancelled is not None and is_cancelled():
        raise DustCancelledError()


def detect_spots(img, sensitivity=30, min_area=3, max_bbox=40, dilate=1,
                 on_progress=None, is_cancelled=None):
    """Tile-scan the whole image; return a DustResult with a merged full mask.

    Tiles overlap by TILE_MARGIN so spots on tile seams are not cut; merging
    the tile masks and labeling once afterwards gives each spot a single
    stable identity (no double counting at seams). uint8/uint16 inputs are
    converted to the 8-bit detection view per tile, so no full-image copy
    is ever allocated (matters at 200+ megapixels).
    """
    if img.dtype in (np.uint8, np.uint16):
        src = img  # to_bgr8 is exact per tile for these depths
    else:
        src, _ = to_bgr8(img)  # exotic dtype: normalize once, keep tiles exact
    H, W = src.shape[:2]
    thr = sensitivity_to_threshold(sensitivity)
    full = np.zeros((H, W), np.uint8)

    rows = list(range(0, H, TILE_SIZE))
    done = 0
    total = len(rows) * len(range(0, W, TILE_SIZE))
    for y0 in rows:
        y1 = min(H, y0 + TILE_SIZE)
        for x0 in range(0, W, TILE_SIZE):
            x1 = min(W, x0 + TILE_SIZE)
            _check_cancel(is_cancelled)
            py0, py1 = max(0, y0 - TILE_MARGIN), min(H, y1 + TILE_MARGIN)
            px0, px1 = max(0, x0 - TILE_MARGIN), min(W, x1 + TILE_MARGIN)
            tile8, _ = to_bgr8(src[py0:py1, px0:px1])
            m = detect_mask(tile8, thr)
            m = filter_mask(m, min_area, max_bbox)
            if m is not None:
                inner = (slice(y0 - py0, y1 - py0), slice(x0 - px0, x1 - px0))
                full[y0:y1, x0:x1] |= m[inner]
            done += 1
            if on_progress is not None:
                on_progress(done / total)

    if dilate > 0:
        full = cv2.dilate(full, np.ones((2 * dilate + 1,) * 2, np.uint8))

    spots = []
    n, _, stats, cent = cv2.connectedComponentsWithStats(full, 8)
    for i in range(1, n):
        spots.append(DustSpot(
            x=int(round(cent[i][0])), y=int(round(cent[i][1])),
            width=int(stats[i, 2]), height=int(stats[i, 3]),
            area=int(stats[i, 4]),
        ))
    return DustResult(image_width=W, image_height=H,
                      sensitivity=int(sensitivity), mask=full, spots=spots)


def exclude_spots(mask, spots, indices):
    """Clear excluded spots from a 0/1 mask in place (flood from centroid)."""
    for idx in indices:
        spot = spots[idx]
        if 0 <= spot.x < mask.shape[1] and 0 <= spot.y < mask.shape[0] \
                and mask[spot.y, spot.x]:
            cv2.floodFill(mask, None, (spot.x, spot.y), 0, flags=8)


# ------------------------------------------------------------------ repair
def repair_region(arr, mask, radius=3):
    """TELEA-inpaint the masked pixels; preserve dtype, channels and alpha."""
    mask8 = ((mask > 0).astype(np.uint8)) * 255
    if arr.dtype == np.uint8:
        if arr.ndim == 2:
            bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
            return cv2.cvtColor(cv2.inpaint(bgr, mask8, radius, cv2.INPAINT_TELEA),
                                cv2.COLOR_BGR2GRAY)
        fixed = cv2.inpaint(arr[:, :, :3], mask8, radius, cv2.INPAINT_TELEA)
        if arr.shape[2] == 4:
            out = arr.copy()
            out[:, :, :3] = fixed
            return out
        return fixed

    # 16-bit (and other depths): inpaint the 8-bit view, then add the scaled
    # repair delta back onto the source so bit depth survives untouched areas.
    src8, _ = to_bgr8(arr)
    fixed8 = cv2.inpaint(src8, mask8, radius, cv2.INPAINT_TELEA)
    delta = fixed8.astype(np.int16) - src8.astype(np.int16)
    scale = (np.iinfo(arr.dtype).max // 255) if arr.dtype == np.uint16 else 1
    if arr.ndim == 2:
        delta = delta[:, :, 0]
    target = arr[:, :, :3] if (arr.ndim == 3 and arr.shape[2] == 4) else arr
    repaired = target.astype(np.int64) + delta.astype(np.int64) * scale
    out = np.clip(repaired, 0, np.iinfo(arr.dtype).max).astype(arr.dtype)
    if arr.ndim == 3 and arr.shape[2] == 4:
        out = np.dstack([out, arr[:, :, 3]])
    return out


def repair_image(img, mask, radius=3, tile=TILE_SIZE,
                 on_progress=None, is_cancelled=None):
    """Tiled full-image repair **in place**; returns img for convenience.

    Repairing tile by tile into the source avoids a full-image copy (about
    1.2 GB at 200MP/16bit). Tiles read margins that may already contain
    repaired pixels from the previous tile; those are cleaner inpaint
    sources than the original dust, so quality is no worse than the
    copy-based version. Callers that still need the original must copy it
    themselves beforehand.
    """
    H, W = img.shape[:2]
    out = img
    rows = list(range(0, H, tile))
    done = 0
    total = len(rows) * len(range(0, W, tile))
    for y0 in rows:
        y1 = min(H, y0 + tile)
        for x0 in range(0, W, tile):
            x1 = min(W, x0 + tile)
            _check_cancel(is_cancelled)
            py0, py1 = max(0, y0 - TILE_MARGIN), min(H, y1 + TILE_MARGIN)
            px0, px1 = max(0, x0 - TILE_MARGIN), min(W, x1 + TILE_MARGIN)
            sub_mask = mask[py0:py1, px0:px1]
            if sub_mask.any():
                repaired = repair_region(img[py0:py1, px0:px1], sub_mask, radius)
                out[y0:y1, x0:x1] = repaired[y0 - py0:y1 - py0, x0 - px0:x1 - px0]
            done += 1
            if on_progress is not None:
                on_progress(done / total)
    return out
