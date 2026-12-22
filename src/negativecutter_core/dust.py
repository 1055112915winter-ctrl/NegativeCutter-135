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

A second, opt-in channel detects vertical scanner stripes (Epson-style dust
lines): per-segment column means are compared against flank-column baselines
channel by channel, so faint and single-channel colored lines stand out
after row averaging, while step edges and photo borders are rejected by a
left-right baseline gate. Detected stripes are repaired by interpolating
between the columns flanking each band, not TELEA. The spot channel
deliberately rejects these long stripes (max_bbox), so the two channels
never fight over the same pixels.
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


@dataclass
class StripeBand:
    """One vertical scanner stripe in full-image pixel coordinates."""

    x: int  # centroid
    y: int
    width: int  # bounding box
    height: int
    area: int


@dataclass
class StripeResult:
    image_width: int
    image_height: int
    sensitivity: int
    mask: np.ndarray  # full-image 0/1 uint8, includes dilation
    bands: list = field(default_factory=list)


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


DARK_WINDOW = 15
RING_PAD = 8


def _local_mean_std(gray, window=DARK_WINDOW):
    g = gray.astype(np.float32)
    mean = cv2.blur(g, (window, window))
    square = cv2.blur(g * g, (window, window))
    return mean, np.sqrt(np.maximum(square - mean * mean, 0))


def filter_textured(mask, gray, max_ring_std,
                    dark_max_mean=None, dark_ring_std=None):
    """Drop components whose surrounding ring is textured.

    A dust speck sits on a locally calm background; water shimmer, fabric
    weave and eye/eyebrow detail produce the same small top-hat peaks but are
    embedded in busy surroundings.  The ring is the bbox grown by RING_PAD
    minus the bbox itself, so the component cannot mask its own context.
    """
    if max_ring_std is None or not mask.any():
        return mask
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return mask
    g = gray.astype(np.float64)
    integral = cv2.integral(g)
    integral_sq = cv2.integral(g * g)
    h_img, w_img = gray.shape
    keep = np.zeros(n, bool)
    for i in range(1, n):
        x, y, w, h = (int(stats[i, 0]), int(stats[i, 1]),
                      int(stats[i, 2]), int(stats[i, 3]))
        x0, y0 = max(0, x - RING_PAD), max(0, y - RING_PAD)
        x1, y1 = min(w_img, x + w + RING_PAD), min(h_img, y + h + RING_PAD)
        outer = (x1 - x0) * (y1 - y0)
        inner = w * h
        if outer <= inner:
            continue
        sum_o = integral[y1, x1] - integral[y0, x1] \
            - integral[y1, x0] + integral[y0, x0]
        sq_o = integral_sq[y1, x1] - integral_sq[y0, x1] \
            - integral_sq[y1, x0] + integral_sq[y0, x0]
        sum_i = integral[y + h, x + w] - integral[y, x + w] \
            - integral[y + h, x] + integral[y, x]
        sq_i = integral_sq[y + h, x + w] - integral_sq[y, x + w] \
            - integral_sq[y + h, x] + integral_sq[y, x]
        mean = (sum_o - sum_i) / (outer - inner)
        var = (sq_o - sq_i) / (outer - inner) - mean * mean
        limit = max_ring_std
        if (dark_ring_std is not None and dark_max_mean is not None
                and mean <= dark_max_mean):
            limit = dark_ring_std
        if np.sqrt(max(var, 0.0)) <= limit:
            keep[i] = True
    return keep[labels].astype(np.uint8) if keep.any() else np.zeros_like(mask)


def _rimmed_dust(gray, threshold, min_area, max_bbox):
    """Require a coherent dark core, bright rim and quiet outer background."""
    smooth = cv2.GaussianBlur(gray, (0, 0), 1.6)
    base = cv2.blur(smooth, (55, 55))
    contrast = cv2.subtract(base, smooth)
    cores = (contrast > max(6, threshold * .23)).astype(np.uint8)
    cores = cv2.morphologyEx(cores, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    groups = cv2.dilate(cores, np.ones((13, 13), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(groups)
    result = np.zeros_like(gray)
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if area < max(50, min_area) or max(w, h) > max_bbox or min(w, h) < 5:
            continue
        roi = np.s_[max(0, y-15):y+h+15, max(0, x-15):x+w+15]
        core = (labels[roi] == i).astype(np.uint8) & cores[roi]
        if core.sum() < max(50, min_area):
            continue
        fill = cv2.dilate(core, np.ones((19, 19), np.uint8))
        outer = cv2.dilate(fill, np.ones((13, 13), np.uint8)) - fill
        bg, noise = cv2.meanStdDev(gray[roi], mask=outer)
        level, sigma = bg.item(), noise.item()
        if sigma > 10 or level - cv2.mean(gray[roi], mask=core)[0] < max(7, 1.55*sigma):
            continue
        rim = gray[roi][(fill - core) > 0]
        # Clouds can have a dark centre and a gradual light flank.
        # Require a distinct bright fringe close to the dark core.
        if (rim.size and (rim > level + max(17, 2.4 * sigma)).mean() > .018
                and (rim > level + max(7, 1.55 * sigma)).mean() > .035):
            # The broad ring is evidence only. Keep the actual repair
            # close to the core and follow curved outlines.
            tight = cv2.dilate(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
            # Follow bright halo segments beyond the core without
            # expanding the whole mask into normal grain.
            halo = (gray[roi] > level + max(8, 2.3 * sigma)).astype(np.uint8) & fill
            halo = cv2.morphologyEx(halo, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
            # Low-contrast fringes can sit beyond the tight mask. Only
            # extend where the smoothed signal still rises above the sky.
            if sigma > 6:
                halo |= (smooth[roi] > level + .7 * sigma).astype(np.uint8) & fill
            result[roi] |= tight | cv2.dilate(halo, np.ones((5, 5), np.uint8))
    return result


def detect_spots(img, sensitivity=30, min_area=3, max_bbox=40, dilate=1,
                 protect_ring_std=6.0, dark_boost=True,
                 dark_max_mean=70.0, dark_max_std=6.0,
                 dark_threshold_scale=0.45,
                 protect_dark_mean=None, protect_dark_ring_std=None,
                 on_progress=None, is_cancelled=None):
    """Tile-scan the whole image; return a DustResult with a merged full mask.

    Tiles overlap by TILE_MARGIN so spots on tile seams are not cut; merging
    the tile masks and labeling once afterwards gives each spot a single
    stable identity (no double counting at seams). uint8/uint16 inputs are
    converted to the 8-bit detection view per tile, so no full-image copy
    is ever allocated (matters at 200+ megapixels).

    Region-adaptive behaviour: components whose surrounding ring is textured
    (water shimmer, fabric, eye detail) are protected via ``protect_ring_std``
    (8-bit gray levels; ``None`` disables protection), while dark, flat areas
    get an extra low-threshold pass (``dark_boost``), because faint scan dust
    there sits far below the global threshold without risking content.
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
            # Suppress isolated grain only in the detection input.
            guide = tile8 if min_area == 1 else cv2.GaussianBlur(tile8, (9, 9), 1.55)
            m = detect_mask(guide, thr)
            gray = None
            if dark_boost:
                gray = cv2.cvtColor(tile8, cv2.COLOR_BGR2GRAY)
                mean, std = _local_mean_std(gray)
                dark_flat = (mean <= dark_max_mean) & (std <= dark_max_std)
                if dark_flat.any():
                    # Use luminance only in the faint pass. Shadow chroma noise
                    # can have strong single-channel peaks even at low luma.
                    smooth = cv2.GaussianBlur(gray, (5, 5), 1)
                    residual = cv2.absdiff(smooth, cv2.blur(smooth, (25, 25)))
                    noise = cv2.blur(std, (41, 41))
                    low = residual > np.maximum(thr * dark_threshold_scale, 5 * noise)
                    m |= (low & dark_flat.astype(np.uint8))
            m = filter_mask(m, min_area, max_bbox)
            if m is not None and protect_ring_std is not None:
                if gray is None:
                    gray = cv2.cvtColor(tile8, cv2.COLOR_BGR2GRAY)
                m = filter_textured(
                    m, gray, protect_ring_std,
                    dark_max_mean=protect_dark_mean,
                    dark_ring_std=protect_dark_ring_std)
            if max_bbox > 40:
                if gray is None:
                    gray = cv2.cvtColor(tile8, cv2.COLOR_BGR2GRAY)
                # Broad low-contrast highlights are ambiguous without a rim.
                if m is not None:
                    _, ids, boxes, _ = cv2.connectedComponentsWithStats(m)
                    weak = cv2.absdiff(gray, cv2.blur(gray, (41, 41))) < 65
                    strong = np.bincount(ids[~weak], minlength=len(boxes))
                    reject = (boxes[:, 4] >= 60) & (strong < 5)
                    m[reject[ids]] = 0
                large = _rimmed_dust(gray, thr, min_area, max_bbox)
                m = large if m is None else m | large
            if m is not None and m.any():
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
    """Use nearby intact grain for large repairs on flat backgrounds."""
    out = _inpaint(arr, mask, radius)
    binary = (mask > 0).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(binary)
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if area < 180 or max(w, h) > 128:
            continue
        roi = np.s_[y:y+h, x:x+w]
        region = labels[roi] == i
        # No reliable donor means no edit, including at image edges.
        out[roi][region] = arr[roi][region]
        # Estimate local grain from a clean border, excluding other repairs.
        border = np.s_[max(0, y-10):y+h+10, max(0, x-10):x+w+10]
        clean = binary[border] == 0
        if clean.sum() < 64:
            continue
        color = arr if arr.ndim == 2 else arr[:, :, :3]
        local = color[border].astype(np.float32)
        reference = local[clean]
        level = reference.mean(axis=0)
        spread = reference.std(axis=0)
        scale = np.iinfo(arr.dtype).max
        if spread.max() > scale * .075:
            continue
        best, texture = float("inf"), None
        for dx, dy in ((-w, 0), (w, 0), (0, -h), (0, h),
                       (-w, -h), (w, -h), (-w, h), (w, h)):
            u, v = x + dx, y + dy
            if u < 0 or v < 0 or u+w > arr.shape[1] or v+h > arr.shape[0]:
                continue
            donor = np.s_[v:v+h, u:u+w]
            if binary[donor].any():
                continue
            patch = color[donor].astype(np.float32)
            mean = patch.mean(axis=(0, 1))
            std = patch.std(axis=(0, 1))
            score = np.mean(abs(mean - level) + 3 * abs(std - spread))
            if score < best and std.max() <= scale * .055:
                best = score
                texture = patch - cv2.GaussianBlur(patch, (0, 0), 5)
        if texture is None or best > scale * .075:
            continue
        # Interpolate the background using only intact pixels. TELEA can
        # leave radial streaks across wide holes even after smoothing.
        weights = clean.astype(np.float32)
        sigma = max(4, min(w, h) / 3)
        if local.ndim == 3:
            weights = weights[:, :, None]
        total = cv2.GaussianBlur(weights, (0, 0), sigma)
        if local.ndim == 3:
            total = total[:, :, None]
        base = cv2.GaussianBlur(local * weights, (0, 0), sigma) / np.maximum(total, 1e-6)
        top, left = min(y, 10), min(x, 10)
        base = base[top:top+h, left:left+w]
        target = out[roi] if arr.ndim == 2 else out[roi][:, :, :3]
        target[region] = np.clip(base[region] + texture[region], 0, scale)
    return out


def _inpaint(arr, mask, radius):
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


# ------------------------------------------------------------ stripe channel
STRIPE_TILE_WIDTH = 1024
STRIPE_TILE_MARGIN = 96


def _column_deviation(cm, w1, w2):
    """Per-segment column deviation from the two-sided flank baseline.

    cm: (S, Wt) column means of one channel. Returns (dev, step), each
    (S, Wt): dev is cm minus the median of the flank columns on both sides;
    step is |left flank median - right flank median|. Averaging hundreds of
    rows crushes grain by sqrt(N), so a stripe only ~1 gray level strong
    still stands out, while step is large at real edges (photo borders,
    soft ramps) and ~0 around a true stripe.
    """
    S, Wt = cm.shape
    dev = np.zeros_like(cm)
    step = np.zeros_like(cm)
    elig = np.zeros(Wt, bool)  # both flanks exist (not at tile/image edge)
    for x in range(Wt):
        l0, l1 = max(0, x - w2), max(0, x - w1)
        r0, r1 = min(Wt, x + 1 + w1), min(Wt, x + 1 + w2)
        parts = [cm[:, a:b] for a, b in ((l0, l1), (r0, r1)) if b > a]
        if len(parts) < 2:
            continue  # one-sided baseline: the step gate cannot work, skip
        base = np.median(np.concatenate(parts, axis=1), axis=1)
        dev[:, x] = cm[:, x] - base
        lb = np.median(cm[:, l0:l1], axis=1)
        rb = np.median(cm[:, r0:r1], axis=1)
        step[:, x] = np.abs(lb - rb)
        elig[x] = True
    return dev, step, elig


def detect_stripes(img, sensitivity=30, min_len=250, max_width=8,
                   seg_rows=512, on_progress=None, is_cancelled=None):
    """Detect vertical scanner stripes; return a StripeResult.

    Column statistics, not pixel thresholds: within full-height column
    strips, each column's mean is compared against the median of its flank
    columns per ``seg_rows`` segment and per channel. Averaging hundreds of
    rows exposes faint (sub-gray-level) and single-channel colored lines
    that morphology thresholds miss. Gates: the deviation must beat a
    robust noise floor (max of the sensitivity-derived threshold and
    6*MAD), dominate the left-right baseline difference (rejects step
    edges and soft ramps such as photo borders), and survive a wide-flank
    recheck that condemns columns sitting on a real edge transition
    (edge shadows: the baseline step jumps at the wider scale), while a
    line on a mere brightness gradient passes. A column must keep one dev
    sign and qualify in several segments. Mask rows are refined per pixel
    against the same-sign
    row flank baseline, so only rows where the line is actually visible
    are repaired. Full-height vertical scratches match this signature too;
    the channel is opt-in so callers decide whether such content may be
    repaired.
    """
    if img.dtype in (np.uint8, np.uint16):
        src = img  # to_bgr8 is exact per strip for these depths
    else:
        src, _ = to_bgr8(img)
    H, W = src.shape[:2]
    sh = max(64, int(seg_rows))
    thr = float(np.clip(sensitivity_to_threshold(sensitivity) * 0.045, 0.4, 3.0))
    w1 = max_width + 2
    w2 = w1 + 3 * max_width
    w1b = 3 * max_width + 2   # wide-flank scale: shadows grow, lines do not
    w2b = w1b + 3 * max_width
    min_run = max(min_len, min(H // 3, 2000))
    full = np.zeros((H, W), np.uint8)
    seg_edges = [(s0, min(H, s0 + sh)) for s0 in range(0, H, sh)]
    seg_w = np.array([s1 - s0 for s0, s1 in seg_edges], np.float32)

    xs = list(range(0, W, STRIPE_TILE_WIDTH))
    for done, x0 in enumerate(xs, start=1):
        _check_cancel(is_cancelled)
        x1 = min(W, x0 + STRIPE_TILE_WIDTH)
        px0, px1 = max(0, x0 - STRIPE_TILE_MARGIN), min(W, x1 + STRIPE_TILE_MARGIN)
        inner_off = x0 - px0
        tile8, _ = to_bgr8(src[:, px0:px1])
        Wt = tile8.shape[1]
        S = len(seg_edges)

        cm = np.empty((S, Wt, 3), np.float32)
        for si, (s0, s1) in enumerate(seg_edges):
            cm[si] = tile8[s0:s1].astype(np.float32).mean(axis=0)

        devs, steps, devs_w, steps_w = [], [], [], []
        elig = np.zeros(Wt, bool)
        for c in range(3):
            dev, step, elig_c = _column_deviation(cm[:, :, c], w1, w2)
            dev_w, step_w, _ = _column_deviation(cm[:, :, c], w1b, w2b)
            devs.append(dev)
            steps.append(step)
            devs_w.append(dev_w)
            steps_w.append(step_w)
            elig |= elig_c
        devs = np.stack(devs)    # (3, S, Wt)
        steps = np.stack(steps)
        devs_w = np.stack(devs_w)
        steps_w = np.stack(steps_w)

        # Robust per-strip noise floor: real stripes beat max(thr, 6*MAD).
        flat = np.abs(devs).ravel()
        mad = 1.4826 * np.median(np.abs(flat - np.median(flat)))
        thr_eff = max(thr, 6.0 * mad)

        # Column signature: the channel with the strongest overall deviation.
        devfull = (devs * seg_w[None, :, None]).sum(axis=1) / seg_w.sum()
        ch_x = np.argmax(np.abs(devfull), axis=0)  # (Wt,)
        sig_full = devfull[ch_x, np.arange(Wt)]
        dsign = np.where(sig_full >= 0, 1.0, -1.0)
        ch2d = np.broadcast_to(ch_x, (S, Wt))
        s2d = np.arange(S)[:, None]
        x2d = np.arange(Wt)[None, :]
        devsig = devs[ch2d, s2d, x2d]    # (S, Wt) signed-channel deviation
        stepsig = steps[ch2d, s2d, x2d]
        devsig_w = devs_w[ch2d, s2d, x2d]
        stepsig_w = steps_w[ch2d, s2d, x2d]

        signed = devsig * dsign[None, :]
        # Wide-baseline edge check: condemn only when widening the flank
        # window reveals a real edge (step jumps well past gradient growth)
        # and the deviation there is step-dominated. A true line keeps a
        # near-zero step at both scales; a slow global gradient grows the
        # step only linearly, below the jump factor.
        wide_edge = (stepsig_w > np.maximum(2.5 * stepsig + 1.0, 6.0)) \
            & (np.abs(devsig_w) <= 1.5 * stepsig_w)
        qual = (signed >= thr_eff) \
            & (signed > 1.5 * stepsig + 0.3) \
            & (np.abs(sig_full)[None, :] >= 0.25 * thr_eff) \
            & ~wide_edge \
            & elig[None, :]

        # Candidate columns: a real line qualifies in several segments; a
        # one-segment fluke (grain, short content) never does.
        min_segs = 1 if S == 1 else max(2, int(np.ceil(min_run / sh)))
        cand = np.flatnonzero(qual.sum(axis=0) >= min_segs)
        cand = cand[(cand >= inner_off) & (cand < inner_off + (x1 - x0))]
        bands = []
        if cand.size:
            for grp in np.split(cand, np.flatnonzero(np.diff(cand) > 2) + 1):
                if grp.size <= max_width:
                    bands.append((int(grp[0]), int(grp[-1]) + 1))

        # Row-level refinement: mask only rows where the line is visible.
        for b0, b1 in bands:
            for x in range(b0, b1):
                qcol = qual[:, x]
                if not qcol.any():
                    continue
                c = int(ch_x[x])
                f0, f1 = max(0, x - w2), max(0, x - w1)
                g0, g1 = min(Wt, x + 1 + w1), min(Wt, x + 1 + w2)
                fl = np.concatenate(
                    [tile8[:, a:b, c] for a, b in ((f0, f1), (g0, g1)) if b > a],
                    axis=1)
                if fl.size == 0:
                    continue
                rdev = (tile8[:, x, c].astype(np.float32)
                        - np.median(fl.astype(np.float32), axis=1)) * dsign[x]
                rows_q = np.repeat(qcol, sh)[:H]
                rthr = np.repeat(
                    np.maximum(1.0, 0.4 * devsig[:, x].clip(min=0)), sh)[:H]
                full[:, x0 + (x - inner_off)] |= (rows_q & (rdev >= rthr)).astype(np.uint8)
        if on_progress is not None:
            on_progress(done / len(xs))

    full = cv2.morphologyEx(full, cv2.MORPH_CLOSE, np.ones((65, 1), np.uint8))
    full = cv2.dilate(full, np.ones((1, 3), np.uint8))  # cover soft stripe edges

    bands_out = []
    n, lab, stats, cent = cv2.connectedComponentsWithStats(full, 8)
    keep = np.zeros(n, bool)
    for i in range(1, n):
        if stats[i, 3] >= min_run and stats[i, 2] <= max_width + 2:
            keep[i] = True
            bands_out.append(StripeBand(
                x=int(round(cent[i][0])), y=int(round(cent[i][1])),
                width=int(stats[i, 2]), height=int(stats[i, 3]),
                area=int(stats[i, 4]),
            ))
    full = keep[lab].astype(np.uint8) if keep.any() else np.zeros_like(full)
    return StripeResult(image_width=W, image_height=H,
                        sensitivity=int(sensitivity), mask=full, bands=bands_out)


def repair_stripes(img, mask, on_progress=None, is_cancelled=None, *,
                   anchor_gap=2, anchor_width=4, narrow_mode=False):
    """Fill vertical stripe pixels in place; returns img for convenience.

    The detected mask is a spatial hint, not a hard repair boundary. Within
    a small corridor around each hinted band, every row is checked for the
    same signed, channel-specific deviation that identified the stripe. The
    strongest supported deviant run is repaired even after the line drifts
    away from the hint; a bounded vertical search margin similarly bridges
    detection dropouts only when fresh row evidence remains. Clean content
    elsewhere in the corridor is left bit-identical.

    Both the row baseline and the interpolation anchors are medians taken a
    few columns away from the repaired run, rather than its immediate (and
    often still polluted) neighbours. Runs in the native dtype, so 16-bit
    depth and a BGRA alpha channel survive untouched.

    ``narrow_mode`` repairs the hinted band directly and judges each row
    against its immediate neighbours, which keeps tilted-stripe repair from
    flattening pattern.  The default preserves the wide-shoulder behaviour
    of the vertical scanner-stripe channel.
    """
    H, W = mask.shape
    ch = 1 if img.ndim == 2 else min(img.shape[2], 3)
    col_has = mask.any(axis=0)
    edges = np.flatnonzero(np.diff(
        np.concatenate(([False], col_has, [False])).astype(np.int8)))
    spans = edges.reshape(-1, 2)
    total = len(spans)
    for done, (b0, b1) in enumerate(spans, start=1):
        _check_cancel(is_cancelled)
        b0, b1 = int(b0), int(b1)
        hinted_rows = mask[:, b0:b1].any(axis=1)
        row_edges = np.flatnonzero(np.diff(np.concatenate(
            ([False], hinted_rows, [False])).astype(np.int8)))
        if row_edges.size == 0:
            continue
        # Column-stat detection can lose a drifting stripe for a few
        # segments. Search a bounded vertical margin around each masked run,
        # but write there only when fresh row evidence confirms the stripe.
        include_rows = np.zeros(H, bool)
        row_pad = 2048
        for r0, r1 in row_edges.reshape(-1, 2):
            include_rows[max(0, r0 - row_pad):min(H, r1 + row_pad)] = True
        row_ids = np.flatnonzero(include_rows)

        band_width = b1 - b0
        pad = max(8, min(32, 3 * band_width))
        c0, c1 = max(0, b0 - pad), min(W, b1 + pad)
        l0 = max(0, c0 - anchor_gap - anchor_width)
        l1 = max(0, c0 - anchor_gap)
        r0 = min(W, c1 + anchor_gap)
        r1 = min(W, c1 + anchor_gap + anchor_width)
        a0 = min(c0, l0) if l1 > l0 else c0
        a1 = max(c1, r1) if r1 > r0 else c1
        if img.ndim == 2:
            source = img[row_ids, a0:a1].astype(np.float64)
        else:
            source = img[row_ids, a0:a1, :ch].astype(np.float64)
        hint = mask[row_ids, c0:c1].astype(bool)

        left = np.median(source[:, l0 - a0:l1 - a0], axis=1) \
            if l1 > l0 else None
        right = np.median(source[:, r0 - a0:r1 - a0], axis=1) \
            if r1 > r0 else None
        if left is None and right is None:
            continue  # no clean pixels from which to build a baseline
        both_sides = left is not None and right is not None
        if left is None:
            left = right
        if right is None:
            right = left
        if both_sides:
            left_pos = (l0 + l1 - 1) / 2.0
            right_pos = (r0 + r1 - 1) / 2.0
            t = ((np.arange(c0, c1, dtype=np.float64) - left_pos)
                 / (right_pos - left_pos))
        else:
            t = np.zeros(c1 - c0, dtype=np.float64)
        if img.ndim == 2:
            baseline = left[:, None] * (1 - t)[None, :] \
                + right[:, None] * t[None, :]
        else:
            baseline = left[:, None, :] * (1 - t)[None, :, None] \
                + right[:, None, :] * t[None, :, None]
        corridor = source[:, c0 - a0:c1 - a0]
        deviation = corridor - baseline

        # A stripe keeps its colour and polarity along the band. Select the
        # strongest channel from the hint, then use it only to locate the
        # horizontal extent; all colour channels are interpolated together.
        if img.ndim == 2:
            channel = None
            sign = 1.0 if np.median(deviation[hint]) >= 0 else -1.0
        else:
            shifts = np.array([
                np.median(deviation[:, :, c][hint]) for c in range(ch)
            ])
            channel = int(np.argmax(np.abs(shifts)))
            sign = 1.0 if shifts[channel] >= 0 else -1.0
        signed = deviation * sign if channel is None \
            else deviation[:, :, channel] * sign
        amplitude = np.full(row_ids.size, np.nan)
        hint_rows = np.flatnonzero(hint.any(axis=1))
        if hint_rows.size:
            amplitude[hint_rows] = np.nanpercentile(
                np.where(hint[hint_rows], signed[hint_rows], np.nan),
                75, axis=1)
        valid_amplitude = amplitude[np.isfinite(amplitude)]
        if valid_amplitude.size == 0:
            continue
        band_amplitude = float(np.percentile(valid_amplitude, 75))
        # Rows in the vertical search margin have no hint of their own; use
        # the masked band's strength as their evidence threshold.
        amplitude = np.where(
            np.isfinite(amplitude), amplitude, band_amplitude)
        value_scale = np.iinfo(img.dtype).max / 255.0 \
            if img.dtype.kind in "iu" else 1.0
        thresholds = np.maximum(1.5 * value_scale, 0.35 * amplitude)
        hot = cv2.morphologyEx(
            (signed >= thresholds[:, None]).astype(np.uint8),
            cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8)).astype(bool)
        detached_min = max(1.5 * value_scale, 0.5 * band_amplitude)

        for ri, y in enumerate(row_ids):
            if ri % 256 == 0:
                _check_cancel(is_cancelled)
            hint_cols = np.flatnonzero(hint[ri])
            if narrow_mode:
                # Narrow mode: follow the hinted trajectory directly and
                # judge each row against its immediate neighbours. A content
                # boundary shifts the corridor-wide baseline used by the
                # detector, which would otherwise leave unrepaired dashes in
                # an otherwise continuous line.
                if hint_cols.size == 0:
                    continue
                runs = [(int(hint_cols[0]), int(hint_cols[-1]) + 1)]
            else:
                expanded = hint[ri].copy()
                hot_edges = np.flatnonzero(np.diff(np.concatenate(
                    ([False], hot[ri], [False])).astype(np.int8)))
                best_run = None
                best_score = -np.inf
                for h0, h1 in hot_edges.reshape(-1, 2):
                    touching = hint[ri, h0:h1].any()
                    peak = float(signed[ri, h0:h1].max())
                    # A drifting line can lose contact with its fixed-column
                    # hint. Permit a detached run only when its peak is
                    # supported by the band's overall strength; a slight
                    # preference for a touching run suppresses unrelated
                    # texture in the corridor.
                    if not touching and peak < detached_min:
                        continue
                    score = peak * (1.25 if touching else 1.0)
                    if score > best_score:
                        best_score = score
                        best_run = (h0, h1)
                if best_run is not None:
                    expanded[best_run[0]:best_run[1]] = True
                run_edges = np.flatnonzero(np.diff(np.concatenate(
                    ([False], expanded, [False])).astype(np.int8)))
                runs = [tuple(int(v) for v in pair)
                        for pair in run_edges.reshape(-1, 2)]
            for s0, s1 in runs:
                x0, x1 = c0 + int(s0), c0 + int(s1)
                al0 = max(a0, x0 - anchor_gap - anchor_width)
                al1 = max(a0, x0 - anchor_gap)
                ar0 = min(a1, x1 + anchor_gap)
                ar1 = min(a1, x1 + anchor_gap + anchor_width)
                lv = np.median(source[ri, al0 - a0:al1 - a0], axis=0) \
                    if al1 > al0 else None
                rv = np.median(source[ri, ar0 - a0:ar1 - a0], axis=0) \
                    if ar1 > ar0 else None
                if lv is None and rv is None:
                    continue
                if lv is None:
                    lv = rv
                if rv is None:
                    rv = lv
                rt = (np.arange(x1 - x0, dtype=np.float64) + 1.0) \
                    / (x1 - x0 + 1.0)
                fill = lv * (1 - rt) + rv * rt if img.ndim == 2 \
                    else lv[None, :] * (1 - rt)[:, None] \
                    + rv[None, :] * rt[:, None]
                if narrow_mode:
                    band = img[y, x0:x1] if img.ndim == 2 \
                        else img[y, x0:x1, :ch]
                    if float(np.max(np.abs(
                            band.astype(np.float64) - fill))) < max(
                            1.5 * value_scale, 0.35 * band_amplitude):
                        continue  # no line left in this row: keep content
                if img.dtype.kind in "iu":
                    fill = np.rint(fill).clip(0, np.iinfo(img.dtype).max)
                if img.ndim == 2:
                    img[y, x0:x1] = fill.astype(img.dtype)
                else:
                    img[y, x0:x1, :ch] = fill.astype(img.dtype)
        if on_progress is not None:
            on_progress(done / total)
    return img
