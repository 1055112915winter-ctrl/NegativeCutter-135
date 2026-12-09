"""Detect and repair faint scanner stripes that are not perfectly vertical.

``dust.detect_stripes`` compares fixed columns.  A stripe that drifts across
columns by even one degree is invisible to it: the deviation is spread over
several columns and no single column keeps it for the required number of
segments.  Such stripes are common on flatbed scans because the film holder
(or the print itself) is slightly rotated relative to the sensor.

This module keeps the same per-segment column-statistics idea, but tracks a
narrow chroma peak across row segments, fits a line ``x = slope*y +
intercept`` per stripe, and repairs it with ``dust.repair_stripes`` using a
trajectory-following mask.  Only coloured lines are tracked: luminance steps
and soft content edges are rejected by a two-sided flank check, while a true
stripe has a narrow peak with quiet flanks at both sides.

Arrays follow the OpenCV convention used by ``dust``: ``H x W`` grayscale or
``H x W x 3`` BGR, uint8 or uint16.  Detection runs on an 8-bit copy; repair
keeps the caller's dtype and alpha channel.
"""

from dataclasses import dataclass

import numpy as np

from . import dust

_CHANNEL_INDEX = {
    "green": (1, (0, 2)),
    "red": (2, (0, 1)),
    "blue": (0, (1, 2)),
}
_SEG_ROWS = 256
_LINK_PX = 10
_BASELINE_WINDOW = 41
_WIDE_BASELINE = 96
_RAW_FLANK_RATIO = 0.7
_FLANK = 8
_FLANK_RATIO = 0.55


@dataclass
class TiltedStripe:
    """One tracked stripe in full-image pixel coordinates."""

    slope: float
    intercept: float  # x at y = 0
    y0: int
    y1: int
    width: int
    strength: float
    channel: str


def _excess(bgr8, channel):
    c, (a, b) = _CHANNEL_INDEX[channel]
    return (bgr8[:, :, c].astype(np.float32)
            - 0.5 * (bgr8[:, :, a].astype(np.float32)
                     + bgr8[:, :, b].astype(np.float32)))


def _is_peak(dev, x, threshold):
    value = abs(dev[x])
    if value < threshold:
        return False
    if value <= abs(dev[x - 1]) or value < abs(dev[x + 1]):
        return False
    if x - _FLANK < 0 or x + _FLANK >= dev.size:
        return False
    return (abs(dev[x - _FLANK]) < _FLANK_RATIO * value
            and abs(dev[x + _FLANK]) < _FLANK_RATIO * value)


def _peak_width(dev, x, threshold):
    half = 0.5 * abs(dev[x])
    lo = x
    while lo > 0 and abs(dev[lo - 1]) >= half:
        lo -= 1
    hi = x
    while hi + 1 < dev.size and abs(dev[hi + 1]) >= half:
        hi += 1
    return max(1, hi - lo + 1)


def _raw_flank_ratio(column, x, window=_WIDE_BASELINE):
    """How much of the raw excursion survives one ``_FLANK`` away from ``x``.

    ``_is_peak`` runs the same flank check on the local-median residual, which
    follows a broad smooth haze and turns its edge into a narrow spike.  Here
    the baseline is the far background (±``window``), so a real 1-2px line is
    back to background within a few pixels while a colour cast is not.
    """
    lo, hi = max(0, x - window), min(column.size, x + window + 1)
    if hi - lo < 3:
        return 0.0
    seg = column[lo:hi].astype(np.float64)
    edge = max(4, window // 5)
    base = float(np.median(np.concatenate((seg[:edge], seg[-edge:]))))
    dev = seg - base
    k = x - lo
    if k - _FLANK < 0 or k + _FLANK >= dev.size:
        return 0.0
    peak = abs(dev[k])
    if peak <= 0:
        return 0.0
    return max(abs(dev[k - _FLANK]), abs(dev[k + _FLANK])) / peak


def _track_channel(excess, luma, min_dev, min_span, max_slope, max_width,
                   max_step, seg_rows, link, is_cancelled=None,
                   min_strength=0.0, step_level=12.0,
                   max_step_bad_ratio=1.0):
    height, width = excess.shape
    tracks = []
    thr = max(2.0, 0.5 * min_dev)
    for y0 in range(0, height, seg_rows):
        if is_cancelled is not None and is_cancelled():
            return tracks
        y1 = min(height, y0 + seg_rows)
        yc = 0.5 * (y0 + y1)
        column = excess[y0:y1].mean(axis=0)
        padded = np.pad(column, _BASELINE_WINDOW // 2, mode="edge")
        window = np.lib.stride_tricks.sliding_window_view(
            padded, _BASELINE_WINDOW)
        dev = column - np.median(window, axis=1)
        candidates = [x for x in range(_FLANK, width - _FLANK)
                      if _is_peak(dev, x, thr)]
        candidates.sort(key=lambda x: -abs(dev[x]))
        used = set()
        for x in candidates:
            if any(abs(x - u) < 5 for u in used):
                continue
            sign = np.sign(dev[x])
            best = None
            best_distance = 1e9
            for track in tracks:
                if track["sign"] != sign:
                    continue
                predicted = track["x"] + track["slope"] * seg_rows
                distance = abs(predicted - x)
                if distance < link and distance < best_distance:
                    best = track
                    best_distance = distance
            if best is not None:
                best["pts"].append((yc, x, float(dev[x])))
                best["x"] = x
                if len(best["pts"]) >= 6:
                    recent = best["pts"][-12:]
                    ys = np.array([p[0] for p in recent])
                    xs = np.array([p[1] for p in recent])
                    best["slope"] = float(np.polyfit(ys, xs, 1)[0])
                used.add(x)
            else:
                tracks.append({"pts": [(yc, x, float(dev[x]))],
                               "x": x, "slope": 0.0, "sign": sign})
                used.add(x)

    out = []
    for track in tracks:
        points = track["pts"]
        ys = np.array([p[0] for p in points])
        strengths = np.array([abs(p[2]) for p in points])
        if max(ys) - min(ys) < min_span or len(points) < 5:
            continue
        strength = float(np.median(strengths))
        if strength < min_dev or strength < min_strength:
            continue
        slope, intercept = np.polyfit(ys, [p[1] for p in points], 1)
        if abs(slope) > max_slope:
            continue
        mid_x = intercept + slope * height / 2.0
        if not (0.03 * width < mid_x < 0.97 * width):
            continue
        mid_y = int(np.median(ys))
        seg = excess[max(0, mid_y - seg_rows // 2):min(height, mid_y + seg_rows // 2)]
        column = seg.mean(axis=0)
        padded = np.pad(column, _BASELINE_WINDOW // 2, mode="edge")
        window = np.lib.stride_tricks.sliding_window_view(
            padded, _BASELINE_WINDOW)
        dev = column - np.median(window, axis=1)
        peak_x = int(np.clip(round(intercept + slope * mid_y), 0, width - 1))
        stripe_width = _peak_width(dev, peak_x, thr)
        if stripe_width > max_width:
            continue  # a broad plateau is a step/edge, not a thin stripe
        sampled = points[::max(1, len(points) // 8)][:8]
        quiet = []
        for (yc, x, _dev) in sampled:
            ry0 = max(0, int(yc) - seg_rows // 2)
            ry1 = min(height, int(yc) + seg_rows // 2)
            quiet.append(_raw_flank_ratio(excess[ry0:ry1].mean(axis=0), x))
        if np.median(quiet) > _RAW_FLANK_RATIO:
            continue  # a smooth colour haze, not a thin stripe
        # A photo/border junction is a large luminance step.  Real faint
        # stripes sit on a locally flat background, so a wide-flank step
        # above 25 levels means the "line" is an edge fringe: do not repair.
        lcol = luma[max(0, mid_y - seg_rows // 2):min(height, mid_y + seg_rows // 2)].mean(axis=0)
        lx0, lx1 = max(0, peak_x - 40), max(0, peak_x - 12)
        rx0, rx1 = min(width, peak_x + 13), min(width, peak_x + 41)
        if lx1 > lx0 and rx1 > rx0:
            step = abs(float(lcol[lx0:lx1].mean()) - float(lcol[rx0:rx1].mean()))
            if step > max_step:
                continue
        # Content check along the whole span: a scanner stripe runs on a
        # locally calm background, while water streaks and photo edges keep
        # producing large left/right steps wherever they cross structure.
        bad = measured = 0
        for (yc, x, _dev) in points:
            ry0 = max(0, int(yc) - seg_rows // 2)
            ry1 = min(height, int(yc) + seg_rows // 2)
            sx0, sx1 = max(0, x - 40), max(0, x - 12)
            tx0, tx1 = min(width, x + 13), min(width, x + 41)
            if sx1 <= sx0 or tx1 <= tx0:
                continue
            row = luma[ry0:ry1]
            row_step = abs(float(row[:, sx0:sx1].mean())
                           - float(row[:, tx0:tx1].mean()))
            measured += 1
            if row_step > step_level:
                bad += 1
        if measured and bad / measured > max_step_bad_ratio:
            continue
        out.append(TiltedStripe(
            slope=float(slope), intercept=float(intercept),
            y0=int(ys.min()), y1=int(ys.max()),
            width=stripe_width,
            strength=strength,
            channel="",
        ))
    return out


def _dedupe(stripes, width):
    stripes.sort(key=lambda s: -s.strength)
    kept = []
    for stripe in stripes:
        duplicate = any(
            abs(stripe.slope - other.slope) < 0.0025
            and abs(stripe.intercept - other.intercept) < max(12, 0.004 * width)
            and not (stripe.y1 < other.y0 or other.y1 < stripe.y0)
            for other in kept
        )
        if not duplicate:
            kept.append(stripe)
    return kept


def detect_tilted_stripes(img, *, min_dev=4.5, min_span=None,
                          min_span_ratio=0.15, max_slope=0.03,
                          max_width=40, max_step=25.0,
                          min_strength=7.5, step_level=12.0,
                          max_step_bad_ratio=0.4,
                          seg_rows=_SEG_ROWS,
                          max_tracks=24, is_cancelled=None):
    """Find faint coloured stripes that drift across columns.

    ``min_dev`` is in 8-bit levels; ``min_span`` defaults to
    ``max(600, min_span_ratio * image_height)``.  ``max_slope`` is in pixels
    per row, so the default 0.03 accepts lines tilted up to about 1.7 degrees.
    ``seg_rows`` is the height of the row segments whose column statistics are
    compared: a short segment keeps a tilted line narrow, while a long one
    averages it away.  ``max_width`` and ``max_step`` reject broad plateaus and
    photo/border luminance steps: a real stripe is narrower and sits on a
    locally flat background.  ``min_strength`` requires a clearly visible line
    instead of a marginal chroma ripple; ``max_step_bad_ratio`` additionally
    rejects a track when more than that fraction of its span shows a
    left/right step above ``step_level`` (water streaks, fabric and other
    busy content).
    Repairing is destructive on textured content, so these gates are
    deliberately strict: a missed faint line is preferable to eaten detail.
    Raise ``max_step`` only when repairing a line that genuinely crosses a
    hard content edge.
    """
    if img.ndim != 3 or img.shape[2] < 3:
        return []
    bgr8, _ = dust.to_bgr8(img)
    height, width = bgr8.shape[:2]
    luma = bgr8.astype(np.float32).mean(axis=2)
    if min_span is None:
        min_span = max(600, int(min_span_ratio * height))
    found = []
    for channel in _CHANNEL_INDEX:
        if is_cancelled is not None and is_cancelled():
            break
        excess = _excess(bgr8, channel)
        for stripe in _track_channel(
                excess, luma, min_dev, min_span, max_slope,
                max_width, max_step, seg_rows, _LINK_PX, is_cancelled,
                min_strength=min_strength, step_level=step_level,
                max_step_bad_ratio=max_step_bad_ratio):
            stripe.channel = channel
            found.append(stripe)
    return _dedupe(found, width)[:max_tracks]


def repair_tilted_stripes(img, stripes, *, band_halfwidth=None,
                          chunk_rows=512, is_cancelled=None,
                          return_mask=False):
    """Repair tracked stripes in place with ``dust.repair_stripes``.

    Each stripe is processed in row chunks with a narrow mask following its
    trajectory, so the repair corridor stays local and the row-evidence
    checks in ``repair_stripes`` remain effective.  ``band_halfwidth=None``
    derives the band from the detected stripe width; the repair is further
    clipped to the hinted band and takes its anchors one pixel outside it,
    so patterned content next to a real line is not flattened.
    """
    height, width = img.shape[:2]
    union = np.zeros((height, width), np.uint8) if return_mask else None
    for stripe in stripes:
        half = band_halfwidth
        if half is None:
            half = max(2, int(stripe.width) // 2 + 1)
        y0 = max(0, int(stripe.y0) - chunk_rows // 2)
        y1 = min(height, int(stripe.y1) + chunk_rows // 2)
        for start in range(y0, y1, chunk_rows):
            if is_cancelled is not None and is_cancelled():
                return (img, union) if return_mask else img
            end = min(y1, start + chunk_rows)
            mask = np.zeros((end - start, width), np.uint8)
            for y in range(start, end):
                x = int(round(stripe.slope * y + stripe.intercept))
                mask[y - start,
                     max(0, x - half):min(width, x + half + 1)] = 1
            if return_mask:
                union[start:end] |= mask
            dust.repair_stripes(
                img[start:end], mask, is_cancelled=is_cancelled,
                anchor_gap=0, anchor_width=1, narrow_mode=True)
    return (img, union) if return_mask else img
