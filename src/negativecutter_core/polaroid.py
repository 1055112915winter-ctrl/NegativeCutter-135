"""Instax-style polaroid card detection and cropping for flatbed scans.

White-bordered instant-film cards on a dark scanner bed are detected as
large bright quadrilaterals. Detection runs on a downscaled copy and the
corner coordinates are mapped back to the original pixel grid, where the
four edges are re-fitted from full-resolution gradient profiles.

Geometric priors of instant film are exploited throughout:

- cards in one scan come in a small set of physical models (mini, square)
  with fixed aspect ratios, so same-model cards in one scan share one size
  (group median) that each card's rectangle converges to;
- the photo area is strictly parallel to the card edges, its two side
  margins are equal, and its aspect ratio is fixed per model;
- blobs that are too large for any model are candidate merged cards and a
  split into model-sized pieces is attempted (never forced).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# Scanned cards come in two sizes: mini (~54 x 86 mm, aspect ~1.59)
# and square (~86 x 72 mm, aspect ~1.19). Accept both, plus slack for
# perspective and rotation error.
_ASPECT_MIN = 1.15
_ASPECT_MAX = 1.75

# (name, card long/short aspect, photo long/short aspect)
_MODELS = (
    ("mini", 86.0 / 54.0, 62.0 / 46.0),
    ("square", 86.0 / 72.0, 1.0),
)
_KNOWN_ASPECTS = tuple(m[1] for m in _MODELS)

# Canonical orientation of a card: the short side is horizontal, the long
# side (with the wide bottom margin) is vertical.
_PHOTO_ASPECT_MIN = 0.60
_PHOTO_ASPECT_MAX = 1.05

# Convergence to the group-median size only happens for cards already close
# to it; larger deviations are treated as outliers and kept as measured.
_SIZE_CONVERGE_TOL = 0.15


@dataclass
class PolaroidCard:
    corners: np.ndarray        # (4,2) float64, TL, TR, BR, BL, original pixels
    photo_corners: np.ndarray | None
    angle_deg: float
    area: float
    confidence: float


def _to_gray(arr: np.ndarray) -> np.ndarray:
    if arr.ndim == 3:
        return cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    return arr


def _order_corners(pts: np.ndarray) -> np.ndarray:
    """Order 4 points as top-left, top-right, bottom-right, bottom-left.

    Points are sorted by polar angle around their centroid (cyclic order)
    and rotated to start at the minimum-(x+y) point, so every input point
    appears exactly once even near 45 degrees, where independent
    sum/difference extrema can collide on the same corner.
    """
    pts = np.asarray(pts, dtype=np.float64).reshape(4, 2)
    centre = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - centre[1], pts[:, 0] - centre[0])
    ordered = pts[np.argsort(angles, kind="stable")]
    start = int(np.argmin(ordered.sum(axis=1)))
    return np.roll(ordered, -start, axis=0).astype(np.float64)


def _quad_from_contour(cnt: np.ndarray) -> np.ndarray | None:
    """Best quadrilateral for a contour: approxPolyDP, minAreaRect fallback."""
    peri = cv2.arcLength(cnt, True)
    approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
    if len(approx) == 4 and cv2.isContourConvex(approx):
        return approx.reshape(4, 2).astype(np.float64)
    rect = cv2.minAreaRect(cnt)
    (w, h) = rect[1]
    if min(w, h) < 1:
        return None
    box_area = w * h
    if box_area <= 0 or cv2.contourArea(cnt) / box_area < 0.85:
        return None
    return cv2.boxPoints(rect).astype(np.float64)


def _edge_lengths(quad: np.ndarray) -> tuple[float, float]:
    """Mean length of the two edge pairs (top/bottom, right/left)."""
    edges = np.roll(quad, -1, axis=0) - quad
    lengths = np.linalg.norm(edges, axis=1)
    return ((lengths[0] + lengths[2]) / 2.0, (lengths[1] + lengths[3]) / 2.0)


def _short_long(quad: np.ndarray) -> tuple[float, float]:
    a_, b_ = _edge_lengths(quad)
    return min(a_, b_), max(a_, b_)


def _long_edge_angle(quad: np.ndarray) -> float:
    """Angle of the long edge relative to the image x-axis, in [-45, 45]."""
    edges = np.roll(quad, -1, axis=0) - quad
    lengths = np.linalg.norm(edges, axis=1)
    idx = 1 if (lengths[1] + lengths[3]) >= (lengths[0] + lengths[2]) else 0
    v = edges[idx]
    ang = float(np.degrees(np.arctan2(v[1], v[0])))
    return ((ang + 45.0) % 90.0) - 45.0


def _aspect_ok(quad: np.ndarray) -> tuple[bool, float, float]:
    """Check long/short side ratio. Returns (ok, aspect, angle_deg)."""
    short, long_ = _short_long(quad)
    if short <= 0:
        return False, 0.0, 0.0
    aspect = long_ / short
    return _ASPECT_MIN <= aspect <= _ASPECT_MAX, aspect, _long_edge_angle(quad)


def _model_for_aspect(aspect: float) -> tuple[str, float, float]:
    """Nearest film model (name, card aspect, photo aspect) for a card."""
    return min(_MODELS, key=lambda m: abs(m[1] - aspect))


def _rect_from_prior(quad: np.ndarray, short: float, long_: float) -> np.ndarray:
    """Rebuild a perfect rectangle around ``quad``'s center and orientation
    with the given short/long side lengths."""
    quad = np.asarray(quad, dtype=np.float64)
    c = quad.mean(axis=0)
    e = np.roll(quad, -1, axis=0) - quad
    u = e[0] - e[2]          # direction of the top/bottom edge pair
    v = e[1] - e[3]          # direction of the right/left edge pair
    u = u / np.linalg.norm(u)
    v = v - u * np.dot(u, v)  # orthogonalize
    nv = np.linalg.norm(v)
    if nv < 1e-9:
        return quad
    v = v / nv
    if np.dot(v, e[1]) < 0:
        v = -v
    a_, b_ = _edge_lengths(quad)
    hu = (short if a_ <= b_ else long_) / 2.0
    hv = (long_ if a_ <= b_ else short) / 2.0
    tl = c - u * hu - v * hv
    tr = c + u * hu - v * hv
    br = c + u * hu + v * hv
    bl = c - u * hu + v * hv
    return np.array([tl, tr, br, bl], dtype=np.float64)


def _intersect_lines(l1: np.ndarray, l2: np.ndarray) -> np.ndarray | None:
    vx1, vy1, x1, y1 = l1
    vx2, vy2, x2, y2 = l2
    a = np.array([[vx1, -vx2], [vy1, -vy2]], dtype=np.float64)
    if abs(np.linalg.det(a)) < 1e-9:
        return None
    t = np.linalg.solve(a, np.array([x2 - x1, y2 - y1]))[0]
    return np.array([x1, y1]) + t * np.array([vx1, vy1])


def _refine_quad_edges(arr: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Re-fit the four edges of ``quad`` (original-image pixels) by sampling
    gradient profiles perpendicular to each edge at full resolution, fitting
    a robust line through the edge points and intersecting adjacent lines.

    Falls back to the input quad whenever an edge cannot be fitted reliably.
    Only small strips around the edges are converted to gray, so even very
    large scans stay cheap.
    """
    quad = np.asarray(quad, dtype=np.float64)
    h0, w0 = arr.shape[:2]
    cen = quad.mean(axis=0)
    lines = []
    for i in range(4):
        p = quad[i]
        q = quad[(i + 1) % 4]
        seg = q - p
        length = float(np.hypot(seg[0], seg[1]))
        if length < 60:
            return quad
        d = seg / length
        n = np.array([-d[1], d[0]])
        if np.dot(n, cen - 0.5 * (p + q)) < 0:
            n = -n  # inward normal
        k = int(np.clip(round(0.006 * length), 8, 40))
        x0 = max(0, int(np.floor(min(p[0], q[0]))) - k - 4)
        x1 = min(w0, int(np.ceil(max(p[0], q[0]))) + k + 4)
        y0 = max(0, int(np.floor(min(p[1], q[1]))) - k - 4)
        y1 = min(h0, int(np.ceil(max(p[1], q[1]))) + k + 4)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return quad
        strip = arr[y0:y1, x0:x1]
        if strip.ndim == 3:
            strip = cv2.cvtColor(strip, cv2.COLOR_RGB2GRAY)
        strip = cv2.GaussianBlur(strip, (3, 3), 0)
        n_samp = int(np.clip(length / 40.0, 16, 240))
        ts = np.linspace(0.05, 0.95, n_samp)
        offs = np.arange(-k, k + 1, dtype=np.float64)
        base = p[None, :] + ts[:, None] * seg[None, :]
        pts_grid = base[:, None, :] + n[None, None, :] * offs[None, :, None]
        map_x = (pts_grid[..., 0] - x0).astype(np.float32)
        map_y = (pts_grid[..., 1] - y0).astype(np.float32)
        prof = cv2.remap(strip, map_x, map_y, cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        grad = np.diff(prof.astype(np.float32), axis=1)
        j = np.argmax(grad, axis=1)
        peak = grad[np.arange(n_samp), j]
        # profile runs outside -> inside, so the card edge is the strongest
        # dark-to-bright (positive) transition
        valid = (peak > 25) & (j > 1) & (j < grad.shape[1] - 2)
        if valid.sum() < max(8, 0.5 * n_samp):
            return quad
        rows = np.nonzero(valid)[0]
        jv = j[rows]
        g1 = grad[rows, jv - 1]
        g2 = grad[rows, jv]
        g3 = grad[rows, jv + 1]
        denom = g1 - 2.0 * g2 + g3
        delta = np.where(np.abs(denom) > 1e-6,
                         0.5 * (g1 - g3) / np.where(np.abs(denom) > 1e-6,
                                                    denom, 1.0), 0.0)
        delta = np.clip(delta, -1.0, 1.0)
        off = -k + jv + 0.5 + delta
        pts = base[rows] + n[None, :] * off[:, None]
        line = cv2.fitLine(pts.astype(np.float32).reshape(-1, 1, 2),
                           cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        lines.append(line)
    refined = []
    for i in range(4):
        pt = _intersect_lines(lines[(i - 1) % 4], lines[i])
        if pt is None:
            return quad
        refined.append(pt)
    refined = np.array(refined, dtype=np.float64)
    # sanity: corners must stay near the downscaled estimate and the result
    # must remain a plausible card
    max_shift = np.linalg.norm(refined - quad, axis=1).max()
    short, long_ = _short_long(refined)
    if short <= 0 or not (1.05 <= long_ / short <= 1.9):
        return quad
    if max_shift > max(20.0, 0.03 * long_):
        return quad
    return refined


def _constrain_photo_box(x0: float, x1: float, y0: float, y1: float,
                         cw: int, ch: int,
                         photo_ratio: float) -> tuple[float, float, float, float]:
    """Apply the film-model prior without discarding incompatible evidence.

    A square-card outer ratio can also occur with a wide photo.  When the
    measured aspect is far from the model, preserve the measured rectangle
    instead of truncating it to the wrong model.  Otherwise center the side
    margins and fit the model height between the card and measured bottom.
    If a bright photo hid its top edge from the row profile, anchoring at the
    measured bottom recovers that top without extending into the bottom border.
    """
    measured_ratio = (y1 - y0 + 1.0) / (x1 - x0 + 1.0)
    if abs(measured_ratio - photo_ratio) / photo_ratio > 0.25:
        return float(x0), float(x1), float(y0), float(y1)

    side = ((x0) + (cw - 1 - x1)) / 2.0
    nx0, nx1 = side, cw - 1 - side
    w = nx1 - nx0 + 1.0
    ny0 = float(y0)
    ny1 = ny0 + w * photo_ratio - 1.0
    if ny1 > y1:
        ny1 = float(y1)
        ny0 = ny1 - w * photo_ratio + 1.0
    bottom = ch - 1 - ny1
    if ny0 >= 0.0 and bottom >= max(2.0, side):
        return nx0, nx1, ny0, ny1
    return float(x0), float(x1), float(y0), float(y1)


def _fill_missing_photo_boxes(cards: list["PolaroidCard"]) -> None:
    """Infer a missing photo box from the other cards' relative geometry.

    A very bright photo can hide its top edge from the row profile, leaving
    one card without a photo rectangle.  The border proportions are a
    property of the film format, so the median relative rectangle of the
    other cards on the same scan maps cleanly back through this card's
    corners.
    """
    known = [c for c in cards if c.photo_corners is not None]
    if not known:
        return
    unit = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32)
    relatives = []
    for card in known:
        matrix = cv2.getPerspectiveTransform(
            _order_corners(card.corners).astype(np.float32), unit)
        pts = cv2.perspectiveTransform(
            _order_corners(card.photo_corners).reshape(1, -1, 2).astype(np.float32),
            matrix).reshape(-1, 2)
        relatives.append((pts[:, 0].min(), pts[:, 1].min(),
                          pts[:, 0].max(), pts[:, 1].max()))
    u0, v0, u1, v1 = np.median(np.array(relatives), axis=0)
    for card in cards:
        if card.photo_corners is not None:
            continue
        tl, tr, br, bl = _order_corners(card.corners).astype(np.float64)

        def bilerp(fx: float, fy: float) -> np.ndarray:
            top = tl + (tr - tl) * fx
            bot = bl + (br - bl) * fx
            return top + (bot - top) * fy

        card.photo_corners = np.array([
            bilerp(u0, v0), bilerp(u1, v0), bilerp(u1, v1), bilerp(u0, v1),
        ])


def _detect_photo_region(gray: np.ndarray, quad: np.ndarray,
                         model: tuple[str, float, float] | None = None,
                         frame_h: int = 430) -> np.ndarray | None:
    """Find the photo rectangle inside a card (white border interior).

    Warps the card to a canonical upright frame (short side horizontal),
    then locates the photo as the rectangle bounded by the near-white
    border using row/column brightness profiles. The detected box is then
    constrained by the film model prior: parallel to the card edges, equal
    side margins, model photo aspect ratio.
    """
    if model is None:
        short, long_ = _short_long(quad)
        model = _model_for_aspect(long_ / max(short, 1e-9))
    _, card_aspect, photo_ratio = model
    ch = frame_h
    cw = max(8, int(round(frame_h / card_aspect)))
    src = _order_corners(quad).astype(np.float32)
    # Orient so the long edge is vertical.
    e_top = np.linalg.norm(src[1] - src[0])
    e_side = np.linalg.norm(src[3] - src[0])
    if e_top > e_side:
        src = src[[1, 2, 3, 0]]  # rotate order so long edge becomes vertical
    dst = np.array([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]],
                   dtype=np.float32)
    m = cv2.getPerspectiveTransform(src, dst)
    warp = cv2.warpPerspective(gray, m, (cw, ch))
    warp = cv2.GaussianBlur(warp, (5, 5), 0)

    # The border is near-white; take the card's high percentile as "white"
    # so the threshold adapts to scan exposure.
    white_level = np.percentile(warp, 90)
    if white_level < 100:  # no bright border at all
        return None
    thresh = max(white_level - 40, 100)
    white = (warp > thresh).astype(np.float32)

    # Border lines are white across (almost) their whole length; photo
    # lines are not, even for bright photo content. The outermost frame
    # pixels are excluded: the refined card edge sits mid anti-aliasing
    # ramp, so frame-edge columns/rows are partially dark.
    colfrac = white.mean(axis=0)
    rowfrac = white.mean(axis=1)
    solid = 0.90
    mx = max(2, int(round(0.02 * cw)))
    my = max(2, int(round(0.02 * ch)))
    colfrac[:mx] = 1.0
    colfrac[-mx:] = 1.0
    rowfrac[:my] = 1.0
    rowfrac[-my:] = 1.0

    def _inner_span(frac: np.ndarray) -> tuple[int, int] | None:
        idx = np.nonzero(frac < solid)[0]
        if idx.size == 0:
            return None
        return int(idx[0]), int(idx[-1])

    cols = _inner_span(colfrac)
    rows = _inner_span(rowfrac)
    if cols is None or rows is None:
        return None
    x0, x1 = cols
    y0, y1 = rows
    pw, ph = x1 - x0 + 1, y1 - y0 + 1
    if pw < 0.4 * cw or ph < 0.4 * ch or pw > 0.98 * cw or ph > 0.98 * ch:
        return None
    ratio = min(pw, ph) / max(pw, ph)
    if not _PHOTO_ASPECT_MIN <= ratio <= _PHOTO_ASPECT_MAX:
        return None
    x0, x1, y0, y1 = _constrain_photo_box(x0, x1, y0, y1, cw, ch, photo_ratio)
    # Map back by bilinear interpolation along the card edges rather than
    # the inverse homography: for a slightly non-parallelogram card quad a
    # projective map does not preserve parallelism or margin equality,
    # while fractional edge interpolation enforces both by construction.
    fx0, fx1 = x0 / (cw - 1), x1 / (cw - 1)
    fy0, fy1 = y0 / (ch - 1), y1 / (ch - 1)
    tl, tr, br, bl = src.astype(np.float64)

    def _bilerp(fx: float, fy: float) -> np.ndarray:
        top = tl + (tr - tl) * fx
        bot = bl + (br - bl) * fx
        return top + (bot - top) * fy

    box = np.array([_bilerp(fx0, fy0), _bilerp(fx1, fy0),
                    _bilerp(fx1, fy1), _bilerp(fx0, fy1)], dtype=np.float64)
    return _order_corners(box)


def _slabs(c0: np.ndarray, e: np.ndarray, f: np.ndarray,
           cuts: list[float]) -> list[np.ndarray]:
    """Partition the parallelogram (c0, c0+e, c0+e+f, c0+f) into slabs along
    ``e`` at the given fractional cut positions."""
    bounds = [0.0] + sorted(cuts) + [1.0]
    pieces = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        p0 = c0 + e * a
        p1 = c0 + e * b
        pieces.append(np.array([p0, p1, p1 + f, p0 + f], dtype=np.float64))
    return pieces


def _score_pieces(pieces: list[np.ndarray],
                  priors: dict[str, tuple[float, float, float]]) -> float | None:
    """Score split pieces against the model size priors (or, when no priors
    exist, against the known model aspect ratios alone). Returns None when
    any piece is not a plausible single card."""
    total = 0.0
    for quad in pieces:
        ok, aspect, _ = _aspect_ok(quad)
        if not ok:
            return None
        if priors:
            short, long_ = _short_long(quad)
            best = None
            for ms, ml, _ in priors.values():
                err = abs(short - ms) / ms + abs(long_ - ml) / ml
                best = err if best is None else min(best, err)
            if best is None or best > 0.30:
                return None
            total += 1.0 / (1.0 + best)
        else:
            err = min(abs(aspect - a) for a in _KNOWN_ASPECTS)
            if err > 0.05:
                return None
            total += 1.0 / (1.0 + 10.0 * err)
    return total


def _piece_fill(blob_mask: np.ndarray, quad: np.ndarray) -> float:
    """Fraction of ``quad`` covered by the blob mask."""
    dst = np.array([[0, 0], [63, 0], [63, 63], [0, 63]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    w = cv2.warpPerspective(blob_mask, m, (64, 64))
    return float(w.mean()) / 255.0


def _try_split(cnt: np.ndarray, gray: np.ndarray,
               priors: dict[str, tuple[float, float, float]]
               ) -> list[np.ndarray] | None:
    """Attempt to split a merged blob into 2-3 model-sized cards.

    Candidate cuts: equal slabs of the blob's minAreaRect along either axis,
    seam-valley cuts (dark line between touching cards), and regular grids
    (2x2 .. 3x3) where only well-filled cells are kept (rescues L-shaped
    groups). Every kept piece must be mostly blob and match a model prior
    (or, with no priors, a known aspect). Best scoring candidate wins;
    otherwise None (caller keeps the status quo).
    """
    rect = cv2.minAreaRect(cnt)
    box = cv2.boxPoints(rect).astype(np.float64)
    c0 = box[0]
    e = box[1] - box[0]
    f = box[3] - box[0]
    blob_mask = np.zeros(gray.shape, dtype=np.uint8)
    cv2.drawContours(blob_mask, [cnt], -1, 255, -1)

    candidates: list[list[np.ndarray]] = []
    for k in (2, 3):
        cuts = [i / k for i in range(1, k)]
        candidates.append(_slabs(c0, e, f, cuts))
        candidates.append(_slabs(c0, f, e, cuts))

    # Seam valleys: rectify the blob and look for the darkest line across
    # the middle third of each axis (shadow seam between touching cards).
    w = int(np.clip(round(np.linalg.norm(e)), 16, 800))
    h = int(np.clip(round(np.linalg.norm(f)), 16, 800))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]],
                   dtype=np.float32)
    m = cv2.getPerspectiveTransform(box.astype(np.float32), dst)
    warp = cv2.warpPerspective(gray, m, (w, h))
    warp = cv2.GaussianBlur(warp, (5, 5), 0)

    def _valley(profile: np.ndarray) -> float | None:
        n = len(profile)
        lo, hi = int(0.30 * n), int(0.70 * n)
        if hi - lo < 3:
            return None
        seg = profile[lo:hi].astype(np.float32)
        j = int(np.argmin(seg))
        # require a real valley, not a flat bright region
        if seg[j] > 0.75 * float(profile.mean()):
            return None
        return (lo + j) / (n - 1)

    fx = _valley(warp.mean(axis=0))
    if fx is not None:
        candidates.append(_slabs(c0, e, f, [fx]))
    fy = _valley(warp.mean(axis=1))
    if fy is not None:
        candidates.append(_slabs(c0, f, e, [fy]))

    best_pieces = None
    best_score = 0.0
    for pieces in candidates:
        if any(_piece_fill(blob_mask, q) < 0.50 for q in pieces):
            continue
        score = _score_pieces(pieces, priors)
        if score is not None and score > best_score:
            best_score = score
            best_pieces = pieces

    # Half-empty blob: one solid card-sized piece plus empty minAreaRect
    # slack (a single card whose contour defeated the quad fit).
    for k_pieces in list(candidates):
        if len(k_pieces) != 2:
            continue
        fills = [_piece_fill(blob_mask, q) for q in k_pieces]
        for q, fl, other in zip(k_pieces, fills, fills[::-1]):
            if fl >= 0.85 and other <= 0.20:
                score = _score_pieces([q], priors)
                if score is not None and score * 0.9 > best_score:
                    best_score = score * 0.9
                    best_pieces = [q]
                break

    # Grid candidates: keep only well-filled cells (L-shaped groups). Only
    # meaningful with size priors; without them a regular grid of any large
    # bright region yields model-aspect cells and would false-split.
    if priors:
        for rows, cols in ((2, 2), (2, 3), (3, 2), (3, 3)):
            cells = []
            for r in range(rows):
                for cidx in range(cols):
                    pa = c0 + e * (cidx / cols) + f * (r / rows)
                    eb = e / cols
                    fb = f / rows
                    cells.append(np.array([pa, pa + eb, pa + eb + fb, pa + fb],
                                          dtype=np.float64))
            fills = [_piece_fill(blob_mask, q) for q in cells]
            # a partially covered cell means the grid is misaligned: skip
            if any(0.25 < fl < 0.55 for fl in fills):
                continue
            kept = [q for q, fl in zip(cells, fills) if fl >= 0.55]
            if len(kept) < 1:
                continue
            score = _score_pieces(kept, priors)
            if score is not None and score > best_score:
                best_score = score
                best_pieces = kept
    return best_pieces


def _converge_sizes(cards: list[dict]) -> None:
    """Snap each card's rectangle to the group-median size of its model.

    ``cards`` are dicts with keys quad (original pixels), short, long,
    model. Groups with fewer than two members have no reliable prior and
    are left untouched.
    """
    groups: dict[str, list[dict]] = {}
    for c in cards:
        groups.setdefault(c["model"], []).append(c)
    for members in groups.values():
        if len(members) < 2:
            continue
        ms = float(np.median([c["short"] for c in members]))
        ml = float(np.median([c["long"] for c in members]))
        for c in members:
            if (abs(c["short"] - ms) / ms <= _SIZE_CONVERGE_TOL
                    and abs(c["long"] - ml) / ml <= _SIZE_CONVERGE_TOL):
                c["quad"] = _rect_from_prior(c["quad"], ms, ml)
                c["short"], c["long"] = ms, ml


def detect_polaroid_cards(arr: np.ndarray, *, max_dim: int = 3000,
                          min_area_ratio: float = 0.003,
                          max_area_ratio: float = 0.5) -> list[PolaroidCard]:
    """Detect polaroid cards in an HxW or HxWx3 array.

    Detection runs on a copy downscaled so its longest side is ``max_dim``;
    returned corner coordinates are in the original image's pixel grid.
    """
    h0, w0 = arr.shape[:2]
    scale = max(h0, w0) / float(max_dim)
    if scale > 1.0:
        small = cv2.resize(arr, (round(w0 / scale), round(h0 / scale)),
                           interpolation=cv2.INTER_AREA)
    else:
        scale = 1.0
        small = arr
    gray = _to_gray(small)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)

    thresh_val, _ = cv2.threshold(gray, 0, 255,
                                  cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # Cards are bright; never threshold below the midpoint of the range so a
    # mostly-dark scan does not turn noise into blobs.
    thresh_val = max(thresh_val, 0.5 * float(gray.max()))
    mask = (gray > thresh_val).astype(np.uint8) * 255
    # Close only tiny pinholes: a large close kernel bridges the thin dark
    # gaps between adjacent cards and merges them into one blob.
    close_size = max(3, int(round(min(gray.shape) * 0.001)) | 1)
    close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                             (close_size, close_size))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, close_kernel)
    open_size = max(3, int(round(min(gray.shape) * 0.004)) | 1)
    open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                            (open_size, open_size))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, open_kernel)

    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    img_area = float(gray.shape[0] * gray.shape[1])
    entries: list[dict] = []
    for cnt in cnts:
        area = cv2.contourArea(cnt)
        if area < min_area_ratio * img_area:
            continue
        # Blobs beyond max_area_ratio are not accepted as cards, but they
        # are kept as merged-card split candidates (two touching cards can
        # legitimately cover most of a small scan).
        oversized = area > max_area_ratio * img_area
        quad = _quad_from_contour(cnt)
        if quad is not None:
            ok, aspect, ang = _aspect_ok(quad)
            quad_area = float(cv2.contourArea(quad.astype(np.float32)))
            fill = area / quad_area if quad_area > 0 else 0.0
            short, long_ = _short_long(quad)
        else:
            ok, aspect, ang = False, 0.0, 0.0
            quad_area = area
            fill = 0.0
            short, long_ = 0.0, 0.0
        valid = (not oversized) and ok and fill >= 0.80
        entries.append({"cnt": cnt, "quad": quad, "area": area,
                        "quad_area": quad_area, "aspect": aspect,
                        "angle": ang, "fill": fill, "valid": valid,
                        "oversized": oversized,
                        "short": short, "long": long_})

    # Model size priors (downscaled units) from valid single cards; even a
    # single card gives a usable prior for splitting merged blobs.
    groups: dict[str, list[dict]] = {}
    for e in entries:
        if e["valid"]:
            model = _model_for_aspect(e["aspect"])[0]
            groups.setdefault(model, []).append(e)
    priors: dict[str, tuple[float, float, float]] = {}
    for model, members in groups.items():
        priors[model] = (
            float(np.median([m["short"] for m in members])),
            float(np.median([m["long"] for m in members])),
            float(np.median([m["quad_area"] for m in members])),
        )

    final: list[dict] = []
    for e in entries:
        trigger = False
        if priors:
            if e["valid"]:
                model = _model_for_aspect(e["aspect"])[0]
                # oversized for every known model: area or (for the matched
                # model) either dimension clearly exceeds the prior
                if any(e["quad_area"] >= 1.5 * ma
                       for ms, ml, ma in priors.values()):
                    trigger = True
                elif model in priors:
                    ms, ml, ma = priors[model]
                    if e["short"] > 1.12 * ms or e["long"] > 1.12 * ml:
                        trigger = True
            else:
                # rejected or oversized blob: possibly several cards merged
                for ms, ml, ma in priors.values():
                    if 0.8 * ma <= e["quad_area"] <= 6.5 * ma:
                        trigger = True
                        break
        elif not e["valid"]:
            # no reliable single card in the scan: bootstrap splits of
            # large bright blobs scored by the known model aspects alone
            trigger = e["area"] >= 0.04 * img_area
            if trigger:
                cmask = np.zeros(gray.shape, dtype=np.uint8)
                cv2.drawContours(cmask, [e["cnt"]], -1, 255, -1)
                # a mostly-dark region is a thresholding artifact, not cards
                if cv2.mean(gray, mask=cmask)[0] < 100:
                    trigger = False
        pieces = _try_split(e["cnt"], gray, priors) if trigger else None
        if pieces:
            for quad in pieces:
                ok, aspect, ang = _aspect_ok(quad)
                short, long_ = _short_long(quad)
                final.append({"quad": quad,
                              "quad_area": float(cv2.contourArea(
                                  quad.astype(np.float32))),
                              "aspect": aspect, "angle": ang,
                              "fill": 0.85, "valid": True,
                              "short": short, "long": long_})
        elif e["valid"]:
            final.append(e)

    # Map to original pixels and re-fit edges at full resolution.
    geoms: list[dict] = []
    for e in final:
        quad = e["quad"] * scale
        quad = _refine_quad_edges(arr, quad)
        quad = _order_corners(quad)
        short, long_ = _short_long(quad)
        # flatbed scans are affine: snap the quad to a perfect rectangle
        # (own measured dims) so opposite edges are exactly parallel
        quad = _rect_from_prior(quad, short, long_)
        geoms.append({"quad": quad, "short": short, "long": long_,
                      "fill": e["fill"],
                      "model": _model_for_aspect(long_ / max(short, 1e-9))[0]})

    _converge_sizes(geoms)

    cards: list[PolaroidCard] = []
    for g in geoms:
        quad = g["quad"]
        aspect = g["long"] / max(g["short"], 1e-9)
        ang = _long_edge_angle(quad)
        quad_area = float(cv2.contourArea(quad.astype(np.float32)))
        fill = min(1.0, g["fill"])
        model = _model_for_aspect(aspect)
        photo = _detect_photo_region(gray, quad / scale, model)
        aspect_score = max(0.0, 1.0 - min(abs(aspect - a)
                                          for a in _KNOWN_ASPECTS) / 0.35)
        fill_score = min(1.0, (fill - 0.80) / 0.18)
        confidence = float(np.clip(0.4 * fill_score + 0.4 * aspect_score
                                   + (0.2 if photo is not None else 0.0), 0, 1))
        cards.append(PolaroidCard(
            corners=quad,
            photo_corners=photo * scale if photo is not None else None,
            angle_deg=ang,
            area=quad_area,
            confidence=confidence,
        ))
    _fill_missing_photo_boxes(cards)
    # Stable reading order: top-to-bottom, left-to-right by centroid.
    cards.sort(key=lambda c: (c.corners[:, 1].mean() // (h0 / 8),
                              c.corners[:, 0].mean()))
    return cards


def _ordered_convex_quad(corners):
    """Use the same corner cycle for sizing and perspective transforms."""
    points = np.asarray(corners, dtype=np.float64)
    if points.shape != (4, 2) or not np.isfinite(points).all():
        raise ValueError("invalid polaroid corner metadata")
    ordered = _order_corners(points)
    if not cv2.isContourConvex(ordered.astype(np.float32)):
        raise ValueError("polaroid corners must form a strictly convex quadrilateral")
    return ordered


def rectify_card(image: np.ndarray, corners: np.ndarray,
                 out_w: int, out_h: int, *,
                 interpolation: int = cv2.INTER_CUBIC) -> np.ndarray:
    """Perspective-warp a quad to out_w x out_h with selectable interpolation."""
    src = _ordered_convex_quad(corners)
    # Work on a padded bounding-box crop: warpPerspective rejects inputs or
    # outputs beyond 32767 px, and cropping first keeps memory bounded.
    pad = 4
    x0 = max(0, int(np.floor(src[:, 0].min())) - pad)
    y0 = max(0, int(np.floor(src[:, 1].min())) - pad)
    x1 = min(image.shape[1], int(np.ceil(src[:, 0].max())) + pad)
    y1 = min(image.shape[0], int(np.ceil(src[:, 1].max())) + pad)
    sub = image[y0:y1, x0:x1]
    src = src - [x0, y0]
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1],
                    [0, out_h - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(src.astype(np.float32), dst)
    return cv2.warpPerspective(sub, m, (out_w, out_h), flags=interpolation)


def _quad_output_size(quad: np.ndarray, portrait: bool = True) -> tuple[int, int]:
    quad = _ordered_convex_quad(quad)
    edges = np.linalg.norm(np.roll(quad, -1, axis=0) - quad, axis=1)
    w = int(round(max(edges[0], edges[2])))
    h = int(round(max(edges[1], edges[3])))
    return w, h


def quad_output_size(quad: np.ndarray) -> tuple[int, int]:
    """Public (width, height) of the rectified output for a quad."""
    return _quad_output_size(quad)


def rectify_points(points, corners: np.ndarray,
                   out_w: int, out_h: int) -> np.ndarray:
    """Map source-space points into the rectified crop for ``corners``.

    ``rectify_card`` maps the ordered card corners to the output rectangle;
    this applies the same homography to the photo quad so border widths can
    be measured in card-crop pixels.
    """
    src = _ordered_convex_quad(corners).astype(np.float32)
    dst = np.array([[0, 0], [out_w - 1, 0],
                    [out_w - 1, out_h - 1], [0, out_h - 1]], np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    pts = np.asarray(points, np.float64).reshape(-1, 1, 2).astype(np.float64)
    return cv2.perspectiveTransform(pts, matrix).reshape(-1, 2)


def bottom_border_rotation(photo_box: np.ndarray,
                           out_h: int, out_w: int) -> int:
    """Return the ``np.rot90`` k (0-3) that puts the widest border at the bottom.

    Instant-film cards have one wide border (the bottom of the print).  The
    photo box, mapped into card-crop pixels, gives the four border widths;
    rotating by the returned k makes that side the bottom side, so the card
    is upright.  A uniform border (no clear wide side) is left untouched.
    """
    pts = np.asarray(photo_box, np.float64).reshape(-1, 2)
    widths = {
        "bottom": (out_h - 1) - float(pts[:, 1].max()),
        "top": float(pts[:, 1].min()),
        "left": float(pts[:, 0].min()),
        "right": (out_w - 1) - float(pts[:, 0].max()),
    }
    ranked = sorted(widths.items(), key=lambda item: item[1], reverse=True)
    if ranked[0][1] - ranked[1][1] < 1.0:
        return 0
    return {"bottom": 0, "top": 2, "left": 1, "right": 3}[ranked[0][0]]


def card_border_widths(image: np.ndarray, *, white_fraction: float = 0.98,
                      max_std: float = 8.0, margin: float = 15.0) -> dict:
    """Measured white border widths of a rectified card, per side.

    A row/column counts as border while almost all of its pixels reach the
    card's white level, its average brightness still sits close to that
    level (a near-white photo band is not a border, however few dark details
    it has) and the white pixels are evenly lit.  Pixels darker than the
    white level are clamped to it before the average/spread is measured, so
    dust specks and the shadowed card edge cannot hide a real, gently
    gradient-lit wide border.

    The outermost 2% of the crop is ignored and added back to each run: the
    refined card quad can include a strip of dark scanner bed or a shadowed
    rim, and a whole card-edge band of dark pixels would otherwise abort the
    border run before it starts.  The same 2% margin is what photo-region
    detection already excludes.
    """
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = gray.astype(np.float32)
    height, width = gray.shape
    if height < 4 or width < 4:
        return {"top": 0, "bottom": 0, "left": 0, "right": 0}
    edge = max(2, int(round(0.02 * min(height, width))))
    if height - 2 * edge < 8 or width - 2 * edge < 8:
        edge = 0
    gray = gray[edge:height - edge, edge:width - edge]
    height, width = gray.shape
    ring = np.concatenate([
        gray[:5].ravel(), gray[-5:].ravel(),
        gray[:, :5].ravel(), gray[:, -5:].ravel(),
    ])
    level = float(np.median(ring))
    white_level = max(0.0, level - margin)
    white = gray >= white_level
    np.maximum(gray, white_level, out=gray)
    bright_level = level - max(4.0, 0.4 * margin)
    row_fraction = white.mean(axis=1)
    row_bright = gray.mean(axis=1) >= bright_level
    row_std = gray.std(axis=1)
    col_fraction = white.mean(axis=0)
    col_bright = gray.mean(axis=0) >= bright_level
    col_std = gray.std(axis=0)

    def _run(fraction, bright, std):
        count = 0
        for index in range(len(fraction)):
            if (fraction[index] >= white_fraction and bright[index]
                    and std[index] <= max_std):
                count += 1
            else:
                break
        return count + edge if count else 0

    return {
        "top": _run(row_fraction, row_bright, row_std),
        "bottom": _run(row_fraction[::-1], row_bright[::-1], row_std[::-1]),
        "left": _run(col_fraction, col_bright, col_std),
        "right": _run(col_fraction[::-1], col_bright[::-1], col_std[::-1]),
    }


def best_border_rotation(card_image: np.ndarray, photo_box: np.ndarray,
                         out_h: int, out_w: int) -> int:
    """Prefer the measured card border; fall back to the photo-box widths.

    Bright photo content at the card edge can fool either estimate, so the
    two are cross-checked.  A dim or textured border that cannot be measured
    keeps the photo-box estimate.

    When both are usable but disagree, the measured side is compared with
    the photo-box margins.  The photo box wins unless its own winning side is
    contradicted by the measurement: when the margin it saw on that side is
    far wider than the measured border there, the photo box over-measured
    that side, and the measured wide border on another side is the real one.
    If the photo-box winner is corroborated, the extra measured pixels are
    bright photo content leaking into the border and the photo box wins.
    """
    widths = card_border_widths(card_image)
    ranked = sorted(widths.items(), key=lambda item: item[1], reverse=True)
    side, width = ranked[0]
    measured = {"bottom": 0, "top": 2, "left": 1, "right": 3}[side]
    fallback = bottom_border_rotation(photo_box, out_h, out_w)
    # Measured widths live in card-image pixels, which may be a downscaled
    # probe of the output crop, so gate them against the image itself.
    image_short = max(1.0, float(min(card_image.shape[:2])))
    if (width < max(30.0, 0.02 * image_short)
            or width - ranked[1][1] < max(20.0, 0.01 * image_short)):
        return fallback
    if measured == fallback:
        return measured
    pts = np.asarray(photo_box, np.float64).reshape(-1, 2)
    photo_margins = {
        "bottom": (out_h - 1) - float(pts[:, 1].max()),
        "top": float(pts[:, 1].min()),
        "left": float(pts[:, 0].min()),
        "right": (out_w - 1) - float(pts[:, 0].max()),
    }
    out_short = max(1.0, float(min(out_h, out_w)))
    fallback_side = {0: "bottom", 2: "top", 1: "left", 3: "right"}[fallback]
    photo_winner = max(0.0, photo_margins[fallback_side]) / out_short
    measured_winner = widths[fallback_side] / image_short
    measured_fraction = width / image_short
    if (measured_fraction >= 0.15
            and measured_winner < 0.6 * photo_winner):
        return measured
    return fallback


def card_border_rotation(image: np.ndarray, *, white_fraction: float = 0.98,
                         max_std: float = 8.0, margin: float = 15.0) -> int:
    """Return the rotation from the measured card border widths."""
    widths = card_border_widths(
        image, white_fraction=white_fraction, max_std=max_std, margin=margin)
    ranked = sorted(widths.items(), key=lambda item: item[1], reverse=True)
    if ranked[0][1] - ranked[1][1] < 1.0:
        return 0
    return {"bottom": 0, "top": 2, "left": 1, "right": 3}[ranked[0][0]]


def crop_polaroid_cards(arr: np.ndarray,
                        detections: list[PolaroidCard] | None = None, *,
                        target: str = "card") -> list[dict]:
    """Rectify and crop each detected card.

    ``target="card"`` returns the full card including the white border;
    ``target="photo"`` returns the photo area inside the border and skips
    cards whose photo region could not be found.
    """
    if target not in ("card", "photo"):
        raise ValueError(f"unknown target: {target!r}")
    if detections is None:
        detections = detect_polaroid_cards(arr)
    results: list[dict] = []
    for card in detections:
        if target == "photo":
            if card.photo_corners is None:
                continue
            quad = card.photo_corners
        else:
            quad = card.corners
        w, h = _quad_output_size(quad)
        if w < 2 or h < 2:
            continue
        img = rectify_card(arr, quad, w, h)
        results.append({"image": img, "card": card})
    return results
