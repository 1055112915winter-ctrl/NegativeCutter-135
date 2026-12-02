"""Medium-format routing policy.

The image-analysis implementation remains callable through detector.py; this
module owns the product decision about when that isolated pipeline is entered.
"""

from __future__ import annotations

from .formats import (
    MEDIUM_FORMAT_ASPECT_RATIOS,
    format_family,
    normalize_format_code,
)


AUTO_STRIP_RATIO_MIN = 2.0
AUTO_STRIP_RATIO_MAX = 5.0

# 135 full frame is 3:2.  The 120 registry ratios come from formats.py, but
# 6x9 is also 3:2 — it can never arbitrate *for* 120 against a 135 strip —
# so it is excluded from the 120 matching set.  Inputs whose implied ratio
# lands in the 3:2 ambiguity zone around 1.5 are treated as undecidable and
# keep the geometric conclusion (see _signal_preference).
_SIGNAL_135_RATIO = 3 / 2
_SIGNAL_120_RATIOS = tuple(
    sorted(r for r in MEDIUM_FORMAT_ASPECT_RATIOS if abs(r - 1.5) > 1e-6)
)
# Implied frame ratio within this relative distance of 3:2 cannot tell 135
# from 120 6x9 (both are 3:2) — stay conservative and keep geometry.
_SIGNAL_3_2_ZONE = 0.04
# Outside the 3:2 zone, a signal preference is only allowed to override the
# geometric routing when it is decisive: the winning ratio distance must
# beat the losing one by at least this factor ...
_SIGNAL_MARGIN = 0.6
# ... and be absolutely small.  A looser implied frame ratio is measurement
# noise from the probe, not evidence.
_SIGNAL_MAX_DIST = 0.12


def _signal_preference(signal: dict) -> bool | None:
    """Map a routing signal dict to a pipeline preference.

    Returns True for the 120 pipeline, False for the 135 pipeline, or None
    when the implied frame geometry is ambiguous / untrustworthy and the
    legacy geometric conclusion must stand.
    """
    ratio = float(signal.get("implied_frame_ratio") or 0.0)
    if ratio <= 0:
        return None
    # Registry ratios are >= 1; normalise the measured pitch/cross value.
    frame_ratio = ratio if ratio >= 1 else 1.0 / ratio
    if abs(frame_ratio / _SIGNAL_135_RATIO - 1.0) <= _SIGNAL_3_2_ZONE:
        # ~3:2 fits 135 and 120 6x9 equally well — the signal cannot
        # arbitrate, so the legacy geometric conclusion decides.
        return None
    dist_135 = abs(frame_ratio / _SIGNAL_135_RATIO - 1.0)
    dist_120 = min(
        abs(frame_ratio / r - 1.0) for r in _SIGNAL_120_RATIOS
    )
    if dist_120 <= _SIGNAL_MARGIN * dist_135 and dist_120 <= _SIGNAL_MAX_DIST:
        return True
    if dist_135 <= _SIGNAL_MARGIN * dist_120 and dist_135 <= _SIGNAL_MAX_DIST:
        return False
    return None


def should_use_medium_format(
    width: int,
    height: int,
    expected_frames: int,
    film_format: str | None,
    signal: dict | None = None,
) -> tuple[bool, str]:
    normalized = normalize_format_code(film_format)
    family = format_family(normalized)
    if family == "120":
        return True, "explicit_format"
    if family == "135":
        return False, "explicit_35mm"
    if normalized:
        return False, "explicit_other"
    if expected_frames != 0:
        return False, "explicit_frame_count"

    short_side = min(width, height)
    long_side = max(width, height)
    image_ratio = long_side / short_side if short_side > 0 else 1.0
    geometry_120 = AUTO_STRIP_RATIO_MIN < image_ratio < AUTO_STRIP_RATIO_MAX

    # P1-5: signal-feature override (auto mode only — explicit formats and
    # frame counts returned above).  A confident implied frame ratio (frame
    # pitch vs film cross-span measured by a projection probe in detector.py)
    # fixes the two systematic misroutes of the raw strip ratio:
    #   * long 120 rolls (ratio > MAX) that geometry pushes to 135;
    #   * short 135 strips (ratio in (MIN, MAX)) that geometry pushes to 120.
    # A weak or ambiguous signal (None from the probe, or no decisive ratio
    # match) keeps the legacy geometric conclusion untouched.
    if signal is not None:
        preference = _signal_preference(signal)
        if preference is True and not geometry_120:
            return True, "auto_signal_medium_format"
        if preference is False and geometry_120:
            return False, "auto_signal_135"

    if geometry_120:
        return True, "auto_geometry"
    return False, "auto_135_geometry"
