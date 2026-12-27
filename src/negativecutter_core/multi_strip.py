"""Multi-strip (multi-row) detection for 120 roll film.

Ported from the FilmScan multi-strip approach (``filmscan.core.frames.multi``):
partition the film region into parallel strip bands separated by flat seams,
deskew each band independently, score gaps as cross-strip uniformity times
local level deviation, snap them to the physical pitch grid (restoring gaps
swallowed by bright or dark exposures), and locate one shared long-edge pair
per band. Frame corners are mapped back through each band's own deskew and
transpose into full-image coordinates.

Only layouts with 2..4 equal-width bands, each yielding at least two frames,
are accepted; ``detect_multi_strip_120`` returns ``None`` otherwise so the
caller can fall back to the single-strip 120 pipeline unchanged.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from negativecutter_core.formats import FILM_FORMATS, format_family


@dataclass(frozen=True)
class StripGeometry:
    code: str
    strip_mm: float
    image_height_mm: float
    frame_width_mm: float
    gap_mm: float

    @property
    def aspect(self) -> float:
        return self.frame_width_mm / self.image_height_mm

    @property
    def symmetric_aspect(self) -> float:
        return max(self.aspect, 1.0 / self.aspect)


GEOMETRIES_120 = {
    "645": StripGeometry("645", 61.5, 56.0, 41.5, 2.0),
    "6x6": StripGeometry("6x6", 61.5, 56.0, 56.0, 2.0),
    "6x7": StripGeometry("6x7", 61.5, 56.0, 70.0, 2.0),
    "6x8": StripGeometry("6x8", 61.5, 56.0, 76.0, 2.0),
    "6x9": StripGeometry("6x9", 61.5, 56.0, 84.0, 2.0),
}

WORK_LONG_SIDE = 2200
MIN_BANDS = 2
MAX_BANDS = 4
MIN_BAND_FRAMES = 2
ROTATION_TOLERANCE_DEG = 3.0
FRAME_INSET_RATIO = 0.003
CONFIDENCE_REVIEW_THRESHOLD = 0.55

_SEAM_COVERAGE = 0.5
_FILM_COVERAGE = 0.2
_FILM_MIN_SIDE = 16
_FILM_BOX_JOIN = 0.10
_FLAT_SEPARATOR = 0.35
_SEAM_DIP = 0.45
_SEAM_PROMINENCE = 2.0
_SEAM_PROMINENCE_SPAN = 0.10
_SPLIT_DOUBLE = 1.6
_SEPARATOR_WIDTH = 0.35
_SEPARATOR_GAP = 0.05
_BAND_TOLERANCE = 0.20

_IMAGE_BAND = 0.30
_GAP_MIN_FRACTION = 0.30
_GAP_MAX_FRACTION = 3.0
_GAP_SCORE = 0.45
_GAP_MERGE = 0.6
_GAP_RESTORE = 0.35
_GAP_WINDOW = 4.0
_GRID_TOLERANCE = 0.30
_WIDTH_MIN = 0.55
_WIDTH_MAX = 1.45
_END_TRIM_RATIO = 1.15
_ASPECT_TOLERANCE = 0.18
_ASPECT_RATIO_HINT_TOLERANCE = 0.12
_COV_POOL_FLOOR = 0.55
_COV_POOL_RATIO = 0.85


@dataclass
class _Band:
    box: tuple[int, int, int, int]
    work: np.ndarray
    profile: np.ndarray
    flatness: np.ndarray
    angle: float
    transposed: bool
    thickness: float
    base_level: float
    separation: float
    full_from_work: np.ndarray


@dataclass(frozen=True)
class _Gap:
    position: int
    width: int
    strength: float
    start: int
    stop: int


@dataclass(frozen=True)
class _Boundary:
    is_gap: bool
    start: float
    stop: float


def _moving_average_1d(values: np.ndarray, window: int) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    if window <= 1 or values.size < 2:
        return values.copy()
    size = min(window, values.size)
    kernel = np.ones(size, dtype=np.float64) / float(size)
    padded = np.pad(values, (size // 2, size - 1 - size // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _median_filter_1d(values: np.ndarray, window: int) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    if window <= 1 or values.size < window:
        return values.copy()
    before = window // 2
    padded = np.pad(values, (before, window - 1 - before), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, window)
    return np.median(windows, axis=1)


def _find_runs(mask: np.ndarray) -> list[tuple[int, int]]:
    mask = np.asarray(mask, dtype=bool)
    if mask.size == 0:
        return []
    padded = np.concatenate(([False], mask, [False])).astype(np.int8)
    steps = np.diff(padded)
    return [
        (int(a), int(b))
        for a, b in zip(np.flatnonzero(steps == 1), np.flatnonzero(steps == -1))
    ]


def _robust_line(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    if x.size < 4:
        return 0.0, float(np.median(y)) if y.size else 0.0
    slope, intercept = np.polyfit(x, y, 1)
    residual = y - (slope * x + intercept)
    centre = float(np.median(residual))
    mad = float(np.median(np.abs(residual - centre)))
    keep = np.abs(residual - centre) <= max(1.5, 3.0 * mad)
    if int(keep.sum()) >= 4:
        slope, intercept = np.polyfit(x[keep], y[keep], 1)
    return float(slope), float(intercept)


def _otsu_threshold(vals: np.ndarray) -> float:
    vals = np.asarray(vals, dtype=np.float64)
    vals = vals[np.isfinite(vals)]
    if vals.size == 0:
        return 0.0
    lo, hi = float(vals.min()), float(vals.max())
    if hi - lo < 1e-9:
        return lo
    hist, edges = np.histogram(vals, bins=128, range=(lo, hi))
    centres = (edges[:-1] + edges[1:]) * 0.5
    weight = hist.astype(np.float64)
    total_w = float(weight.sum())
    sum_b = float((weight * centres).sum())
    w0 = 0.0
    s0 = 0.0
    best = -1.0
    out = lo
    for i in range(len(hist)):
        w0 += weight[i]
        s0 += weight[i] * centres[i]
        w1 = total_w - w0
        if w0 <= 0 or w1 <= 0:
            continue
        m0 = s0 / w0
        m1 = (sum_b - s0) / w1
        var = w0 * w1 * (m0 - m1) ** 2
        if var > best:
            best = var
            out = float(centres[i])
    return out


def _film_mask(luma: np.ndarray) -> np.ndarray:
    border = np.concatenate((luma[0, :], luma[-1, :], luma[:, 0], luma[:, -1]))
    background = float(np.median(border))
    deviation = np.abs(luma - background)
    peak = float(np.percentile(deviation, 99.5))
    if peak < 0.03:
        return np.zeros(luma.shape, dtype=bool)
    stride = max(1, deviation.size // 200000)
    split = _otsu_threshold(deviation.reshape(-1)[::stride])
    threshold = min(max(0.55 * split, 0.02), 0.08 * peak)
    return deviation > threshold


def _measure_skew(mask: np.ndarray, box: tuple[int, int, int, int]) -> tuple[Optional[float], float]:
    x0, y0, x1, y1 = box
    bh, bw = y1 - y0, x1 - x0
    if bh <= 0 or bw <= 0:
        return None, 0.0
    h, w = mask.shape
    margin = max(4, round(0.3 * bh))
    row_start = max(0, y0 - margin)
    row_stop = min(h, y1 + margin)
    step = max(1, bw // 400)
    cols = np.arange(max(0, x0), min(w, x1), step)
    if cols.size < 8 or row_stop <= row_start:
        return None, float(bh)
    window = mask[row_start:row_stop][:, cols]
    present = window.any(axis=0)
    if int(present.sum()) < max(8, cols.size // 4):
        return None, float(bh)
    first = window.argmax(axis=0)
    last = window.shape[0] - 1 - window[::-1].argmax(axis=0)
    top = (row_start + first).astype(np.float64)
    bottom = (row_start + last).astype(np.float64)
    xs = cols.astype(np.float64)
    ts, _ti = _robust_line(xs[present], top[present])
    bs, _bi = _robust_line(xs[present], bottom[present])
    slope = 0.5 * (ts + bs)
    angle = math.degrees(math.atan(slope))
    vertical = float(np.median(bottom[present] - top[present]))
    thickness = max(1.0, vertical * math.cos(math.radians(angle)))
    return angle, thickness


def _film_box(mask: np.ndarray, region: tuple[int, int, int, int]) -> Optional[tuple[int, int, int, int]]:
    x0, y0, x1, y1 = region
    window = mask[y0:y1, x0:x1]
    if window.size == 0 or not bool(window.any()):
        return None

    def extent(profile: np.ndarray) -> Optional[tuple[int, int]]:
        runs = [
            r for r in _find_runs(profile >= _FILM_COVERAGE)
            if r[1] - r[0] >= _FILM_MIN_SIDE
        ]
        if not runs:
            return None
        allowance = max(_FILM_MIN_SIDE, round(_FILM_BOX_JOIN * profile.size))
        merged: list[list[int]] = []
        for s, e in runs:
            if merged and s - merged[-1][1] <= allowance:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        max_len = max(r[1] - r[0] for r in merged)
        major = [r for r in merged if (r[1] - r[0]) >= 0.5 * max_len]
        return min(r[0] for r in major), max(r[1] for r in major)

    cols = extent(window.mean(axis=0))
    rows = extent(window.mean(axis=1))
    if cols is None or rows is None:
        return None
    return (x0 + cols[0], y0 + rows[0], x0 + cols[1], y0 + rows[1])


def _equal_width_group(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    kept: list[tuple[int, int]] = []
    best_mass = 0
    for width in {b - a for a, b in spans}:
        grp = [(a, b) for a, b in spans if abs((b - a) - width) <= _BAND_TOLERANCE * width]
        mass = sum(b - a for a, b in grp)
        if mass > best_mass:
            best_mass, kept = mass, grp
    return kept


def _rescued_seams(
    structure: np.ndarray,
    level: float,
    flat_seams: list[tuple[int, int]],
    narrow: int,
    join: int,
    across: int,
) -> list[tuple[int, int]]:
    edges = [0, *(round((s + e) / 2.0) for s, e in flat_seams), across]
    spans = [(a, b) for a, b in itertools.pairwise(edges) if b - a >= _FILM_MIN_SIDE]
    if len(_equal_width_group(spans)) >= 2:
        return flat_seams
    internal = list(flat_seams)
    known = {round((s + e) / 2.0) for s, e in flat_seams}
    centres = sorted(known)
    span = max(2, round(_SEAM_PROMINENCE_SPAN * across))
    dip_limit = _SEAM_DIP * level
    for i in range(span, across - span):
        v = float(structure[i])
        if v > dip_limit or i in known:
            continue
        if any(abs(i - c) <= join for c in centres):
            continue
        left = float(np.max(structure[i - span:i + 1]))
        right = float(np.max(structure[i:i + span + 1]))
        if min(left, right) >= _SEAM_PROMINENCE * v:
            internal.append((i, i + 1))
            known.add(i)
            centres.append(i)
            centres.sort()
    internal.sort()
    return internal


def _bands_along(
    luma: np.ndarray,
    mask: np.ndarray,
    region: tuple[int, int, int, int],
    across_x: bool,
) -> tuple[list[tuple[int, int, int, int]], int]:
    x0, y0, x1, y1 = region
    w = luma[y0:y1, x0:x1]
    f = mask[y0:y1, x0:x1]
    if across_x:
        window, film = w, f
    else:
        window, film = np.ascontiguousarray(w.T), np.ascontiguousarray(f.T)
    along, across = window.shape
    if along < 2 * _FILM_MIN_SIDE or across < 2 * _FILM_MIN_SIDE:
        return [], 0
    structure = np.asarray(window.std(axis=0), dtype=np.float64)
    coverage = np.asarray(film.mean(axis=0), dtype=np.float64)
    level = float(np.median(structure))
    if level <= 1e-6:
        return [], 0
    limit = _FLAT_SEPARATOR * level
    narrow = max(4, round(_SEPARATOR_WIDTH * across))
    join = max(2, round(_SEPARATOR_GAP * across))
    merged: list[list[int]] = []
    for s, e in _find_runs(structure <= limit):
        if merged and s - merged[-1][1] <= join:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    flat_seams = [
        (s, e) for s, e in merged
        if (e - s) <= narrow and s > join and e < across - join
    ]
    internal = _rescued_seams(structure, level, flat_seams, narrow, join, across)
    seams = sum(
        1 for s, e in internal if float(np.min(coverage[s:e])) <= _SEAM_COVERAGE
    )
    edges = [0, *(round((s + e) / 2.0) for s, e in internal), across]
    spans = [(a, b) for a, b in itertools.pairwise(edges) if b - a >= _FILM_MIN_SIDE]
    if len(spans) < 2:
        return [], seams
    kept = _equal_width_group(spans)
    if len(kept) < 2:
        widths = sorted(b - a for a, b in spans)
        medw = widths[len(widths) // 2]
        if len(spans) >= 2 and medw > 0 and widths[-1] >= _SPLIT_DOUBLE * medw:
            split: list[tuple[int, int]] = []
            for a, b in spans:
                if b - a >= _SPLIT_DOUBLE * medw:
                    m = (a + b) // 2
                    split.extend([(a, m), (m, b)])
                else:
                    split.append((a, b))
            kept = [
                (a, b) for a, b in split
                if abs((b - a) - medw) <= _BAND_TOLERANCE * medw
            ]
    if len(kept) < MIN_BANDS or len(kept) > MAX_BANDS:
        return [], seams
    boxes: list[tuple[int, int, int, int]] = []
    for s, e in kept:
        if across_x:
            boxes.append((x0 + s, y0, x0 + e, y1))
        else:
            boxes.append((x0, y0 + s, x1, y0 + e))
    return boxes, seams


def _analyse_band(luma: np.ndarray, mask: np.ndarray, box: tuple[int, int, int, int]) -> Optional[_Band]:
    x0, y0, x1, y1 = box
    window = luma[y0:y1, x0:x1]
    film = mask[y0:y1, x0:x1]
    if window.size == 0 or window.shape[0] < _FILM_MIN_SIDE or window.shape[1] < _FILM_MIN_SIDE:
        return None
    transposed = (y1 - y0) > (x1 - x0)
    if transposed:
        window = np.ascontiguousarray(window.T)
        film = np.ascontiguousarray(film.T)
    working = (0, 0, window.shape[1], window.shape[0])
    angle, thickness = _measure_skew(film, working)
    if angle is None:
        angle = 0.0
    if thickness < _FILM_MIN_SIDE or abs(angle) > ROTATION_TOLERANCE_DEG:
        return None

    h, w = window.shape
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    m_cv = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
    if abs(angle) > 0.05:
        work = cv2.warpAffine(
            window.astype(np.float32), m_cv, (w, h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        ).astype(np.float64)
    else:
        work = window
        m_cv = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)

    centre = work.shape[0] / 2.0
    half = max(4, round(_IMAGE_BAND * thickness))
    top = int(max(0, min(work.shape[0] - 2, round(centre - half))))
    bottom = int(max(top + 2, min(work.shape[0], round(centre + half))))
    band_img = work[top:bottom]
    profile = np.asarray(band_img.mean(axis=0), dtype=np.float64)
    flatness = np.asarray(band_img.std(axis=0), dtype=np.float64)
    centre_level = float(np.median(profile))
    flat = flatness <= float(np.percentile(flatness, 5.0))
    base_level = (
        float(np.median(profile[flat]))
        if int(flat.sum()) >= 2
        else float(np.percentile(profile, 5.0))
    )
    m_to_full = np.array([
        [0.0, 1.0, float(x0)] if transposed else [1.0, 0.0, float(x0)],
        [1.0, 0.0, float(y0)] if transposed else [0.0, 1.0, float(y0)],
    ], dtype=np.float64)
    homogeneous = np.vstack([m_cv, [0.0, 0.0, 1.0]])
    full_from_work = (m_to_full @ np.linalg.inv(homogeneous))[:2]
    return _Band(
        box=box,
        work=np.ascontiguousarray(work),
        profile=profile,
        flatness=flatness,
        angle=float(angle),
        transposed=transposed,
        thickness=float(thickness),
        base_level=base_level,
        separation=max(abs(centre_level - base_level), 0.02),
        full_from_work=full_from_work,
    )


def _gap_score(profile: np.ndarray, flatness: np.ndarray, expected_gap: float) -> tuple[np.ndarray, np.ndarray]:
    smooth = max(3, round(0.3 * expected_gap))
    level = _moving_average_1d(profile, smooth)
    flat = _moving_average_1d(flatness, smooth)
    window = max(5, round(_GAP_WINDOW * expected_gap))
    local = _median_filter_1d(level, window)
    spread = max(float(np.percentile(level, 75.0) - np.percentile(level, 25.0)), 0.02)
    dip = np.clip(np.abs(level - local) / (0.5 * spread), 0.0, 1.0)
    flat_limit = max(float(np.percentile(flat, 90.0)), 1e-6)
    uniformity = 1.0 - np.clip(flat / flat_limit, 0.0, 1.0)
    return (dip * uniformity).astype(np.float64), uniformity.astype(np.float64)


def _gap_candidates(score: np.ndarray, expected_gap: float, expected_width: float) -> list[_Gap]:
    minimum = max(2, round(_GAP_MIN_FRACTION * expected_gap))
    maximum = max(minimum + 1, round(_GAP_MAX_FRACTION * expected_gap))
    found: list[_Gap] = []
    for s, e in _find_runs(score >= _GAP_SCORE):
        w = e - s
        if w < minimum or w > maximum:
            continue
        seg = score[s:e]
        found.append(_Gap(s + int(np.argmax(seg)), w, float(np.max(seg)), s, e))
    end_margin = 0.5 * expected_width
    found = [
        g for g in found
        if g.start >= end_margin and (score.size - g.stop) >= end_margin
    ]
    merged: list[_Gap] = []
    for g in sorted(found, key=lambda item: item.position):
        if merged and g.position - merged[-1].position <= _GAP_MERGE * expected_gap:
            if g.strength > merged[-1].strength:
                merged[-1] = g
            continue
        merged.append(g)
    return merged


def _estimate_pitch(positions: list[float]) -> Optional[float]:
    if len(positions) < 2:
        return None
    ordered = sorted(positions)
    diffs = [b - a for a, b in itertools.pairwise(ordered) if b - a >= 2.0]
    if not diffs:
        return None
    steps: list[float] = []
    for i, d in enumerate(diffs):
        others = diffs[:i] + diffs[i + 1:]
        ref = float(np.median(others)) if others else float(np.median(diffs))
        mult = round(d / ref) if ref > 0 else 1
        if 2 <= mult <= 6 and abs(d - mult * ref) <= 0.20 * ref:
            steps.append(d / mult)
        else:
            steps.append(d)
    return float(np.median(steps))


def _fit_pitch_group(gaps: list[_Gap], predicted_pitch: float) -> tuple[Optional[float], list[_Gap]]:
    if len(gaps) <= 2 or predicted_pitch <= 0:
        pitch = _estimate_pitch([g.position for g in gaps]) if len(gaps) >= 2 else None
        return pitch, list(gaps)
    lo = 0.45 * predicted_pitch
    hi = 1.6 * predicted_pitch
    pitch_candidates = {float(predicted_pitch)}
    positions = [g.position for g in gaps]
    for i, a in enumerate(positions):
        for b in positions[i + 1:i + 5]:
            d = abs(b - a)
            for cand in (d, d * 0.5):
                if lo <= cand <= hi:
                    pitch_candidates.add(float(cand))

    best_key = None
    best_group: list[_Gap] = []
    best_pitch: Optional[float] = None
    for p in sorted(pitch_candidates):
        tol = 0.12 * p
        for centre in gaps:
            group = []
            for g in gaps:
                delta = (g.position - centre.position) % p
                dist = min(delta, p - delta)
                if dist <= tol:
                    group.append(g)
            if len(group) < 2:
                continue
            group.sort(key=lambda item: item.position)
            phase_errs = []
            for g in group:
                delta = (g.position - group[0].position) % p
                dist = min(delta, p - delta)
                phase_errs.append(dist)
            mean_err = float(np.mean(phase_errs))
            key = (len(group), -round(mean_err, 2), -round(abs(p / predicted_pitch - 1.0), 4))
            if best_key is None or key > best_key:
                best_key = key
                best_group = group
                best_pitch = p
    if not best_group:
        pitch = _estimate_pitch(positions)
        return pitch, list(gaps)
    refined_pitch = _estimate_pitch([g.position for g in best_group]) or best_pitch
    return refined_pitch, best_group


def _on_grid(gaps: list[_Gap], pitch: Optional[float]) -> list[_Gap]:
    if pitch is None or pitch < 2.0 or len(gaps) <= 2:
        return list(gaps)
    tol = _GRID_TOLERANCE * pitch
    best: list[_Gap] = []
    for centre in gaps:
        grp = [
            g for g in gaps
            if min(
                (g.position - centre.position) % pitch,
                pitch - (g.position - centre.position) % pitch,
            ) <= tol
        ]
        if len(grp) > len(best):
            best = grp
    return sorted(best, key=lambda g: g.position)


def _snap_gap_at(
    score: np.ndarray,
    uniformity: np.ndarray,
    pos: float,
    search_r: int,
    expected_gap: float,
    min_ev: float,
    max_plateau_width: Optional[float] = None,
) -> Optional[_Gap]:
    n = score.size
    w0 = max(0, int(round(pos)) - search_r)
    w1 = min(n, int(round(pos)) + search_r + 1)
    if w1 - w0 < 3:
        return None
    sseg = score[w0:w1]
    useg = uniformity[w0:w1]
    ev_u = float(np.max(useg)) if useg.size else 0.0
    ev_s = float(np.max(sseg)) if sseg.size else 0.0
    if max(ev_u, ev_s) < min_ev:
        return None
    comb = np.maximum(sseg, useg)
    best_i = int(np.argmax(comb))
    peak_v = float(comb[best_i])

    if float(useg[best_i]) >= float(sseg[best_i]):
        thresh = max(0.5, 0.8 * float(useg[best_i]))
        pmask = useg >= thresh
    else:
        thresh = max(0.45, 0.7 * float(sseg[best_i]))
        pmask = sseg >= thresh
    runs = _find_runs(pmask)
    containing = None
    for rs, re_ in runs:
        if rs <= best_i < re_:
            containing = (w0 + rs, w0 + re_)
            break
    if containing is None:
        return None
    ps, pe = containing
    width_cap = max_plateau_width if max_plateau_width is not None else (3.2 * expected_gap)
    if pe - ps > width_cap:
        sruns = _find_runs(sseg >= 0.45)
        ok_s = None
        for rs, re_ in sruns:
            if rs <= best_i < re_ and (re_ - rs) <= width_cap:
                ok_s = (w0 + rs, w0 + re_)
                break
        if ok_s is None:
            return None
        ps, pe = ok_s
    return _Gap(int(round(0.5 * (ps + pe))), int(pe - ps), peak_v, int(ps), int(pe))


def _fill_grid(
    gaps: list[_Gap],
    pitch: Optional[float],
    score: np.ndarray,
    uniformity: np.ndarray,
    expected_gap: float,
    expected_width: float,
    predicted_pitch: float,
) -> list[_Gap]:
    length = int(score.size)
    eff_pitch = pitch if (pitch is not None and pitch >= 2.0) else predicted_pitch
    if eff_pitch is None or eff_pitch < 2.0 or not gaps:
        return list(gaps)
    origin = gaps[0].position
    keyed: dict[int, _Gap] = {}
    for g in gaps:
        k = int(round((g.position - origin) / eff_pitch))
        if k not in keyed or g.strength > keyed[k].strength:
            keyed[k] = g
    keys = sorted(keyed)
    if len(keys) >= 2:
        b_fit, _a_fit = np.polyfit(
            np.asarray(keys, dtype=np.float64),
            np.asarray([keyed[k].position for k in keys], dtype=np.float64),
            1,
        )
        if b_fit > 0:
            eff_pitch = float(b_fit)
    search_r = max(8, int(round(0.15 * eff_pitch)))
    max_plateau_width = max(3.2 * expected_gap, 0.12 * expected_width)

    filled_map: dict[int, _Gap] = {k: keyed[k] for k in keys}
    k_lo, k_hi = keys[0], keys[-1]
    for k in range(k_lo, k_hi + 1):
        if k in filled_map:
            continue
        smaller = [kk for kk in keys if kk < k]
        bigger = [kk for kk in keys if kk > k]
        if not smaller or not bigger:
            continue
        kl, ku = max(smaller), min(bigger)
        t = (k - kl) / (ku - kl)
        pos = keyed[kl].position + (keyed[ku].position - keyed[kl].position) * t
        g = _snap_gap_at(score, uniformity, pos, search_r, expected_gap, _GAP_RESTORE, max_plateau_width)
        if g is not None:
            filled_map[k] = g

    cur_min_k = min(filled_map)
    cur_max_k = max(filled_map)
    max_steps = int(length / eff_pitch) + 2
    for _step in range(1, max_steps + 1):
        pos = filled_map[cur_min_k].position - eff_pitch
        if pos - 0.5 * expected_width < 0.0:
            break
        g = _snap_gap_at(score, uniformity, pos, search_r, expected_gap, 0.45, max_plateau_width)
        if g is None or g.start < 0.25 * expected_width:
            break
        eff_pitch = abs(filled_map[cur_min_k].position - g.position)
        filled_map[cur_min_k - 1] = g
        cur_min_k -= 1
    for _step in range(1, max_steps + 1):
        pos = filled_map[cur_max_k].position + eff_pitch
        if pos + 0.5 * expected_width > length:
            break
        g = _snap_gap_at(score, uniformity, pos, search_r, expected_gap, 0.45, max_plateau_width)
        if g is None or (length - g.stop) < 0.25 * expected_width:
            break
        eff_pitch = abs(g.position - filled_map[cur_max_k].position)
        filled_map[cur_max_k + 1] = g
        cur_max_k += 1

    out = [filled_map[k] for k in sorted(filled_map)]
    merged: list[_Gap] = []
    for g in out:
        if merged and g.position - merged[-1].position < 0.5 * expected_gap:
            if g.strength > merged[-1].strength:
                merged[-1] = g
            continue
        merged.append(g)
    return merged


def _refine_edge_1d(profile: np.ndarray, position: float, window: int) -> tuple[float, float]:
    lo = max(0, int(round(position)) - window)
    hi = min(profile.size - 1, int(round(position)) + window)
    if hi <= lo:
        return float(position), 0.0
    seg = np.abs(np.diff(profile[lo:hi + 1]))
    if seg.size == 0:
        return float(position), 0.0
    idx = int(np.argmax(seg))
    return float(lo + idx + 0.5), float(seg[idx])


def _image_band_rows(work: np.ndarray) -> Optional[tuple[float, float]]:
    """Locate the picture-area row span of a deskewed band.

    The film mask excludes bright unexposed 120 rebate and band boxes reach the
    seam midpoints, so neither the band box centre nor its full height is the
    picture area. Picture rows vary across columns while rebate rows stay flat.
    """
    w = work.shape[1]
    if w < 16:
        return None
    rstd = work[:, int(w * 0.1):int(w * 0.9)].std(axis=1)
    rstd = _moving_average_1d(rstd, max(3, round(work.shape[0] * 0.02)) | 1)
    threshold = max(0.01, float(np.percentile(rstd, 85)) * 0.35)
    runs = _find_runs(rstd > threshold)
    if not runs:
        return None
    merge_gap = max(2, round(work.shape[0] * 0.04))
    merged: list[tuple[int, int]] = []
    for a, b in runs:
        if merged and a - merged[-1][1] <= merge_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    best = max(merged, key=lambda r: r[1] - r[0])
    return float(best[0]), float(best[1])


def _locate_long_edges(
    work: np.ndarray,
    intervals: list[tuple[float, float]],
    prior: tuple[float, float],
    target: float,
) -> tuple[float, float]:
    size = work.shape[0]
    if target <= 0 or target > size:
        return prior[0], prior[1]
    centre = 0.5 * (prior[0] + prior[1])
    predicted = (centre - target / 2.0, centre + target / 2.0)
    search = max(6, int(target * 0.10))
    pairs = []
    for s, e in intervals:
        l, r = max(0, round(s)), min(work.shape[1], round(e))
        if r - l < 4:
            continue
        prof = work[:, l:r].mean(axis=1)
        near, _ns = _refine_edge_1d(prof, predicted[0], search)
        far, _fs = _refine_edge_1d(prof, predicted[1], search)
        if far - near >= 0.5 * (prior[1] - prior[0]):
            pairs.append((near, far))
    if len(pairs) >= 2:
        mid = 0.5 * (
            float(np.median([p[0] for p in pairs]))
            + float(np.median([p[1] for p in pairs]))
        )
        mid = min(max(mid, target / 2.0 + 1.0), size - target / 2.0 - 1.0)
        return mid - target / 2.0, mid + target / 2.0
    return predicted


def _step_across(profile: np.ndarray, position: float, band: int) -> float:
    i = round(position)
    inner = profile[i:i + band]
    outer = profile[max(0, i - band):i]
    if inner.size < 1 or outer.size < 1:
        return 0.0
    return abs(float(inner.mean()) - float(outer.mean()))


def _band_frames_for_geometry(
    band: _Band,
    geom: StripGeometry,
    pitch_hint: Optional[float] = None,
) -> tuple[list[tuple[np.ndarray, float, float]], Optional[float]]:
    """Return ((quad corners in work coords, confidence, raw_span) list, measured pitch)."""
    scale = band.thickness / geom.strip_mm
    expected_gap = max(1.0, geom.gap_mm * scale)
    score, uniformity = _gap_score(band.profile, band.flatness, expected_gap)
    expected_width = geom.frame_width_mm * scale
    gaps = _gap_candidates(score, expected_gap, expected_width)
    predicted_pitch = (geom.frame_width_mm + geom.gap_mm) * scale
    pitch, gaps = _fit_pitch_group(gaps, predicted_pitch)
    if pitch_hint is not None and pitch_hint > 2.0:
        pitch = float(pitch_hint)
    if pitch is not None:
        pitched = pitch / (geom.frame_width_mm + geom.gap_mm)
        if pitched > 0 and 0.7 <= pitched / scale <= 1.4:
            scale = 0.5 * (scale + pitched)
            expected_gap = max(1.0, geom.gap_mm * scale)
            expected_width = geom.frame_width_mm * scale
            score, uniformity = _gap_score(band.profile, band.flatness, expected_gap)
            gaps = _gap_candidates(score, expected_gap, expected_width)
            pitch, gaps = _fit_pitch_group(gaps, pitch)
    if not gaps:
        return [], pitch

    image_height = geom.image_height_mm * scale
    predicted = pitch_hint if (pitch_hint is not None and pitch_hint > 0) else (geom.frame_width_mm + geom.gap_mm) * scale
    if pitch is not None and predicted > 0:
        multiple = round(pitch / predicted)
        if 2 <= multiple <= 6 and abs(pitch - multiple * predicted) <= 0.15 * predicted:
            pitch = pitch / multiple
    length = score.size
    grid_gaps = _on_grid(gaps, pitch) if pitch is not None else list(gaps)
    gap_positions = _fill_grid(
        grid_gaps, pitch, score, uniformity, expected_gap,
        expected_width=expected_width, predicted_pitch=predicted,
    )
    bnds = (
        [_Boundary(False, 0.0, 0.0)]
        + [_Boundary(True, float(g.start), float(g.stop)) for g in gap_positions]
        + [_Boundary(False, float(length), float(length))]
    )

    spans: list[tuple[float, float, float, float]] = []
    for left, right in itertools.pairwise(bnds):
        start = left.stop if left.is_gap else 0.0
        stop = right.start if right.is_gap else float(length)
        raw_span_for_fit = min(float(length), stop) - max(0.0, start)
        if not left.is_gap and stop - start > _END_TRIM_RATIO * expected_width:
            start = stop - expected_width
        if not right.is_gap and stop - start > _END_TRIM_RATIO * expected_width:
            stop = start + expected_width
        start = max(0.0, start)
        stop = min(float(length), stop)
        span = stop - start
        if span < _WIDTH_MIN * expected_width or span > _WIDTH_MAX * expected_width:
            continue
        cs, ce = max(0, round(start)), min(length, round(stop))
        if ce - cs < 4:
            continue
        boundary = min(
            float(score[cs]) if left.is_gap else 1.0,
            float(score[max(0, ce - 1)]) if right.is_gap else 1.0,
        )
        spans.append((float(cs), float(ce), boundary, raw_span_for_fit))
    if not spans:
        return [], pitch

    ib_rows = _image_band_rows(band.work)
    if ib_rows is not None and ib_rows[1] - ib_rows[0] >= 4:
        prior = ib_rows
        image_height = ib_rows[1] - ib_rows[0]
    else:
        centre = band.work.shape[0] / 2.0
        prior = (centre - image_height / 2.0, centre + image_height / 2.0)
    near, far = _locate_long_edges(band.work, [(s, e) for s, e, *_ in spans], prior, image_height)
    ref = max(band.separation, 1e-3)
    step_band = max(2, round(0.01 * max(far - near, 4.0)))
    out: list[tuple[np.ndarray, float, float]] = []
    for xl, xr, boundary, raw_span_for_fit in spans:
        ix = FRAME_INSET_RATIO * (xr - xl)
        iy = FRAME_INSET_RATIO * (far - near)
        xl2, xr2 = xl + ix, xr - ix
        yt, yb = near + iy, far - iy
        if xr2 - xl2 < 4 or yb - yt < 4:
            continue
        ratio = (xr2 - xl2) / max(1.0, yb - yt)
        dev = abs(ratio - geom.aspect) / geom.aspect
        if dev > _ASPECT_TOLERANCE:
            continue
        rows = band.work[:, max(0, round(xl2)):min(length, round(xr2))]
        rp = rows.mean(axis=1)
        edge_score = min(1.0, float(np.mean([
            _step_across(rp, yt, step_band) / (0.5 * ref),
            _step_across(rp, yb, step_band) / (0.5 * ref),
            boundary,
        ])))
        sep_score = min(1.0, band.separation / 0.12)
        asp_score = max(0.0, 1.0 - dev / _ASPECT_TOLERANCE)
        conf = float(np.clip(0.45 * sep_score + 0.35 * asp_score + 0.20 * edge_score, 0.0, 1.0))
        pts_w = np.array([
            [xl2, yt], [xr2, yt], [xr2, yb], [xl2, yb],
        ], dtype=np.float64)
        homogeneous = np.hstack([pts_w, np.ones((4, 1))])
        pts_full = (band.full_from_work @ homogeneous.T).T
        out.append((pts_full, conf, float(raw_span_for_fit)))
    return out, pitch


def _candidate_geometries(film_format: Optional[str], aspect_ratio: Optional[float]) -> list[StripGeometry]:
    if film_format in GEOMETRIES_120:
        return [GEOMETRIES_120[film_format]]
    candidates = list(GEOMETRIES_120.values())
    if aspect_ratio and aspect_ratio > 0:
        filtered = [
            g for g in candidates
            if abs(g.symmetric_aspect / aspect_ratio - 1.0) <= _ASPECT_RATIO_HINT_TOLERANCE
        ]
        if filtered:
            return filtered
    return candidates


def detect_multi_strip_120(
    arr: np.ndarray,
    film_format: Optional[str] = None,
    aspect_ratio: Optional[float] = None,
    expected_frames: Optional[int] = None,
) -> Optional[dict]:
    """Detect 2..4 parallel 120 strips in ``arr`` or return ``None``.

    Coordinates in ``frames`` and ``sourceWidth``/``sourceHeight`` are in the
    input array's pixel space. Each frame also carries ``cropAngle`` (the LR
    crop angle of its own strip); the top-level ``cropAngle`` is the median
    across bands and ``isHorizontal`` describes the whole input image.
    """
    if arr is None or arr.ndim != 2:
        return None
    h0, w0 = arr.shape
    if min(h0, w0) < 120 or max(h0, w0) < 300:
        return None
    if format_family(film_format) not in (None, "120"):
        return None

    luma_raw = np.asarray(arr, dtype=np.float64) / 255.0
    scale_to_work = min(1.0, WORK_LONG_SIDE / max(h0, w0))
    if scale_to_work < 1.0:
        luma_w = cv2.resize(
            luma_raw.astype(np.float32),
            (round(w0 * scale_to_work), round(h0 * scale_to_work)),
            interpolation=cv2.INTER_AREA,
        ).astype(np.float64)
    else:
        luma_w = luma_raw
    h, w = luma_w.shape
    if min(h, w) < 4 * _FILM_MIN_SIDE:
        return None

    mask = _film_mask(luma_w)
    region = _film_box(mask, (0, 0, w, h)) or (0, 0, w, h)
    region = _film_box(mask, region) or region
    if min(region[2] - region[0], region[3] - region[1]) < 2 * _FILM_MIN_SIDE:
        return None

    variations = _candidate_geometries(film_format, aspect_ratio)
    axes = [True, False] if (region[2] - region[0]) <= (region[3] - region[1]) else [False, True]
    candidates: list[tuple[int, bool, list[tuple[int, int, int, int]]]] = []
    for across_x in axes:
        boxes, seams = _bands_along(luma_w, mask, region, across_x)
        if len(boxes) >= MIN_BANDS:
            candidates.append((seams, across_x, boxes))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)

    for _seams, across_x, boxes in candidates:
        bands = [b for bx in boxes if (b := _analyse_band(luma_w, mask, bx)) is not None]
        if len(bands) < MIN_BANDS:
            continue
        geom_results = []
        for geom in variations:
            band_runs = []
            for band in bands:
                frames, bpitch = _band_frames_for_geometry(band, geom)
                band_runs.append((band, frames, bpitch))

            # Cross-band pitch consensus: strips from the same preview share frame pitch;
            # a band that lost a gap to content tends to report fewer frames or a stretched pitch.
            ref_pitches = [
                bp for _b, fr, bp in band_runs
                if bp is not None and bp >= 2.0 and len(fr) >= MIN_BAND_FRAMES
            ]
            if len(ref_pitches) >= 1 and len(band_runs) >= MIN_BANDS:
                # Use the smallest well-represented pitch (missing gaps inflate pitch).
                ref_pitches_sorted = sorted(ref_pitches)
                ref_pitch = float(ref_pitches_sorted[len(ref_pitches_sorted) // 3])
                along_lengths = [b.box[3] - b.box[1] if across_x else b.box[2] - b.box[0] for b, _f, _p in band_runs]
                med_along = float(np.median(along_lengths))
                for idx, (band, frames, bp) in enumerate(band_runs):
                    along_b = along_lengths[idx]
                    pitch_off = bp is None or abs(bp / ref_pitch - 1.0) > 0.05
                    if abs(along_b / med_along - 1.0) <= 0.15 and pitch_off:
                        new_frames, _new_pitch = _band_frames_for_geometry(band, geom, pitch_hint=ref_pitch)
                        if len(new_frames) > len(frames):
                            band_runs[idx] = (band, new_frames, ref_pitch)

            candidate: list[tuple[int, np.ndarray, float]] = []
            qualifying = 0
            covered = 0.0
            width_error = 0.0
            measured = 0
            for index, (band, frames, _bp) in enumerate(band_runs):
                if len(frames) < MIN_BAND_FRAMES:
                    continue
                qualifying += 1
                along = float(band.box[3] - band.box[1] if across_x else band.box[2] - band.box[0])
                lengths = [raw_span for _pts, _conf, raw_span in frames]
                used = sum(lengths)
                covered += min(1.0, used / max(along, 1.0))
                expected = geom.frame_width_mm * band.thickness / geom.strip_mm
                if expected > 0:
                    for ln in lengths:
                        width_error += abs(ln / expected - 1.0)
                        measured += 1
                for pts_full, conf, _raw in frames:
                    candidate.append((index, pts_full, conf))
            if qualifying < MIN_BANDS or not candidate:
                continue
            coverage = covered / len(bands)
            fit = width_error / measured if measured else 1.0
            conf = float(np.mean([c[2] for c in candidate]))
            geom_results.append((geom, coverage, fit, conf, candidate))

        if not geom_results:
            continue
        max_cov = max(r[1] for r in geom_results)
        pool = [r for r in geom_results if r[1] >= max(_COV_POOL_FLOOR, _COV_POOL_RATIO * max_cov)]
        pool.sort(key=lambda r: (round(r[2], 4), -round(r[1], 3), -r[3]))
        _g, _c, _f, _cf, placed = pool[0]
        chosen = _g

        ordered = sorted(
            placed,
            key=lambda item: (
                item[0],
                float(item[1][:, 1].min()) if across_x else float(item[1][:, 0].min()),
            ),
        )
        used_band_ids = sorted({item[0] for item in ordered})
        if len(used_band_ids) < MIN_BANDS:
            continue

        band_angles = {b_id: bands[b_id].angle for b_id in used_band_ids}
        frames_out: list[dict] = []
        for idx, (band_id, pts_full, conf) in enumerate(ordered):
            pts_orig = pts_full / scale_to_work
            xs, ys = pts_orig[:, 0], pts_orig[:, 1]
            l, r = float(xs.min()), float(xs.max())
            t, b = float(ys.min()), float(ys.max())
            l, r = max(0.0, min(w0 - 1.0, l)), max(l + 1.0, min(float(w0), r))
            t, b = max(0.0, min(h0 - 1.0, t)), max(t + 1.0, min(float(h0), b))
            left, right = int(round(l)), int(round(r))
            top, bottom = int(round(t)), int(round(b))
            right = max(left + 1, right)
            bottom = max(top + 1, bottom)
            frames_out.append({
                "index": idx + 1,
                "top": top,
                "bottom": bottom,
                "left": left,
                "right": right,
                "relativeTop": round(top / h0, 6) if h0 > 0 else 0.0,
                "relativeBottom": round(bottom / h0, 6) if h0 > 0 else 1.0,
                "relativeLeft": round(left / w0, 6) if w0 > 0 else 0.0,
                "relativeRight": round(right / w0, 6) if w0 > 0 else 1.0,
                "frameWidth": right - left,
                "confidence": round(conf, 3),
                "cropAngle": round(float(band_angles[band_id]), 2),
            })

        crop_angle = round(float(np.median(list(band_angles.values()))), 2)
        expected_mismatch = (
            expected_frames is not None
            and int(expected_frames) > 0
            and int(expected_frames) != len(frames_out)
        )
        needs_review = expected_mismatch or any(
            f["confidence"] < CONFIDENCE_REVIEW_THRESHOLD for f in frames_out
        )
        debug = {
            "imageHeight": h0,
            "imageWidth": w0,
            "isHorizontal": w0 >= h0,
            "stripIsHorizontal": not across_x,
            "usedOriginalForLongEdge": False,
            "gapEdges": [],
            "longEdges": [],
            "mode": "multi_strip_120",
            "multiStrip": True,
            "bandCount": len(used_band_ids),
            "aspectRatio": round(float(aspect_ratio if aspect_ratio else (FILM_FORMATS[chosen.code].aspect_ratio)), 4),
            "filmFormat": chosen.code,
            "expectedFramesHint": expected_frames,
            "expectedFramesMismatch": bool(expected_mismatch),
            "cropAngle": crop_angle,
        }
        return {
            "frameCount": len(frames_out),
            "sourceWidth": w0,
            "sourceHeight": h0,
            "frames": frames_out,
            "cropAngle": crop_angle,
            "needsReview": bool(needs_review),
            "debug": debug,
        }
    return None
