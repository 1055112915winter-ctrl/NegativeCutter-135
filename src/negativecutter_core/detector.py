"""
FilmCrop core detection engine.

Extracted and cleaned from detect_thumb.py v1.5.1.
All image analysis, frame detection, and boundary computation lives here.
"""

import math
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

_SRC = Path(__file__).resolve().parents[2] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from .rotation import RotationEstimate, evaluate_rotation_offsets
from .formats import (
    KNOWN_ASPECT_RATIOS,
    MEDIUM_FORMAT_ASPECT_RATIOS,
    MEDIUM_FORMAT_CODES,
    format_family,
    format_spec,
    normalize_format_code,
)
from .medium_format import should_use_medium_format

Image.MAX_IMAGE_PIXELS = None

DNG_TOO_SMALL_MESSAGE = "DNG 解码得到的图像过小，疑似只读到内嵌预览；请安装支持的 RAW 解码器或使用 TIFF/JPEG 中间文件。"


class DngDecodeSizeError(ValueError):
    def __init__(self, diagnostics: dict):
        super().__init__(DNG_TOO_SMALL_MESSAGE)
        self.diagnostics = diagnostics


def _grayscale_2d(arr: np.ndarray, channel_mode: str = "mean") -> np.ndarray:
    """Normalize grayscale or multichannel image data to a 2D array.

    ``channel_mode`` selects the channel reduction for colour input:
    ``"mean"`` averages R/G/B (legacy behaviour); ``"max"`` keeps the
    brightest channel, which preserves gaps that are bright in only one
    channel (e.g. colour-crossed negatives).  Grayscale input is identical
    under both modes.
    """
    arr = np.asarray(arr)
    if arr.ndim == 2:
        return arr
    if arr.ndim == 3:
        if arr.shape[2] == 1:
            return arr[:, :, 0]
        if arr.shape[2] >= 3:
            rgb = arr[:, :, :3]
            if arr.dtype == np.uint8:
                # Accumulate in one float plane. All uint8 sums (0..765)
                # are exact, including before the final float32 division.
                # Global normalization must still follow bright-band masking.
                plane = rgb[..., 0].astype(np.float32)
                if channel_mode == "max":
                    np.maximum(plane, rgb[..., 1], out=plane)
                    np.maximum(plane, rgb[..., 2], out=plane)
                else:
                    plane += rgb[..., 1]
                    plane += rgb[..., 2]
                    plane /= 3
                return plane
            rgb = rgb.astype(np.float32)
            if channel_mode == "max":
                return rgb.max(axis=2)
            return rgb.mean(axis=2)
    raise ValueError(f"Unsupported image array shape: {arr.shape}")


def _stretch_uint8(
    arr: np.ndarray,
    contrast_enhance: bool = True,
    channel_mode: str = "mean",
    suppress_bright_bands: bool = False,
) -> np.ndarray:
    arr = _grayscale_2d(arr, channel_mode=channel_mode)
    if suppress_bright_bands:
        # P1-6: mask light-leak bands brighter than the gap plateau *before*
        # the percentile stretch, which would otherwise compress the
        # leak-vs-plateau excess away (see _suppress_bright_scan_bands).
        arr = _suppress_bright_scan_bands(arr)
    if arr.dtype != np.uint8:
        max_val = float(np.max(arr)) if arr.size else 0.0
        if max_val <= 0:
            arr = np.zeros(arr.shape, dtype=np.uint8)
        elif max_val == 255.0 and np.issubdtype(arr.dtype, np.floating):
            # Identity at the 8-bit ceiling: the float round-trip
            # ``v / 255 * 255`` is exact for uint8-valued floats, so the
            # conversion below would be a no-op copy of the whole scan.
            arr = arr.astype(np.uint8)
        else:
            arr = ((arr.astype(np.float32) / max_val) * 255.0).astype(np.uint8)

    if contrast_enhance and arr.size > 0 and arr.ndim == 2:
        sub = arr[::8, ::8]
        if sub.size > 0:
            p_lo, p_hi = np.percentile(sub, [1, 99])
            p_lo, p_hi = float(p_lo), float(p_hi)
            # Require non-trivial dynamic range (>1/255) before stretching, so
            # a near-uniform image is left untouched rather than amplifying
            # numerical noise.
            if p_hi - p_lo > 1.0 and not (p_lo == 0.0 and p_hi == 255.0):
                # The stretch is a per-value map, so a 256-entry LUT gives
                # bit-identical output without a full float32 scan copy.
                lut = np.clip(
                    (np.arange(256, dtype=np.float32) - p_lo) * (255.0 / (p_hi - p_lo)),
                    0.0,
                    255.0,
                ).astype(np.uint8)
                arr = lut[arr]

    return arr


def _bit_depth_from_array(arr: np.ndarray) -> int:
    arr = np.asarray(arr)
    if np.issubdtype(arr.dtype, np.integer) and arr.dtype.itemsize >= 2:
        return 16
    if arr.size and float(np.max(arr)) > 255.0:
        return 16
    return 8


def _load_dng_subifd(path: str) -> np.ndarray:
    """Parse a DNG file and extract the full-resolution RAW data from SubIFD.

    DNG is a TIFF variant.  The main IFD usually contains a small embedded
    preview; the actual sensor data lives in a SubIFD pointed to by tag 330.
    This function performs a minimal TIFF IFD walk (no external dependencies)
    to read that SubIFD as a grayscale uint16 ndarray.

    Raises ``ValueError`` if the file is not a valid DNG or no SubIFD is found.
    """
    import struct

    with open(path, "rb") as fh:
        byte_order = fh.read(2)
        if byte_order not in (b"II", b"MM"):
            raise ValueError("Not a valid TIFF/DNG file")
        endian = "<" if byte_order == b"II" else ">"

        magic = struct.unpack(endian + "H", fh.read(2))[0]
        if magic != 42:
            raise ValueError("Not a valid TIFF/DNG file")

        ifd_offset = struct.unpack(endian + "I", fh.read(4))[0]

        # ---- IFD0: find SubIFD pointer (tag 330) ------------------------
        fh.seek(ifd_offset)
        num_entries = struct.unpack(endian + "H", fh.read(2))[0]
        subifd_offset: Optional[int] = None
        for _ in range(num_entries):
            tag = struct.unpack(endian + "H", fh.read(2))[0]
            type_ = struct.unpack(endian + "H", fh.read(2))[0]
            count = struct.unpack(endian + "I", fh.read(4))[0]
            value_or_offset = struct.unpack(endian + "I", fh.read(4))[0]
            if tag == 330:
                # Type 4 (LONG) with count 1 means the value IS the offset
                if type_ == 4 and count == 1:
                    subifd_offset = int(value_or_offset)
                else:
                    # Value is an offset to an array of offsets
                    subifd_offset = int(value_or_offset)
                break

        if subifd_offset is None:
            raise ValueError("No SubIFD (tag 330) found in DNG")

        # ---- SubIFD: read essential tags --------------------------------
        fh.seek(subifd_offset)
        num_entries2 = struct.unpack(endian + "H", fh.read(2))[0]
        width = height = strip_offsets = strip_counts = None
        samples_per_pixel = 1
        for _ in range(num_entries2):
            tag = struct.unpack(endian + "H", fh.read(2))[0]
            type_ = struct.unpack(endian + "H", fh.read(2))[0]
            count = struct.unpack(endian + "I", fh.read(4))[0]
            value_or_offset = struct.unpack(endian + "I", fh.read(4))[0]
            if tag == 256:
                width = int(value_or_offset)
            elif tag == 257:
                height = int(value_or_offset)
            elif tag == 273:
                strip_offsets = int(value_or_offset)
            elif tag == 277:
                samples_per_pixel = int(value_or_offset)
            elif tag == 279:
                strip_counts = int(value_or_offset)

        if not all((width, height, strip_offsets, strip_counts)):
            raise ValueError("SubIFD missing required image tags")

        # ---- Read strip tables ------------------------------------------
        fh.seek(strip_offsets)
        offsets = struct.unpack(endian + "I" * height, fh.read(4 * height))
        fh.seek(strip_counts)
        counts = struct.unpack(endian + "I" * height, fh.read(4 * height))

        # ---- Read pixel data --------------------------------------------
        # Most scanner DNGs are 16-bit RGB; we average channels to grayscale.
        dtype = np.uint16
        if byte_order == b"MM":
            dtype = np.dtype(">u2")  # big-endian uint16
        img_data = np.empty((height, width, samples_per_pixel), dtype=np.uint16)
        for row in range(height):
            fh.seek(offsets[row])
            row_bytes = fh.read(counts[row])
            row_arr = np.frombuffer(row_bytes, dtype=dtype).astype(np.uint16)
            row_arr = row_arr.reshape((width, samples_per_pixel))
            img_data[row] = row_arr

        if samples_per_pixel > 1:
            return img_data.mean(axis=2).astype(np.uint16)
        return img_data.squeeze().astype(np.uint16)


def _load_raw_dng_array(path: str, contrast_enhance: bool = True, suppress_bright_bands: bool = False) -> tuple[np.ndarray, str]:
    """Load DNG RAW data, trying rawpy → native SubIFD → Pillow fallback."""
    # 1. rawpy (best quality, widest camera support)
    try:
        import rawpy  # type: ignore

        with rawpy.imread(path) as raw:
            arr = np.array(raw.raw_image_visible)
        return _stretch_uint8(arr, contrast_enhance, suppress_bright_bands=suppress_bright_bands), "rawpy"
    except Exception:
        pass

    # 2. Native SubIFD parser (pure Python, no external deps)
    try:
        arr = _load_dng_subifd(path)
        return _stretch_uint8(arr, contrast_enhance, suppress_bright_bands=suppress_bright_bands), "subifd"
    except Exception:
        pass

    # 3. Pillow (reads only embedded preview; will be rejected by size gate)
    return _load_pillow_image_array(path, contrast_enhance, suppress_bright_bands=suppress_bright_bands), "pillow_fallback"


def load_fff_array(path: str) -> np.ndarray:
    from negativecutter_core.fff import load_fff_array as _load_fff

    return _load_fff(path)


def load_fff_preview_array(path: str) -> tuple[np.ndarray, str, int]:
    from negativecutter_core.fff import load_fff_preview_array as _load_fff_preview

    return _load_fff_preview(path)


def load_dng_preview_array(path: str) -> tuple[np.ndarray, str, int]:
    """Load a DNG preview array for GUI display/export, preserving color when possible."""
    try:
        import rawpy  # type: ignore

        with rawpy.imread(path) as raw:
            arr = np.asarray(
                raw.postprocess(
                    output_bps=16,
                    output_color=rawpy.ColorSpace.sRGB,
                )
            )
        if arr.ndim == 3 and arr.shape[2] > 3:
            arr = arr[:, :, :3]
        return arr, "rawpy", _bit_depth_from_array(arr)
    except Exception:
        pass

    try:
        arr = _load_dng_subifd(path)
        return arr, "subifd", 16
    except Exception:
        pass

    with Image.open(path) as img:
        if img.mode in ("I;16", "I;16B", "I;16N", "I"):
            arr = np.array(img)
        elif img.mode == "RGBA":
            arr = np.array(img.convert("RGB"))
        elif img.mode in ("RGB", "L"):
            arr = np.array(img)
        else:
            arr = np.array(img.convert("RGB"))

    if arr.ndim == 3 and arr.shape[2] > 3:
        arr = arr[:, :, :3]
    return arr, "pillow_fallback", _bit_depth_from_array(arr)


def _load_pillow_image_array(
    path: str,
    contrast_enhance: bool = True,
    channel_mode: str = "mean",
    suppress_bright_bands: bool = False,
) -> np.ndarray:
    """Load image as grayscale uint8 ndarray, handling 16-bit TIFF.

    With ``contrast_enhance=True`` (default), apply a percentile-based
    contrast stretch (1 % / 99 %) to the grayscale array. Hot pixels and
    dust spots otherwise compress the dynamic range; stretching the 1–99
    band to [0, 255] keeps gap peaks / valleys separable from frame
    content, which is the dominant cue for boundary detection. Percentiles
    are estimated on a stride-8 subsample for speed (~50 ms vs ~2 s on a
    200 MP scan); the stretch itself is applied to the full array.

    ``channel_mode="max"`` keeps the brightest of R/G/B instead of the
    luma mean for colour input; grayscale sources are unaffected.
    """
    with Image.open(path) as img:
        arr = _read_pillow_pixels(img, channel_mode)
    return _stretch_uint8(arr, contrast_enhance, channel_mode=channel_mode,
                          suppress_bright_bands=suppress_bright_bands)


def _read_pillow_pixels(img, channel_mode):
    """Decode before masking, bit-depth conversion or contrast stretching."""
    if img.mode in ("I;16", "I;16B", "I;16N", "I", "L"):
        return np.array(img)
    if channel_mode == "max":
        return np.asarray(img if img.mode == "RGB" else img.convert("RGB"))
    return np.array(img.convert("L"))


def _load_pillow_image_arrays_both(
    path: str,
    contrast_enhance: bool = True,
    suppress_bright_bands: bool = False,
):
    """Decode a colour image once and return (mean_arr, max_arr).

    The 135 candidate flow needs both the luma-mean and the max(R,G,B)
    reductions stretched independently (each with its own leak mask and
    percentiles).  Decoding the file twice — once per candidate — was the
    dominant cost on large colour scans; a single ``Image.open`` plus the
    two conversions it already performed produces bit-identical arrays.
    Returns ((arr, loader), (arr, loader)) mirroring ``_load_image_array``;
    the loader tag is "pillow" for both, as before.
    """
    with Image.open(path) as img:
        if img.mode in ("I;16", "I;16B", "I;16N", "I"):
            arr = np.array(img)
            mean_arr = _stretch_uint8(arr, contrast_enhance, channel_mode="mean",
                                      suppress_bright_bands=suppress_bright_bands)
            return (mean_arr, "pillow"), (mean_arr, "pillow")
        if img.mode == "L":
            arr = np.array(img)
            mean_arr = _stretch_uint8(arr, contrast_enhance, channel_mode="mean",
                                      suppress_bright_bands=suppress_bright_bands)
            return (mean_arr, "pillow"), (mean_arr, "pillow")
        luma = np.array(img.convert("L"))
        rgb = np.array(img.convert("RGB"))

    mean_arr = _stretch_uint8(luma, contrast_enhance, channel_mode="mean",
                              suppress_bright_bands=suppress_bright_bands)
    max_arr = _stretch_uint8(rgb, contrast_enhance, channel_mode="max",
                             suppress_bright_bands=suppress_bright_bands)
    return (mean_arr, "pillow"), (max_arr, "pillow")


def _load_image_arrays_both(
    path: str,
    contrast_enhance: bool = True,
    suppress_bright_bands: bool = False,
):
    """Single-decode (mean, max) candidate pair; see the pillow helper.

    DNG sources are single-channel, so both candidates are the same array
    (mirroring the legacy ``channel_mode`` no-op there).
    """
    if Path(path).suffix.lower() in (".dng", ".fff"):
        result = _load_image_array(path, contrast_enhance, channel_mode="mean",
                                   suppress_bright_bands=suppress_bright_bands,
                                   return_loader=True)
        return result, result
    return _load_pillow_image_arrays_both(
        path, contrast_enhance, suppress_bright_bands=suppress_bright_bands
    )


def _load_image_array(
    path: str,
    contrast_enhance: bool = True,
    return_loader: bool = False,
    channel_mode: str = "mean",
    suppress_bright_bands: bool = False,
):
    suffix = Path(path).suffix.lower()
    if suffix == ".dng":
        # DNG raw/SubIFD paths yield single-channel data; channel_mode is
        # meaningless there and always falls back to "mean".
        arr, loader = _load_raw_dng_array(path, contrast_enhance, suppress_bright_bands)
    elif suffix == ".fff":
        from negativecutter_core.fff import _load_fff_with_loader

        raw, loader = _load_fff_with_loader(path)
        arr = _stretch_uint8(raw, contrast_enhance, suppress_bright_bands=suppress_bright_bands)
    else:
        arr, loader = (
            _load_pillow_image_array(
                path, contrast_enhance, channel_mode=channel_mode,
                suppress_bright_bands=suppress_bright_bands,
            ),
            "pillow",
        )
    return (arr, loader) if return_loader else arr


def _validate_dng_decode_size(
    decoded_width: int,
    decoded_height: int,
    lr_width: Optional[int] = None,
    lr_height: Optional[int] = None,
    loader: str = "unknown",
) -> None:
    diagnostics = {
        "loader": loader,
        "decodedWidth": int(decoded_width),
        "decodedHeight": int(decoded_height),
        "lrWidth": int(lr_width) if lr_width else None,
        "lrHeight": int(lr_height) if lr_height else None,
    }
    long_edge = max(decoded_width, decoded_height)
    # rawpy 成功时放宽门槛（它给出的是真实 RAW 数据），Pillow fallback 时严格拒绝
    is_rawpy = loader == "rawpy"
    min_long_edge = 1000 if is_rawpy else 2000
    min_ratio = 0.15 if is_rawpy else 0.25
    if long_edge < min_long_edge:
        raise DngDecodeSizeError(diagnostics)
    if lr_width and lr_height:
        min_width = int(lr_width * min_ratio)
        min_height = int(lr_height * min_ratio)
        if decoded_width < min_width or decoded_height < min_height:
            raise DngDecodeSizeError(diagnostics)


def _find_local_peaks(signal, mode="peak"):
    """Return interior extrema, rounding flat runs down to their left midpoint."""
    values = np.asarray(signal)
    # Consecutive changes bracket one constant run [left + 1, right].
    # Compare directly to avoid unsigned subtraction and exclude end runs.
    changes = np.flatnonzero(values[1:] != values[:-1])
    left, right = changes[:-1], changes[1:]
    level = values[right]
    compare = np.greater if mode == "peak" else np.less
    extrema = compare(level, values[left]) & compare(level, values[right + 1])
    return ((left[extrema] + 1 + right[extrema]) // 2).tolist()


def _contrast_radius(step):
    return max(8, min(200, int(step * 0.08)))


def _local_contrast(signal, idx, mode="peak", radius=None):
    """Score a local peak/valley by blending absolute brightness with prominence.

    Absolute brightness (signal value) is the primary cue for gap detection:
    film gaps are the brightest (peak) or darkest (valley) features in the
    projection.  Prominence (peak − local baseline) breaks ties when two
    peaks have similar brightness.  The 0.25 blending factor gives prominence
    enough weight to suppress frame-content artefacts without letting it
    override genuinely brighter gap candidates.

    Callers with a known frame step supply its radius. Otherwise treat
    the signal as one frame step.

    Returns a dimensionless score where higher = more gap-like.
    """
    if radius is None:
        radius = _contrast_radius(len(signal))
    val = float(signal[idx])
    left_baseline = float(np.min(signal[max(0, idx - radius):idx + 1]))
    right_baseline = float(np.min(signal[idx:min(len(signal), idx + radius + 1)]))
    baseline = max(left_baseline, right_baseline)
    if mode == "peak":
        prominence = val - baseline
        return val * (1.0 + prominence * 0.25)
    else:
        prominence = baseline - val
        return (1.0 - val) * (1.0 + prominence * 0.25)


def find_boundaries(arr, expected_frames, size, mode="valley"):
    """Locate frame-gap centres by matching local extrema to expected positions.

    Unlike the previous global-argmax-in-a-huge-window approach, this first
    enumerates *all* local maxima / minima in the smoothed projection, then
    picks the strongest one within a moderate window around each theoretical
    boundary position.  Fallback to a narrow argmax window when no local
    peak is found nearby.

    Degenerate frame counts are clamped so the result is always strictly
    increasing, within ``[0, size]``, and of length ``ef + 1``: ``size <= 0``
    returns ``[0]``, ``ef <= 0`` behaves as one frame, and ``ef > size``
    behaves as ``size`` frames.  Callers that treat ``ef <= 0`` as
    auto-detect never reach here with such values.

    ``expected_frames`` must be finite (non-finite values raise
    ``ValueError``); finite floats are truncated via ``int()``.  Search
    windows are clamped to ``len(arr)``, so ``size`` may exceed the array
    length (e.g. an empty array) without raising.
    """
    if not math.isfinite(expected_frames):
        raise ValueError(f"expected_frames must be finite, got {expected_frames!r}")
    size = int(size)
    if size <= 0:
        return [0]
    expected_frames = max(1, min(int(expected_frames), size))
    arr_len = len(arr)
    pstep = size / expected_frames
    # Search half-window: ±25% of a frame distance (was ±45%)
    search_half = max(10, int(pstep * 0.25))
    # Fallback window (used when no local peak is found nearby)
    fallback_half = max(10, int(pstep * 0.15))

    all_peaks = _find_local_peaks(arr, mode)

    # Scale-invariant radius: ~8 % of per-frame step, clamped to [8, 200]
    lc_radius = _contrast_radius(pstep)

    boundaries = [0]
    for f in range(1, expected_frames):
        # Leave one slot per remaining frame (plus the closing ``size``) so
        # late collisions cannot pile up on ``size - 1``.
        hi_cap = size - (expected_frames - f)
        center = int(f * pstep)
        s0 = max(0, center - search_half)
        s1 = min(size, arr_len, center + search_half + 1)

        if s1 <= s0:
            boundaries.append(min(max(center, boundaries[-1] + 1), hi_cap))
            continue

        # 1) Local-peak matching: pick the strongest peak near the expected position
        candidates = [p for p in all_peaks if s0 <= p <= s1]
        if candidates:
            # Combined score: _local_contrast × distance weight.
            # Distance weight is a Gaussian centred on the expected position
            # so peaks closer to the theoretical boundary are preferred.
            sigma = pstep * 0.20
            best_peak = max(
                candidates,
                key=lambda p: _local_contrast(arr, p, mode, radius=lc_radius)
                * math.exp(-0.5 * ((p - center) / sigma) ** 2),
            )
            boundary_pos = min(best_peak, hi_cap)
            if boundary_pos <= boundaries[-1]:
                boundary_pos = boundaries[-1] + 1
            boundaries.append(min(boundary_pos, hi_cap))
            continue

        # 2) Narrow-window argmax fallback (was ±45%, now ±15% of pstep)
        fs0 = max(0, center - fallback_half)
        fs1 = min(size, arr_len, center + fallback_half + 1)
        if fs1 <= fs0:
            boundaries.append(min(max(center, boundaries[-1] + 1), hi_cap))
            continue
        sub = arr[fs0:fs1]
        pos = int(np.argmax(sub)) if mode == "peak" else int(np.argmin(sub))
        boundary_pos = fs0 + pos
        if boundary_pos <= boundaries[-1]:
            boundary_pos = boundaries[-1] + 1
        boundaries.append(min(boundary_pos, hi_cap))

    boundaries.append(size)
    return boundaries


def _enforce_boundary_consistency(boundaries, all_peaks, size, expected_frames):
    """Nudge boundaries toward even spacing while staying on local peaks.

    Each boundary is independently detected by ``find_boundaries``, which
    can produce uneven pitches when a bright frame-content feature is
    mistaken for a gap.  This pass adjusts each boundary toward the position
    implied by ``median_pitch × frame_index``, but only if a local peak
    exists within ``±12 %`` of the current pitch.
    """
    if len(boundaries) < 4:
        return boundaries
    pitches = [boundaries[i + 1] - boundaries[i] for i in range(len(boundaries) - 1)]
    median_pitch = float(np.median(pitches))
    peak_set = sorted(all_peaks)  # sorted for deterministic iteration
    search_range = max(8, int(median_pitch * 0.12))
    # Only nudge boundaries that are already more than 5 % of the pitch away
    # from the ideal evenly-spaced position.  Well-placed boundaries are left
    # untouched so the real gap centre is preserved.
    adjust_threshold = max(20, median_pitch * 0.05)
    for i in range(1, len(boundaries) - 1):
        prev = boundaries[i - 1]
        ideal = prev + median_pitch
        current = boundaries[i]
        if abs(current - ideal) <= adjust_threshold:
            continue
        best = current
        best_dist = abs(current - ideal)
        # Scan local peaks within search_range of the ideal position
        lo = max(prev + 1, ideal - search_range)
        hi = min(size - 1, ideal + search_range)
        for p in peak_set:
            if lo <= p <= hi:
                d = abs(p - ideal)
                if d < best_dist:
                    best_dist = d
                    best = p
        boundaries[i] = best
    # Restore monotonicity
    for i in range(1, len(boundaries)):
        if boundaries[i] <= boundaries[i - 1]:
            boundaries[i] = boundaries[i - 1] + 1
    return boundaries


def evaluate_uniformity(boundaries):
    """Score alternating frame and gap widths. Only gaps may be empty."""
    for i, (left, right) in enumerate(zip(boundaries, boundaries[1:])):
        if right < left or (i % 2 == 0 and right == left):
            return float("inf")
    widths = [boundaries[i + 1] - boundaries[i] for i in range(len(boundaries) - 1)]
    if not widths:
        return float("inf")
    mean_w = np.mean(widths)
    return float(np.mean([(w - mean_w) ** 2 for w in widths]))


def _rotation_band_slices(cross_size):
    mid = cross_size // 2
    q1 = int(cross_size * 0.25)
    q3 = int(cross_size * 0.75)
    return (q1, mid), (mid, q3)


def _box_smooth_1d(proj, rot_kernel):
    half = rot_kernel // 2
    padded = np.pad(proj, (half, half), mode="edge")
    cumsum = np.concatenate([[0.0], np.cumsum(padded)])
    return (cumsum[rot_kernel:] - cumsum[:-rot_kernel]) / rot_kernel


def _rotation_presmooth_band_projections(arr, rot_kernel, is_horizontal=True):
    """Fused rotation pre-smooth: f64 band projections, then 1D box cumsum.

    Z1 replaces the 2D box cumsum (detector.py pre-Z1 ``rot_input``).  The
    estimator reads only the two cross-axis band projections (q1:mid and
    mid:q3 means along the scan axis), and the 2D box filter along the scan
    axis commutes with that cross-axis mean, so computing the band means in
    f64 first and then applying the same edge-padded 1D box cumsum to each
    1D projection is mathematically identical.  f64 throughout: the survey
    showed f32 drift flips argmin/argmax ties by 1-2 px.
    """
    work = arr.astype(np.float64, copy=False)
    if is_horizontal:
        cross_size = work.shape[0]
        (a0, a1), (b0, b1) = _rotation_band_slices(cross_size)
        return [
            _box_smooth_1d(work[a0:a1, :].mean(axis=0), rot_kernel),
            _box_smooth_1d(work[b0:b1, :].mean(axis=0), rot_kernel),
        ]
    cross_size = work.shape[1]
    (a0, a1), (b0, b1) = _rotation_band_slices(cross_size)
    return [
        _box_smooth_1d(work[:, a0:a1].mean(axis=1), rot_kernel),
        _box_smooth_1d(work[:, b0:b1].mean(axis=1), rot_kernel),
    ]


def _estimate_rotation_from_projections(
    projs, expected_frames, scan_size, cross_size, mode="valley"
) -> RotationEstimate:
    """Shared offset search over two 1D band projections (/255 applied here)."""
    pstep = scan_size / expected_frames
    diffstep = max(5, int(pstep * 0.30))
    mid = cross_size // 2
    q1 = int(cross_size * 0.25)
    q3 = int(cross_size * 0.75)

    ksize = max(5, scan_size // 200)
    if ksize % 2 == 0:
        ksize += 1
    kernel = np.ones(ksize) / ksize
    smooth_projs = [np.convolve(p / 255.0, kernel, mode="same") for p in projs]

    offsets = []
    prominences = []
    for f in range(1, expected_frames):
        pc_min = max(0, int(f * pstep - diffstep))
        pc_max = min(scan_size, int(f * pstep + diffstep))
        if pc_max <= pc_min:
            continue
        subs = [sp[pc_min:pc_max] for sp in smooth_projs]
        centers = []
        local_prominences = []
        for sub in subs:
            if sub.size == 0:
                continue
            median = float(np.median(sub))
            if mode == "peak":
                position = int(np.argmax(sub))
                prominence = float(sub[position] - median)
            else:
                position = int(np.argmin(sub))
                prominence = float(median - sub[position])
            centers.append(pc_min + position)
            local_prominences.append(max(0.0, prominence))
        if len(centers) == 2:
            offsets.append(centers[1] - centers[0])
            prominences.append(min(local_prominences))

    dy = (q3 - q1) / 2.0
    return evaluate_rotation_offsets(
        offsets,
        cross_baseline=dy,
        cross_resolution=cross_size,
        prominences=prominences,
    )


def estimate_rotation_with_diagnostics(
    arr, expected_frames, width, height, is_horizontal=True, mode="valley"
) -> RotationEstimate:
    """Estimate skew and reject measurements that are unsafe to apply."""
    if is_horizontal:
        if height is None or height < 10:
            return evaluate_rotation_offsets([], cross_baseline=0, cross_resolution=0)
        scan_size = width
        cross_size = height
        (a0, a1), (b0, b1) = _rotation_band_slices(cross_size)
        projs = [arr[a0:a1, :].mean(axis=0), arr[b0:b1, :].mean(axis=0)]
    else:
        if width is None or width < 10:
            return evaluate_rotation_offsets([], cross_baseline=0, cross_resolution=0)
        scan_size = height
        cross_size = width
        (a0, a1), (b0, b1) = _rotation_band_slices(cross_size)
        projs = [arr[:, a0:a1].mean(axis=1), arr[:, b0:b1].mean(axis=1)]
    return _estimate_rotation_from_projections(
        projs, expected_frames, scan_size, cross_size, mode
    )


def gap_edges_from_boundaries(arr, boundaries, expected_frames, size, mode="valley", cleanup_scale=0.5):
    """Convert boundary centres into (left_edge, right_edge) gap pairs.

    Plateau-walk: from each boundary centre, walk outward while the signal
    stays inside the gap "plateau" (very bright = film base, or very dark =
    developed mask). The gap edge is placed at the FIRST sample whose value
    has moved a fraction ``drop_frac`` of the way from plateau toward content
    — i.e. once we are firmly past the plateau-to-content transition.

    ``drop_frac`` is chosen per gap from the local plateau-to-content
    contrast ``range_``: high-contrast gaps (range_ >= 0.30) use 0.10 to walk
    further into the transition, mid-contrast gaps (0.18 <= range_ < 0.30)
    keep the legacy 0.15, and mushy low-contrast gaps (range_ < 0.18) bail
    out earlier with 0.22.  When ``range_`` falls below ``min_range`` (0.06)
    the plateau cannot be told from noise and the symmetric ``soft_floor``
    fallback applies instead.

    Robustness notes:
    * Plateau direction is inferred from the data (local-vs-percentile), not
      from the ``mode`` argument, because mode selection is variance-based and
      sometimes mismatches the actual gap polarity (e.g. mostly-bright gaps
      with a couple of darker outliers).
    * ``search_r`` is generous (≈30 % of the per-frame step) so the search
      window almost always encloses both gap and adjacent frame content,
      keeping content_ref away from the plateau and avoiding stuck walks.
    * When one walk hits the window edge, the half it found is mirrored to
      the other side (symmetric fallback) — better than a fixed ``soft_floor``
      because it preserves the actual gap width on the side we trust.
    """
    pstep = size / expected_frames
    search_r = max(15, int(pstep * 0.30))
    max_gap = int(pstep * 0.10)  # implausibly wide — gap > 10 % of frame step
    min_hw = max(2, int(pstep * 0.002))
    soft_floor = max(min_hw * 2, int(pstep * 0.004))
    min_range = 0.06  # plateau-vs-content contrast floor; below this we can't
                      # tell plateau from noise → fall back to soft_floor

    gap_edges = []
    prev = 0
    for b in boundaries[1:-1]:
        s0 = max(0, b - search_r)
        s1 = min(size, b + search_r)
        sub = arr[s0:s1]
        n_sub = len(sub)
        if n_sub < 8:
            le = max(prev + 1, b - soft_floor)
            re = max(le + 1, b + soft_floor)
            gap_edges.append((le, re))
            prev = re
            continue

        b_rel = max(0, min(n_sub - 1, b - s0))

        # ---- local plateau anchor + content references ------------------
        local_r = min(20, n_sub // 4)
        ls = max(0, b_rel - local_r)
        le_idx = min(n_sub, b_rel + local_r + 1)
        local_region = sub[ls:le_idx]
        local_mean = float(np.mean(local_region))
        sub_low = float(np.percentile(sub, 10))
        sub_high = float(np.percentile(sub, 90))

        # Infer plateau direction from data; fall back to ``mode`` when the
        # difference is too small to tell.
        if abs(local_mean - sub_high) < abs(local_mean - sub_low) - 0.01:
            polarity = "peak"
        elif abs(local_mean - sub_low) < abs(local_mean - sub_high) - 0.01:
            polarity = "valley"
        else:
            polarity = mode

        if polarity == "peak":
            plateau_val = float(np.max(local_region))
            content_ref = sub_low
            range_ = max(plateau_val - content_ref, 1e-3)
        else:
            plateau_val = float(np.min(local_region))
            content_ref = sub_high
            range_ = max(content_ref - plateau_val, 1e-3)

        # Adaptive drop fraction: strong plateaus can afford to walk further
        # into the transition; mushy low-contrast gaps must bail out earlier
        # or the walk bleeds into frame content.
        if range_ >= 0.30:
            drop_frac = 0.10
        elif range_ >= 0.18:
            drop_frac = 0.15
        else:
            drop_frac = 0.22

        if polarity == "peak":
            out_threshold = plateau_val - range_ * drop_frac

            def in_plateau(v):  # type: ignore
                return v >= out_threshold
        else:
            out_threshold = plateau_val + range_ * drop_frac

            def in_plateau(v):  # type: ignore
                return v <= out_threshold

        # ---- low-contrast fallback: no real plateau ---------------------
        # If plateau-vs-content contrast is below ``min_range``, the local
        # region is not actually a plateau — the boundary is likely a flat
        # frame interior or low-contrast scan. Use soft_floor symmetric gap.
        if range_ < min_range:
            le = max(prev + 1, b - soft_floor)
            re = max(le + 1, b + soft_floor)
            gap_edges.append((le, re))
            prev = re
            continue

        # ---- walk outward until first "out of plateau" sample -----------
        def _walk(start_idx, step):
            i = start_idx + step
            while 0 <= i < n_sub:
                if not in_plateau(float(sub[i])):
                    return i
                i += step
            return -1 if step < 0 else n_sub  # hit window boundary

        left_first_out = _walk(b_rel, -1)
        right_first_out = _walk(b_rel, +1)
        hit_left_bound = left_first_out < 0
        hit_right_bound = right_first_out >= n_sub

        # ---- mirror-fallback: if one side hit window edge, mirror the
        # other side's measured half-gap (preserves trusted half).
        if hit_left_bound and not hit_right_bound:
            right_half = right_first_out - b_rel
            le_rel = max(0, b_rel - right_half)
            le = s0 + le_rel
            re = s0 + right_first_out
        elif hit_right_bound and not hit_left_bound:
            left_half = b_rel - (left_first_out + 1)
            re_rel = min(n_sub, b_rel + left_half)
            le = s0 + left_first_out + 1
            re = s0 + re_rel
        elif hit_left_bound and hit_right_bound:
            # Both hit window — abandon, fall through to soft_floor.
            le = max(0, b - soft_floor)
            re = min(size, b + soft_floor)
        else:
            le = s0 + left_first_out + 1
            re = s0 + right_first_out

        gap_width = re - le

        # ---- implausibly wide → reject ----------------------------------
        if gap_width > max_gap:
            gap_edges.append((b, b))
            prev = b
            continue

        # Soft-floor: never narrower than 2*soft_floor total
        if gap_width < soft_floor * 2:
            le = b - soft_floor
            re = b + soft_floor

        # Monotonicity guard against previous gap
        le = max(prev + 1, le)
        re = max(le + 1, re)
        gap_edges.append((le, re))
        prev = re

    if gap_edges and gap_edges[-1][1] >= size:
        le, re = gap_edges[-1]
        gap_edges[-1] = (min(le, size - 2), size - 1)
    return gap_edges


def _refine_boundary_pairs(proj, gap_edges, expected_frames, size, mode):
    """Jointly re-fit each gap's (le, re) under a combined objective.

    Runs after ``gap_edges_from_boundaries`` (P1-1).  The naive plateau-walk
    treats every gap independently, so a local artefact (dark stain inside
    the plateau, bright leak past it) silently shifts one edge and the
    resulting frame-width outlier is never questioned.  Following the
    jannem-filmcrop ``find_sqr_minima`` idea, each edge is re-searched in a
    local window and scored with

        cost = |Δle| + |Δre|                       (edge displacement)
             + λ · Σ max(0, |w_frame − median| − tol)   (width-consistency
                                                          penalty)

    where ``w_frame`` are the two frame widths adjacent to the moved edge
    (only interior frames are penalised — first/last frames are dominated by
    scan edges).  Frame-width consistency is therefore *inside* the objective
    instead of a post-hoc fixup.  ``tol`` (≈0.6 % of the median frame width)
    is a deadzone so sub-pixel noise jitter never moves a clean edge, and a
    candidate is accepted only when it strictly lowers the cost, which keeps
    clean strips untouched (sentinel: ≤2 px drift).  The search runs on the
    plateau-walk output, i.e. *after* the adaptive ``drop_frac`` of P0-1, so
    the two do not conflict.

    ``mode`` is accepted for interface symmetry with the caller; the
    objective is signal-agnostic (displacement + width penalty only), so
    polarity does not matter here. Normalize reversed endpoints before
    refinement, retaining zero-width fallback gaps as valid inputs.
    """
    gap_edges = [(le, re) if le <= re else (re, le) for le, re in gap_edges]
    if not gap_edges or expected_frames < 3:
        return gap_edges

    n_frames = expected_frames
    pstep = size / expected_frames
    window = max(24, int(pstep * 0.03))
    lam = 2.0

    bounds = [0]
    for le, re in gap_edges:
        bounds.extend([le, re])
    bounds.append(size)
    widths = [bounds[i + 1] - bounds[i] for i in range(0, len(bounds) - 1, 2)]
    interior = widths[1:-1] if len(widths) >= 4 else widths
    med = float(np.median(interior)) if interior else 0.0
    if med <= 0:
        return list(gap_edges)
    tol = max(3.0, 0.006 * med)

    def pen(w):
        return max(0.0, abs(w - med) - tol)

    refined = []
    for k, (le, re) in enumerate(gap_edges):
        prev_re_base = bounds[2 * k]
        next_le_base = bounds[2 * k + 3]
        prev_re_refined = refined[-1][1] if refined else 0
        # Frame k (left of the gap) / frame k+1 (right of the gap);
        # penalise only interior frames.
        pen_left = 1 <= k <= n_frames - 2
        pen_right = 1 <= k + 1 <= n_frames - 2

        best = (le, re)
        best_cost = (
            lam * (pen(le - prev_re_base) if pen_left else 0.0)
            + lam * (pen(next_le_base - re) if pen_right else 0.0)
        )
        lo_le = max(le - window, prev_re_refined + 1)
        hi_re = min(re + window, next_le_base - 1)
        for cle in range(lo_le, le + window + 1):
            dl = abs(cle - le)
            wl = lam * pen(cle - prev_re_base) if pen_left else 0.0
            base_l = dl + wl
            if base_l >= best_cost:
                continue
            for cre in range(max(re - window, cle + 1), hi_re + 1):
                cost = base_l + abs(cre - re)
                if pen_right:
                    cost += lam * pen(next_le_base - cre)
                if cost < best_cost - 1e-9:
                    best_cost = cost
                    best = (cle, cre)
        refined.append(best)

    return refined


def _suppress_bright_scan_bands(arr):
    """Mask localised super-bright bands (light leaks) before the contrast
    stretch (P1-6, Hackaday-style brightest-band suppression).

    A light-leak or overexposed dust band can be *brighter than the gap
    plateau* itself; the plateau walk then treats the leak as plateau
    extension and stretches the gap edge into frame content.  Detection must
    happen on the **pre-stretch** data: the 1 %/99 % percentile stretch
    compresses the leak-vs-plateau excess (e.g. 245 vs 230 DN becomes
    ~0.01 in projection space), making post-load separation unreliable.

    Strategy: along the long (scan) axis,
    1. plateau reference = median of the top-decile columns — that population
       is dominated by the periodic gap plateaus (a leak band is a small
       minority), so it tracks the physical film-base level;
    2. flag columns exceeding ``plateau_ref + max(0.03, 6·MAD)`` — genuine
       gap plateaus sit at the reference plus grain noise and are never
       flagged, so normal gaps are untouched;
    3. replace flagged pixels with the rolling *median* (≈frame-content
       level, window ≈ scan/15), so the masked leak reads as content and the
       plateau walk stops at the true gap boundary;
    4. never touch the first/last 5 % of the scan axis — bright scanner-edge
       borders there are ``_detect_scan_edge``'s job.

    Operates on the grayscale-reduced array before uint8 conversion, so the
    8-bit / 16-bit TIFF / DNG paths are handled identically; in the P0-6
    channel-mode flow it runs after ``_grayscale_2d`` with the caller's
    ``channel_mode``, so the mask always matches the array being stretched.
    Returns the input unchanged (same dtype) when nothing is flagged.
    """
    if arr.ndim != 2 or arr.size == 0:
        return arr
    h, w = arr.shape
    is_horizontal = w >= h
    if arr.dtype == np.uint8:
        max_val = float(arr.max())
        if max_val <= 0:
            return arr
        # uint8-native projection: pairwise float32 accumulation is exact
        # for uint8 sums, so this avoids a full-scan float32 copy while
        # yielding the same projection values bit-for-bit.
        proj = arr.mean(axis=0, dtype=np.float32) if is_horizontal else arr.mean(axis=1, dtype=np.float32)
        work = arr
    else:
        work = arr.astype(np.float32)
        max_val = float(work.max())
        if max_val <= 0:
            return arr
        proj = work.mean(axis=0) if is_horizontal else work.mean(axis=1)
    proj01 = proj / max_val
    n = len(proj01)
    if n < 64:
        return arr

    # Plateau reference: the top decile of the scan projection is dominated
    # by the periodic gap plateaus (a leak band is a small minority even
    # within the bright population).  A plain "above the global median"
    # split is unusable here: dark surround rows pull every film column's
    # mean down, so half of the *content* columns land above the median.
    gap_ref = float(np.quantile(proj01, 0.90))
    tail = proj01[proj01 >= gap_ref]
    if tail.size < 8:
        return arr
    plateau_ref = float(np.median(tail))
    mad = float(np.median(np.abs(tail - plateau_ref)))
    margin = max(0.03, 6.0 * mad)
    mask = proj01 > plateau_ref + margin
    guard = int(n * 0.05)
    mask[:guard] = False
    mask[n - guard:] = False
    # Safety gate: a light leak is a *localised* narrow band.  If the flagged
    # population exceeds ~1 % of the scan axis the "excess brightness" is a
    # global property of the scan (uneven illumination, bright scenes, an
    # unreliable plateau reference), not a defect — skip masking entirely
    # rather than corrupt legitimate pixels.  Observed on real 135 scans,
    # where bright frame-content rows/columns can sit above the global
    # plateau reference.
    if not mask.any() or mask.sum() > max(4, int(n * 0.01)):
        return arr

    ksize = max(31, n // 15)
    if ksize % 2 == 0:
        ksize += 1
    half = ksize // 2
    padded = np.pad(proj, half, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, ksize)
    fill = np.quantile(windows, 0.50, axis=1)

    if arr.dtype == np.uint8:
        out = arr.copy()
        vals = np.clip(fill[mask], 0, 255).astype(np.uint8)
    else:
        out = work
        vals = fill[mask].astype(np.float32)
    if is_horizontal:
        out[:, mask] = vals[np.newaxis, :]
    else:
        out[mask, :] = vals[:, np.newaxis]
    return out


def _find_margin_threshold(proj_slice, size, mode):
    """Steep-edge threshold-crossing method."""
    if len(proj_slice) < 2:
        return None
    vmin = float(np.min(proj_slice))
    vmax = float(np.max(proj_slice))
    contrast = vmax - vmin
    if contrast < 0.010:
        return None

    def try_ratio(r):
        if mode == "peak":
            th = vmax - contrast * r
            is_margin = proj_slice > th
        else:
            th = vmin + contrast * r
            is_margin = proj_slice < th
        for i in range(len(is_margin)):
            if not is_margin[i]:
                return max(0, i - 1)
        return len(is_margin) - 1

    e_steep = try_ratio(0.10)
    e_gentle = try_ratio(0.45)
    diff = abs(e_steep - e_gentle)
    if diff < size * 0.02:
        return e_steep
    elif diff < size * 0.12:
        return int(e_steep * 0.85 + e_gentle * 0.15)
    return None


def _find_margin_content_ref(proj_slice, content_ref):
    """Find the start of the transition from film-base toward frame content.

    Instead of looking for where the signal has *reached* content_ref
    (which lands deep inside a gradual transition), we mark the edge at
    20 % of the way from the image-side reference (edge_ref) toward the
    content reference.  This catches the beginning of the transition zone
    and avoids the false-positive "content plateaus" that appear before
    the real film edge on some scans.
    """
    if len(proj_slice) < 50:
        return None
    edge_ref = float(np.mean(proj_slice[:10]))
    contrast = abs(edge_ref - content_ref)
    if contrast < 0.03:
        return None
    target = edge_ref - contrast * 0.20
    for i in range(len(proj_slice)):
        if float(proj_slice[i]) <= target:
            return i
    return None


def detect_long_edges(arr, is_horizontal, mode="valley", margin_search_ratio=0.95):
    """Detect long-edge crop boundaries (film edge vs frame content)."""
    if is_horizontal:
        projection = np.mean(arr, axis=1) / 255.0
    else:
        projection = np.mean(arr, axis=0) / 255.0

    size = len(projection)
    search_len = max(5, int(size * margin_search_ratio))

    ksize = max(3, size // 400)
    if ksize % 2 == 0:
        ksize += 1
    kernel = np.ones(ksize) / ksize
    padded = np.pad(projection, (ksize // 2, ksize // 2), mode="edge")
    smoothed = np.convolve(padded, kernel, mode="valid")

    content_ref = float(np.median(smoothed[size // 4 : size * 3 // 4]))

    def _pick_best(threshold_val, content_val, full_size):
        """当 threshold 法与 content_ref 法差异很大时，优先使用 threshold 法（更可靠）。"""
        if threshold_val is not None and content_val is not None:
            if abs(content_val - threshold_val) < full_size * 0.10:
                return max(threshold_val, content_val)
            return threshold_val
        if threshold_val is not None:
            return threshold_val
        if content_val is not None:
            return content_val
        return None

    near_candidates = []
    far_candidates = []
    for m in ("valley", "peak"):
        near_t = _find_margin_threshold(smoothed[:search_len], size, m)
        near_c = _find_margin_content_ref(smoothed[:search_len], content_ref)
        near_best = _pick_best(near_t, near_c, size)
        if near_best is not None and near_best > 0:
            near_candidates.append(near_best)

        right_slice = smoothed[-search_len:][::-1]
        far_t = _find_margin_threshold(right_slice, size, m)
        far_c = _find_margin_content_ref(right_slice, content_ref)
        far_best = _pick_best(far_t, far_c, size)
        if far_best is not None and far_best > 0:
            far_candidates.append(size - far_best)

    if not near_candidates and not far_candidates:
        return 0, size

    near = max(near_candidates) if near_candidates else 0
    far = min(far_candidates) if far_candidates else size
    if (far - near) < size * 0.1:
        return 0, size
    return int(near), int(far)


def _detect_long_edges_proportional(arr, is_horizontal, chosen_edges, aspect_ratio=3 / 2):
    """
    Find long-edge boundaries using an aspect-ratio constraint.

    Instead of assuming left/right (or top/bottom) edges are symmetric,
    we derive the target long-edge size from the median frame dimension
    (detected by gap analysis) and the known film aspect ratio, then
    search for the best-fitting window on the projection profile.

    The "best" window is the one with maximum brightness variance:
    film-frame content has more texture than black border / sprocket
    holes, so higher variance = more picture.
    """
    if not chosen_edges or aspect_ratio is None or aspect_ratio <= 0:
        return None

    height, width = arr.shape
    scan_size = width if is_horizontal else height
    cross_size = height if is_horizontal else width

    if is_horizontal:
        projection = np.mean(arr, axis=1) / 255.0
    else:
        projection = np.mean(arr, axis=0) / 255.0

    size = len(projection)  # cross_size

    # Compute median frame dimension along scan direction
    frame_dims = []
    prev = 0
    for le, re in chosen_edges:
        frame_dims.append(le - prev)
        prev = re
    frame_dims.append(scan_size - prev)

    median_dim = float(np.median(frame_dims))
    if median_dim <= 0:
        return None

    target = int(round(median_dim / aspect_ratio))
    if target < 3:
        return None
    if target > size:
        # Theoretical frame height exceeds image height — scan likely does not
        # contain a complete frame in the cross direction.  Fall back to direct
        # detection instead of blindly returning the image edge.
        return None

    margin = max(3, int(size * 0.01))
    end_limit = size - target - margin + 1
    if end_limit <= margin:
        margin = 0
        end_limit = size - target + 1

    best_start = margin
    best_score = -float("inf")

    for start in range(margin, end_limit):
        window = projection[start:start + target]
        score = float(np.var(window))
        if score > best_score:
            best_score = score
            best_start = start

    return int(best_start), int(best_start + target)


def _refine_long_edges(
    arr,
    is_horizontal,
    chosen_edges,
    prev_long_edges,
    aspect_ratio=3 / 2,
    search_margin=50,
):
    """Refine long-edge boundaries using gap-driven aspect-ratio constraint.

    The idea: gap detection (top/bottom) is more reliable than long-edge
    detection (left/right) because frame gaps have strong brightness contrast.
    We use the median frame height from gap analysis to compute a theoretical
    frame width, then search for the steepest gradient near the previously
    detected edge positions within a small ±search_margin window.

    If the refined result deviates from the theoretical span by >50%,
    we fall back to prev_long_edges.
    """
    if not chosen_edges or prev_long_edges == (0, 0):
        return prev_long_edges

    height, width = arr.shape
    scan_size = width if is_horizontal else height
    cross_size = height if is_horizontal else width

    # 1. Median frame dimension along scan direction
    frame_dims = []
    prev = 0
    for le, re in chosen_edges:
        frame_dims.append(le - prev)
        prev = re
    frame_dims.append(scan_size - prev)
    median_dim = float(np.median(frame_dims))
    if median_dim <= 0:
        return prev_long_edges

    # 2. Theoretical span along cross direction
    target_span = int(round(median_dim / aspect_ratio))

    # 3. Cross-axis projection
    if is_horizontal:
        proj = np.mean(arr, axis=1) / 255.0
    else:
        proj = np.mean(arr, axis=0) / 255.0

    # Light smoothing
    ksize = max(3, cross_size // 400)
    if ksize % 2 == 0:
        ksize += 1
    kernel = np.ones(ksize) / ksize
    padded = np.pad(proj, (ksize // 2, ksize // 2), mode="edge")
    smoothed = np.convolve(padded, kernel, mode="valid")

    # 4. Local gradient search
    def _search_local(prev_pos):
        s0 = max(0, prev_pos - search_margin)
        s1 = min(len(smoothed), prev_pos + search_margin + 1)
        if s1 <= s0 + 1:
            return prev_pos
        sub = smoothed[s0:s1]

        # Compute gradient
        grad = np.diff(sub)
        if len(grad) < 1:
            return prev_pos

        # Smooth gradient to reduce noise
        g_ksize = min(5, max(3, len(grad) // 10))
        if g_ksize % 2 == 0:
            g_ksize += 1
        if len(grad) >= g_ksize:
            g_kernel = np.ones(g_ksize) / g_ksize
            g_padded = np.pad(grad, (g_ksize // 2, g_ksize // 2), mode="edge")
            smooth_grad = np.convolve(g_padded, g_kernel, mode="valid")[: len(grad)]
        else:
            smooth_grad = grad

        # Find steepest transition (largest absolute gradient)
        pos = int(np.argmax(np.abs(smooth_grad)))
        return s0 + pos

    prev_near, prev_far = prev_long_edges
    near = _search_local(prev_near)
    far = _search_local(prev_far)

    # 5. Don't make the aspect ratio worse than the input
    old_span = prev_far - prev_near
    old_dev = abs(old_span - target_span)
    new_span = far - near
    new_dev = abs(new_span - target_span)
    if new_dev > old_dev:
        return prev_long_edges

    if far <= near:
        return prev_long_edges
    actual_span = far - near
    if actual_span < target_span * 0.5 or actual_span > target_span * 1.5:
        return prev_long_edges

    # 防止 refine 大幅偏离 preliminary 结果（±20px 或 5% 理论帧宽）
    max_shift = max(20, int(target_span * 0.05))
    if abs(near - prev_near) > max_shift or abs(far - prev_far) > max_shift:
        return prev_long_edges

    # 防止 refine 把边界推到图像边缘（可能包含扫描黑边/白边）
    edge_margin = max(20, int(cross_size * 0.015))
    if (prev_near >= edge_margin and near < edge_margin) or \
       (prev_far <= cross_size - edge_margin and far > cross_size - edge_margin):
        return prev_long_edges
    # 同样禁止 refine 结果本身落在过窄的边缘带内
    if near < edge_margin or far > cross_size - edge_margin:
        return prev_long_edges

    return int(near), int(far)


_LONG_EDGE_CONF_LOW = 0.25
_LONG_EDGE_CONF_HIGH = 0.55


def _long_edge_confidence(arr, is_horizontal, long_edges, cross_size, sample_count=12):
    """Score how cleanly each long edge separates film from film-base.

    Returns (near_conf, far_conf, near_diag, far_diag) where each conf is in
    [0, 1]. Combines two cues:
      - Gradient strength: max |diff| around the edge in the global cross-axis
        projection, normalised against 20% of the projection's P5..P95 range.
      - Along-axis consistency: at `sample_count` evenly spaced positions along
        the scan axis, locate the strongest local gradient near the edge; a
        small std of those positions means the edge is straight and stable.
    Score = 0.6 * gradient_strength + 0.4 * consistency.
    """
    near, far = long_edges
    radius = max(8, int(cross_size * 0.005))

    if is_horizontal:
        proj = arr.mean(axis=1).astype(np.float32)
        scan_size = arr.shape[1]
    else:
        proj = arr.mean(axis=0).astype(np.float32)
        scan_size = arr.shape[1] if not is_horizontal else arr.shape[0]
        # arr.shape == (h, w); when is_horizontal=False the cross axis is x,
        # so projection is per-column (axis=0) and scan size is height.
        scan_size = arr.shape[0]

    proj_range = float(np.percentile(proj, 95) - np.percentile(proj, 5))
    grad_norm = max(proj_range * 0.2, 1e-6)

    def _grad_strength(center: int) -> float:
        lo = max(0, center - radius)
        hi = min(len(proj), center + radius + 1)
        if hi - lo < 3:
            return 0.0
        local = proj[lo:hi]
        return float(np.clip(np.max(np.abs(np.diff(local))) / grad_norm, 0.0, 1.0))

    def _consistency(center: int) -> tuple:
        if center <= 0 or center >= cross_size - 1 or scan_size < sample_count * 4:
            return 0.0, []
        big_lo = max(0, center - 4 * radius)
        big_hi = min(cross_size, center + 4 * radius + 1)
        if big_hi - big_lo < 5:
            return 0.0, []
        sample_positions = np.linspace(
            scan_size * 0.1, scan_size * 0.9, sample_count
        ).astype(int)
        sample_positions = np.clip(sample_positions, 0, scan_size - 1)
        positions: list = []
        for s in sample_positions:
            if is_horizontal:
                strip = arr[big_lo:big_hi, max(0, s - 4):min(arr.shape[1], s + 5)]
                if strip.size == 0:
                    continue
                col = strip.mean(axis=1).astype(np.float32)
            else:
                strip = arr[max(0, s - 4):min(arr.shape[0], s + 5), big_lo:big_hi]
                if strip.size == 0:
                    continue
                col = strip.mean(axis=0).astype(np.float32)
            if len(col) < 3:
                continue
            grad = np.abs(np.diff(col))
            local_peak = big_lo + int(np.argmax(grad))
            positions.append(local_peak)
        if len(positions) < sample_count // 2:
            return 0.0, positions
        std = float(np.std(positions))
        return float(np.clip(1.0 - std / (4 * radius), 0.0, 1.0)), positions

    near_grad = _grad_strength(near)
    far_grad = _grad_strength(far)
    near_cons, near_pos = _consistency(near)
    far_cons, far_pos = _consistency(far)

    near_conf = 0.6 * near_grad + 0.4 * near_cons
    far_conf = 0.6 * far_grad + 0.4 * far_cons
    near_diag = {"grad": round(near_grad, 3), "cons": round(near_cons, 3)}
    far_diag = {"grad": round(far_grad, 3), "cons": round(far_cons, 3)}
    return float(near_conf), float(far_conf), near_diag, far_diag


_ZERO_MARGIN_THRESHOLD = 5
_ZERO_MARGIN_WALK_FRAC = 0.04
_ZERO_MARGIN_HYSTERESIS = 3
_ZERO_MARGIN_BASE_SAMPLE = 4
_ZERO_MARGIN_SIGMA = 3.0

# Gap-edge plateau refinement: walk each gap edge outward until the
# transition gradient drops to a small fraction of its local peak.
# The initial plateau-walk (drop_frac=0.15) places edges early in the
# transition, leaving most of the gradient zone inside frames.
# Walk distance and shift cap scale with the frame pitch (derived from the
# scan-projection length and gap count) so the refinement reaches the end of
# the transition zone at any scan resolution:
#   walk_max  = clamp(int(pitch * 0.05), 30, 400)
#   shift_cap = clamp(int(pitch * 0.04), 25, 300)
_GAP_REFINE_HYSTERESIS = 3
_GAP_REFINE_GRAD_FRAC = 0.15       # threshold = peak_grad * 0.15
_GAP_REFINE_MIN_PEAK = 0.002       # absolute gradient floor — skip flat edges


def _tighten_zero_margin(arr, is_horizontal, long_edges, cross_size):
    """Walk inward from the image edges until frame content begins.

    Samples the outermost rows/columns as a film-base baseline and walks
    toward the image centre until a streak of lines deviates by more than
    3σ (with a floor of 2.0 DN).  Works for both near-zero margins and
    wider film-base strips because it always starts from the physical edge
    rather than from the current crop boundary.
    """
    near, far = long_edges
    walk_max = max(8, int(cross_size * _ZERO_MARGIN_WALK_FRAC))
    sample = _ZERO_MARGIN_BASE_SAMPLE

    def _line_mean(idx: int) -> float:
        if is_horizontal:
            if idx < 0 or idx >= arr.shape[0]:
                return 0.0
            return float(arr[idx, :].mean())
        else:
            if idx < 0 or idx >= arr.shape[1]:
                return 0.0
            return float(arr[:, idx].mean())

    def _walk_from_edge(edge: int, direction: int, current_edge: int) -> int:
        # Sample pure film-base from the outermost rows/columns.
        if direction == 1:  # inward from the top/left edge
            base_indices = list(range(sample))
        else:  # inward from the bottom/right edge
            base_indices = list(range(cross_size - sample, cross_size))
        base_means = np.array([_line_mean(i) for i in base_indices], dtype=np.float32)
        base_mean = float(base_means.mean())
        base_std = float(base_means.std())
        threshold = max(_ZERO_MARGIN_SIGMA * base_std, 2.0)
        out_streak = 0
        result = current_edge
        found = False
        for step in range(sample, walk_max):
            idx = edge + step * direction
            if idx < 0 or idx >= cross_size:
                break
            m = _line_mean(idx)
            diff = abs(m - base_mean)
            is_out = diff > threshold
            if is_out:
                out_streak += 1
                if out_streak >= _ZERO_MARGIN_HYSTERESIS:
                    result = idx - (out_streak - 1) * direction
                    found = True
                    break
            else:
                out_streak = 0
        if not found:
            return current_edge
        return result

    new_near = _walk_from_edge(0, 1, near)
    new_far = _walk_from_edge(cross_size - 1, -1, far)

    # The walk finds the film-base / content transition from the physical
    # edge.  It must ONLY tighten the crop — never expand it toward the
    # edge, because the walk can be fooled by film-base brightness bumps
    # or scan artefacts that look like a transition but are still inside
    # the margin.  Cap the move at 5 % of the cross dimension.
    max_shift = max(20, int(cross_size * 0.05))
    if new_near < near or abs(new_near - near) > max_shift:
        new_near = near
    if new_far > far or abs(new_far - far) > max_shift:
        new_far = far

    if new_near >= new_far:
        return long_edges
    return int(new_near), int(new_far)


def _refine_gap_edges_to_plateau(arr, is_horizontal, gap_edges, long_edges,
                                  cross_size, mode):
    """Refine gap edges by absorbing the transition zone into the gap.

    The initial plateau-walk (``drop_frac = 0.15``) places edges early in
    the gap-to-frame transition.  This leaves most of the gradient zone
    inside adjacent frames, causing visible bleed.  Here we look at the
    *gradient* of the scan projection: the transition zone has a sharp
    gradient peak, while frame content is comparatively flat.  We walk
    each edge outward past the local gradient peak until the gradient
    drops to a small fraction (``_GAP_REFINE_GRAD_FRAC``) of that peak
    for ``_GAP_REFINE_HYSTERESIS`` consecutive rows.

    Parameters
    ----------
    arr : ndarray
        Original-resolution grayscale image (uint8).
    is_horizontal : bool
        Film strips run horizontally (scan axis = x).
    gap_edges : list[(le, re)]
        Current gap edges in scan-axis coordinates.
    long_edges : (near, far)
        Cross-axis bounds.
    cross_size : int
        Size of the cross axis (height if horizontal, width if not).
    mode : {"peak", "valley"}
        Gap polarity (ignored — gradient is sign-agnostic).

    Returns
    -------
    list[(le, re)]
        Refined gap edges (may be identical to input if no walk was needed).
    """
    if not gap_edges or cross_size <= 0:
        return gap_edges

    near, far = long_edges
    if near >= far:
        near, far = 0, cross_size

    # Compute scan projection limited to the long-edge band.
    if is_horizontal:
        scan_projection = np.mean(arr[near:far, :], axis=0) / 255.0
    else:
        scan_projection = np.mean(arr[:, near:far], axis=1) / 255.0

    n = len(scan_projection)

    # First derivative (central differences) + light smoothing.
    grad = np.zeros_like(scan_projection)
    grad[1:-1] = np.abs(scan_projection[2:] - scan_projection[:-2]) / 2.0
    grad[0] = abs(scan_projection[1] - scan_projection[0])
    grad[-1] = abs(scan_projection[-1] - scan_projection[-2])
    smooth_k = np.ones(5) / 5.0
    grad = np.convolve(grad, smooth_k, mode="same")

    # Scale walk window and shift cap with the frame pitch so wide
    # high-resolution transitions are reachable.
    pitch = n / (len(gap_edges) + 1)
    walk_max = max(30, min(400, int(pitch * 0.05)))
    shift_cap = max(25, min(300, int(pitch * 0.04)))
    hysteresis = _GAP_REFINE_HYSTERESIS
    grad_frac = _GAP_REFINE_GRAD_FRAC
    min_peak = _GAP_REFINE_MIN_PEAK

    refined = []
    for i, (le, re) in enumerate(gap_edges):
        if re <= le:
            refined.append((le, re))
            continue

        new_le, new_re = le, re

        # ---- left edge: search [le - walk_max, le] ---------------------
        left_win_start = max(0, le - walk_max)
        left_grad_win = grad[left_win_start:le]
        if len(left_grad_win) > 0:
            peak_rel = int(np.argmax(left_grad_win))
            peak_idx = left_win_start + peak_rel
            peak_val = float(left_grad_win[peak_rel])
            if peak_val >= min_peak:
                threshold = peak_val * grad_frac
                streak = 0
                for idx in range(peak_idx - 1, max(-1, peak_idx - 1 - walk_max), -1):
                    if grad[idx] <= threshold:
                        streak += 1
                        if streak >= hysteresis:
                            candidate = idx + streak - 1
                            if le - candidate <= shift_cap:
                                new_le = candidate
                            break
                    else:
                        streak = 0

        # ---- right edge: search [re, re + walk_max] --------------------
        right_win_end = min(n, re + walk_max)
        right_grad_win = grad[re:right_win_end]
        if len(right_grad_win) > 0:
            peak_rel = int(np.argmax(right_grad_win))
            peak_idx = re + peak_rel
            peak_val = float(right_grad_win[peak_rel])
            if peak_val >= min_peak:
                threshold = peak_val * grad_frac
                streak = 0
                for idx in range(peak_idx + 1, min(n, peak_idx + 1 + walk_max)):
                    if grad[idx] <= threshold:
                        streak += 1
                        if streak >= hysteresis:
                            candidate = idx - streak + 1
                            if candidate - re <= shift_cap:
                                new_re = candidate
                            break
                    else:
                        streak = 0

        # Prevent edges from crossing adjacent frames.
        if i > 0:
            prev_re = refined[-1][1]
            new_le = max(new_le, prev_re + 1)
        new_re = max(new_re, new_le + 1)

        refined.append((int(new_le), int(new_re)))

    return refined


_FRAME_CONFIDENCE_REVIEW_THRESHOLD = 0.55


def _frame_confidence(frame, aspect_ratio, is_horizontal, gap_shape_score, near_conf, far_conf):
    """Combine three independent quality signals into a single 0-1 score.

    Components (weighted sum):
      aspect_residual (0.5) — frame ratio vs. requested aspect_ratio
      gap_shape       (0.25) — chosen-mode gap-shape validation score
      edge_strength   (0.25) — average long-edge gradient confidence
    """
    fw = frame["right"] - frame["left"]
    fh = frame["bottom"] - frame["top"]
    if fw <= 0 or fh <= 0:
        return 0.0
    actual = max(fw, fh) / min(fw, fh)
    rel_err = abs(actual - aspect_ratio) / aspect_ratio if aspect_ratio > 0 else 1.0
    aspect_score = max(0.0, 1.0 - rel_err / 0.5)  # 0 at 50% off, 1 at perfect
    gap_norm = max(0.0, min(1.0, (gap_shape_score + 0.05) / 0.30))
    edge_score = max(0.0, min(1.0, (near_conf + far_conf) / 2.0))
    return 0.5 * aspect_score + 0.25 * gap_norm + 0.25 * edge_score


def _detect_scan_edge(
    proj,
    mode="peak",
    expected_frames=6,
    from_end=False,
    max_border_ratio: float = 0.05,
):
    """Detect scan-edge / leader/trailer before first or after last frame.

    Uses gradient-based detection for sharp flat borders, with a brightness-
    percentile fallback for gradual vignetting at the film edge.

    ``max_border_ratio`` caps how much of the scan a detected border may
    span (default 5 %, matching the 135 sprocket-strip callers whose
    "borders" are narrow scanner edges).  The 120 pipeline passes a larger
    ratio because a roll scan can carry a physically long bright leader or
    trailer; the default keeps the 135 behaviour bit-for-bit identical.
    """
    scan_size = len(proj)
    pstep = scan_size / expected_frames
    search_end = max(30, int(scan_size * 0.05), int(pstep * 0.2))

    if from_end:
        sub = proj[-search_end:]
    else:
        sub = proj[:search_end]

    if len(sub) < 5:
        return None

    # Compute brightness gradient
    grad = np.abs(np.diff(sub))

    # Dynamic threshold: 1.5x median gradient, floor at 0.002
    noise_floor = float(np.percentile(grad, 50))
    threshold = max(noise_floor * 1.5, 0.002)

    # Maximum reasonable border width
    max_border = max(5, int(scan_size * max_border_ratio))

    def _has_significant_gradient(idx):
        """Require at least 2 neighbouring points above threshold (denoising)."""
        if grad[idx] <= threshold:
            return False
        neighbours = 1
        for j in (idx - 1, idx + 1):
            if 0 <= j < len(grad) and grad[j] > threshold:
                neighbours += 1
        return neighbours >= 2

    pos = None
    if from_end:
        for i in range(len(grad) - 1, -1, -1):
            if _has_significant_gradient(i):
                pos = scan_size - search_end + i + 1
                border_width = scan_size - pos
                if border_width > max_border:
                    pos = None
                break
    else:
        for i in range(len(grad)):
            if _has_significant_gradient(i):
                if i + 1 > max_border:
                    pos = None
                else:
                    pos = i + 1
                break

    # Verify border flatness (gradient method succeeds only on truly flat borders)
    if pos is not None:
        if from_end:
            border = proj[pos:]
        else:
            border = proj[:pos]
        mid_start = min(search_end, int(scan_size * 0.2))
        mid_end = max(scan_size - search_end, int(scan_size * 0.8))
        if mid_end > mid_start:
            mid_std = float(np.std(proj[mid_start:mid_end]))
            mid_mean = float(np.median(proj[mid_start:mid_end]))
        else:
            mid_std = 0.01
            mid_mean = 0.3
        border_std = float(np.std(border)) if len(border) > 1 else 0.0
        border_len = len(border)
        border_mean = float(np.mean(border)) if border_len > 0 else mid_mean
        # Standard flatness for long borders
        if border_len >= 10 and border_std < mid_std * 0.5:
            return pos
        # Short borders at image edge are common; accept if reasonably flat and dark
        if 3 <= border_len < 10 and border_std < mid_std * 0.8 and border_mean < mid_mean * 0.5:
            return pos
        if border_len < 3 and border_mean < mid_mean * 0.5:
            return pos
        # Bright-edge scan (overexposed scanner edge) — common on film strips scanned flush
        if border_mean > mid_mean * 1.15 and border_std < mid_std * 0.5:
            # Extend cut to where brightness normalises (drops below 1.1x mid_mean)
            search_limit = min(100, search_end)
            if from_end:
                # Search inward from pos toward scan_size - search_limit
                for i in range(pos, max(scan_size - search_limit, pos - search_limit), -1):
                    if proj[i] < mid_mean * 1.1:
                        return i
                return scan_size - search_limit
            else:
                for i in range(pos, search_limit):
                    if proj[i] < mid_mean * 1.1:
                        return i
                return search_limit
        pos = None  # gradient result rejected, will fallback

    # Fallback: brightness percentile (handles gradual vignetting)
    mid_start = min(search_end, int(scan_size * 0.2))
    mid_end = max(scan_size - search_end, int(scan_size * 0.8))
    if mid_end > mid_start:
        content_p5 = float(np.percentile(proj[mid_start:mid_end], 5))
    else:
        content_p5 = 0.05

    if from_end:
        for i in range(scan_size - 1, -1, -1):
            if proj[i] > content_p5:
                return i + 1
    else:
        for i in range(scan_size):
            if proj[i] > content_p5:
                return i
    return None


def _thumbnail_gaps(edges, scale, size):
    """Keep one pixel per frame, then reserve pixels for the widest real gaps."""
    scaled = [(int(a * scale), int(b * scale)) for a, b in edges]
    frames = len(edges) + 1
    if scale >= 1 or size < frames:
        return scaled
    positive = [i for i, (a, b) in enumerate(edges) if b > a]
    positive.sort(key=lambda i: edges[i][1] - edges[i][0], reverse=True)
    reserved = set(positive[:size - frames])
    remaining = frames + len(reserved)
    cursor = 0
    for i, (left, right) in enumerate(scaled):
        remaining -= 1
        left = min(max(cursor + 1, left), size - remaining)
        width = int(i in reserved)
        remaining -= width
        right = min(max(left + width, right), size - remaining)
        scaled[i] = (left, right)
        cursor = right
    return scaled


def _fit_thumbnail_frames(frames, gaps, horizontal, width, height):
    """Aspect fitting rounds again. Keep preview pixels inside their frame slots."""
    size, cross = (width, height) if horizontal else (height, width)
    start, end = ("left", "right") if horizontal else ("top", "bottom")
    near, far = ("top", "bottom") if horizontal else ("left", "right")
    for i, frame in enumerate(frames):
        lo = gaps[i - 1][1] if i else 0
        hi = gaps[i][0] if i < len(gaps) else size
        if hi <= lo:
            # Fewer pixels than frames: adjacent frames must share a pixel.
            lo = min(max(lo, 0), size - 1)
            hi = lo + 1
        frame[start] = min(max(frame[start], lo), hi - 1)
        frame[end] = min(max(frame[end], frame[start] + 1), hi)
        frame[near] = min(max(frame[near], 0), cross - 1)
        frame[far] = min(max(frame[far], frame[near] + 1), cross)


def build_frames(
    gap_edges,
    width,
    height,
    is_horizontal=True,
    long_edges=None,
    first_offset=0,
    last_offset=None,
):
    """Build per-frame coordinate dicts from gap edges."""
    frames = []
    n = len(gap_edges)
    if last_offset is None:
        last_offset = width if is_horizontal else height

    for i in range(n + 1):
        if is_horizontal:
            left = first_offset if i == 0 else gap_edges[i - 1][1]
            right = last_offset if i == n else gap_edges[i][0]
            left = max(0, min(left, width - 1))
            right = max(left + 1, min(right, width))
            if long_edges is not None and long_edges != (0, 0):
                top, bottom = long_edges
            else:
                top, bottom = 0, height
            top = max(0, min(top, height - 1))
            bottom = max(top + 1, min(bottom, height))
            frame_width = right - left
        else:
            top = first_offset if i == 0 else gap_edges[i - 1][1]
            bottom = last_offset if i == n else gap_edges[i][0]
            top = max(0, min(top, height - 1))
            bottom = max(top + 1, min(bottom, height))
            if long_edges is not None and long_edges != (0, 0):
                left, right = long_edges
            else:
                left, right = 0, width
            left = max(0, min(left, width - 1))
            right = max(left + 1, min(right, width))
            frame_width = bottom - top

        frames.append(
            {
                "index": i + 1,
                "top": top,
                "bottom": bottom,
                "left": left,
                "right": right,
                "relativeTop": round(top / height, 6) if height > 0 else 0.0,
                "relativeBottom": round(bottom / height, 6) if height > 0 else 1.0,
                "relativeLeft": round(left / width, 6) if width > 0 else 0.0,
                "relativeRight": round(right / width, 6) if width > 0 else 1.0,
                "frameWidth": frame_width,
            }
        )
    return frames


def _validate_gap_shape(proj, boundaries, mode="peak", check_radius=40):
    """Score how well the boundary positions match the expected gap shape.

    In *peak* mode a real film gap is a bright stripe flanked by darker
    frame content, so the projection at the boundary centre should be
    higher than its local neighbourhood.  In *valley* mode the opposite
    holds.  Returns a positive score (higher = better match); negative
    values indicate anti-correlation (the opposite mode is a better fit).
    """
    if len(boundaries) < 3:
        return 0.0
    # Frame pitch derived from the projection; content windows sit at
    # mid-frame (≈0.35p–0.55p away from each gap centre) so they sample true
    # frame interior regardless of scan resolution or gap width.
    pitch = len(proj) / (len(boundaries) - 1)
    scores = []
    for b in boundaries[1:-1]:
        # Centre: small window around the boundary (the gap itself)
        centre = proj[max(0, b - 5):min(len(proj), b + 6)]
        if len(centre) < 3:
            continue
        centre_mean = float(np.mean(centre))

        # Frame content: mid-frame windows, clipped to the projection.
        left_lo = max(0, int(round(b - 0.55 * pitch)))
        left_hi = max(left_lo, min(len(proj), int(round(b - 0.35 * pitch))))
        right_lo = max(0, min(len(proj), int(round(b + 0.35 * pitch))))
        right_hi = max(right_lo, min(len(proj), int(round(b + 0.55 * pitch))))
        left_region = proj[left_lo:left_hi]
        right_region = proj[right_lo:right_hi]

        frame_means = []
        if len(left_region) > 0:
            frame_means.append(float(np.mean(left_region)))
        if len(right_region) > 0:
            frame_means.append(float(np.mean(right_region)))

        if not frame_means:
            continue

        frame_mean = float(np.mean(frame_means))
        if mode == "peak":
            scores.append(centre_mean - frame_mean)
        else:
            scores.append(frame_mean - centre_mean)
    return float(np.mean(scores)) if scores else 0.0


def _analyze_single_config(smoothed, scan_size, expected_frames, cleanup_scale):
    """Quick evaluation of one frame-count configuration."""
    # Valley path
    valley_peaks = _find_local_peaks(smoothed, "valley")
    valley_bounds_raw = find_boundaries(smoothed, expected_frames, scan_size, "valley")
    valley_bounds = _enforce_boundary_consistency(
        valley_bounds_raw, valley_peaks, scan_size, expected_frames
    )
    valley_edges = gap_edges_from_boundaries(smoothed, valley_bounds, expected_frames, scan_size, "valley", cleanup_scale)
    # P1-1: joint pairwise re-fit (displacement + frame-width consistency).
    valley_edges = _refine_boundary_pairs(smoothed, valley_edges, expected_frames, scan_size, "valley")
    valley_variance = evaluate_uniformity([0] + [e for pair in valley_edges for e in pair] + [scan_size])

    # Peak path
    peak_peaks = _find_local_peaks(smoothed, "peak")
    peak_bounds_raw = find_boundaries(smoothed, expected_frames, scan_size, "peak")
    peak_bounds = _enforce_boundary_consistency(
        peak_bounds_raw, peak_peaks, scan_size, expected_frames
    )
    peak_edges = gap_edges_from_boundaries(smoothed, peak_bounds, expected_frames, scan_size, "peak", cleanup_scale)
    peak_edges = _refine_boundary_pairs(smoothed, peak_edges, expected_frames, scan_size, "peak")
    peak_variance = evaluate_uniformity([0] + [e for pair in peak_edges for e in pair] + [scan_size])

    return valley_edges, valley_variance, peak_edges, peak_variance


def _compute_frame_width_cv(edges, scan_size):
    """Coefficient of variation for frame widths; penalises over-segmentation."""
    boundaries = [0]
    for le, re in edges:
        if re < le:
            return float("inf")
        boundaries.append(le)
        boundaries.append(re)
    boundaries.append(scan_size)
    frame_widths = [boundaries[i + 1] - boundaries[i] for i in range(0, len(boundaries) - 1, 2)]
    if not frame_widths or any(w <= 0 for w in frame_widths):
        return float("inf")
    mean_w = np.mean(frame_widths)
    std_w = np.std(frame_widths)
    return std_w / mean_w if mean_w > 0 else float("inf")


_KNOWN_FORMAT_RATIOS = KNOWN_ASPECT_RATIOS
_AUTO_ASPECT_SNAP_TOLERANCE = 0.12


def _auto_aspect_ratio(chosen_edges, long_edges, scan_size, cross_size):
    """Estimate the long/short aspect ratio from detected frames.

    Returns (resolved_ratio, raw_ratio). resolved_ratio snaps to the nearest
    known format (1.0, 7/6, 5/4, 3/2) when within 12% relative deviation;
    otherwise equals raw_ratio. Falls back to (3/2, None) when geometry is
    degenerate.
    """
    if not chosen_edges or long_edges is None:
        return 3 / 2, None
    cross_span = long_edges[1] - long_edges[0]
    if cross_span <= 0 or cross_size <= 0:
        return 3 / 2, None

    boundaries = [0]
    for le, re in chosen_edges:
        boundaries.append(le)
        boundaries.append(re)
    boundaries.append(scan_size)
    frame_widths = [
        boundaries[i + 1] - boundaries[i]
        for i in range(0, len(boundaries) - 1, 2)
    ]
    frame_widths = [w for w in frame_widths if w > 0]
    if len(frame_widths) < 2:
        return 3 / 2, None
    if len(frame_widths) >= 4:
        frame_widths = frame_widths[1:-1]
    median_scan = float(np.median(frame_widths))
    if median_scan <= 0:
        return 3 / 2, None

    raw_ratio = median_scan / cross_span
    best = min(_KNOWN_FORMAT_RATIOS, key=lambda r: abs(raw_ratio - r) / r)
    if abs(raw_ratio - best) / best <= _AUTO_ASPECT_SNAP_TOLERANCE:
        return best, raw_ratio
    return raw_ratio, raw_ratio


def _gap_quality_score(proj, gap_edges, mode="peak"):
    """Score how real each gap looks compared to adjacent frame content.

    For peak mode (negative film) gaps should be brighter than frames.
    For valley mode (positive film) gaps should be darker.  Returns the
    mean relative brightness difference; negative values mean the gaps
    look like frame content rather than real gaps.
    """
    if not gap_edges:
        return 0.0
    # Frame pitch derived from the projection; reference content is sampled
    # at mid-frame (≈0.35p–0.55p beyond each gap edge) so bright halos or
    # light bleed ringing a gap cannot masquerade as frame content.
    pitch = len(proj) / (len(gap_edges) + 1)
    scores = []
    for le, re in gap_edges:
        if re <= le:
            scores.append(-1.0)
            continue
        gap_mean = float(np.mean(proj[le:re]))
        left_lo = max(0, int(round(le - 0.55 * pitch)))
        left_hi = max(left_lo, int(round(le - 0.35 * pitch)))
        right_lo = min(len(proj), int(round(re + 0.35 * pitch)))
        right_hi = max(right_lo, min(len(proj), int(round(re + 0.55 * pitch))))
        frame_means = []
        if left_hi > left_lo:
            frame_means.append(float(np.mean(proj[left_lo:left_hi])))
        if right_hi > right_lo:
            frame_means.append(float(np.mean(proj[right_lo:right_hi])))
        if not frame_means:
            scores.append(0.0)
            continue
        frame_mean = float(np.mean(frame_means))
        if frame_mean <= 0:
            scores.append(0.0)
            continue
        rel = (gap_mean - frame_mean) / frame_mean
        if mode == "valley":
            rel = -rel
        scores.append(rel)
    return float(np.mean(scores)) if scores else 0.0


def _auto_detect_frames(smoothed, scan_size, cleanup_scale, max_frames=12):
    """Auto-detect best frame count (2..max_frames).

    Returns ``(best_frames, best_result, failed)``.  ``failed`` is True when
    no configuration is trustworthy (runaway score, no result, or the winning
    configuration's mean gap quality is non-positive), in which case the
    caller must surface an explicit review fuse instead of silently falling
    back to a default frame count.
    """
    best_frames = 6
    best_score = float("inf")
    best_result = None
    best_mean_quality = 0.0
    for ef in range(2, max_frames + 1):
        ve, vv, pe, pv = _analyze_single_config(smoothed, scan_size, ef, cleanup_scale)
        # Prefer the mode whose gap shape better matches the data
        peak_shape = _validate_gap_shape(smoothed, [0] + [(le + re) // 2 for le, re in pe] + [scan_size], "peak")
        valley_shape = _validate_gap_shape(smoothed, [0] + [(le + re) // 2 for le, re in ve] + [scan_size], "valley")
        if peak_shape > 0 and valley_shape <= 0:
            chosen_edges, chosen_var, chosen_mode = pe, pv, "peak"
        elif valley_shape > 0 and peak_shape <= 0:
            chosen_edges, chosen_var, chosen_mode = ve, vv, "valley"
        elif pv < vv:
            chosen_edges, chosen_var, chosen_mode = pe, pv, "peak"
        else:
            chosen_edges, chosen_var, chosen_mode = ve, vv, "valley"
        fallback_count = sum(1 for le, re in chosen_edges if le == re)
        cv = _compute_frame_width_cv(chosen_edges, scan_size)
        cv_penalty = max(0.0, cv - 0.10) * 2.0
        fallback_penalty = fallback_count * 1.5
        # Penalise configurations where the detected gaps don't look like
        # real film-base gaps (too similar in brightness to frame content).
        gap_qualities = []
        for le, re in chosen_edges:
            if re <= le:
                gap_qualities.append(-1.0)
                continue
            gap_mean = float(np.mean(smoothed[le:re]))
            left_mean = float(np.mean(smoothed[max(0, le - 200):le]))
            right_mean = float(np.mean(smoothed[re:min(len(smoothed), re + 200)]))
            frame_mean = (left_mean + right_mean) / 2.0
            if frame_mean <= 0:
                gap_qualities.append(0.0)
                continue
            rel = (gap_mean - frame_mean) / frame_mean
            if chosen_mode == "valley":
                rel = -rel
            gap_qualities.append(rel)

        mean_quality = float(np.mean(gap_qualities)) if gap_qualities else 0.0
        min_quality = float(np.min(gap_qualities)) if gap_qualities else 0.0
        # Mean quality penalises weak gaps overall; min quality catches
        # fake gaps that are hidden by averaging with a few real ones.
        quality_penalty = max(0.0, 0.15 - mean_quality) * 5.0
        min_quality_penalty = max(0.0, 0.20 - min_quality) * 3.0
        # Very narrow gaps are usually detection artefacts, not real sprocket holes.
        min_gap_width = max(15, int(scan_size / ef * 0.003))
        narrow_penalty = sum(1 for le, re in chosen_edges if re - le < min_gap_width) * 1.5
        score = chosen_var * (1.0 + cv_penalty + fallback_penalty + quality_penalty + min_quality_penalty + narrow_penalty)
        if score < best_score:
            best_score = score
            best_frames = ef
            best_result = (ve, vv, pe, pv)
            best_mean_quality = mean_quality
    failed = (
        best_score > 1e8
        or best_result is None
        or best_mean_quality <= 0
    )
    if best_score > 1e8 or best_result is None:
        best_frames = 6
    if best_result is None:
        best_result = _analyze_single_config(smoothed, scan_size, 6, cleanup_scale)
    return best_frames, best_result, failed


# ------------------------------------------------------------------
# 120 medium-format branch (standalone, does not touch 135 pipeline)
# ------------------------------------------------------------------

_MEDIUM_FORMAT_CODES = MEDIUM_FORMAT_CODES


def _should_use_120(
    width: int,
    height: int,
    expected_frames: int,
    film_format: Optional[str],
    signal: Optional[dict] = None,
):
    """Compatibility name for the canonical medium-format route policy."""
    return should_use_medium_format(width, height, expected_frames, film_format, signal=signal)


def _probe_routing_signal(
    arr: np.ndarray,
    is_horizontal: bool,
) -> Optional[dict]:
    """Lightweight projection probe for P1-5 signal routing.

    Runs the shared auto frame-count detection on the mean scan-axis
    projection and packages geometry / gap-quality features:

      * ``estimated_frames`` / ``gap_quality`` — detection trust;
      * ``pitch`` — scan_size / estimated_frames;
      * ``cross_span`` — detected film cross-axis span;
      * ``median_gap`` / ``gap_to_pitch`` — gap structure;
      * ``implied_frame_ratio`` — pitch / cross_span, the frame-geometry
        cue that distinguishes a 120 registry ratio from 135's 3:2.

    Returns None when the probe is untrustworthy (auto-detect failed, no
    usable gap polarity, or the gap signal is weak) — the caller must then
    keep the legacy geometric routing conclusion.

    The probe reuses ``_detect_120_gaps`` (gradient-projection stage 1 +
    double-peak stage 2) rather than the sprocket-oriented 135 auto-detect:
    the 135 scorer is tuned for wide 135 gaps and miscounts the narrow
    sprocket-free gaps that dominate both misroute cases, while the 120
    scorer measures exactly the pitch/regularity features the router needs.
    """
    h, w = arr.shape
    scan_size = w if is_horizontal else h
    if scan_size < 100 or min(w, h) < 8:
        return None
    try:
        edges, (near, far), best_n, bright_proj, _fc, _lc = _detect_120_gaps(
            arr, is_horizontal, expected_frames_hint=None, film_format=None
        )
    except Exception:
        return None
    if best_n < 2 or len(edges) != best_n - 1 or not edges:
        return None
    gap_quality = max(
        _gap_quality_score(bright_proj, edges, "peak"),
        _gap_quality_score(bright_proj, edges, "valley"),
    )
    if gap_quality <= 0.08:
        # Weak / mushy gap signal — not evidence for either pipeline.
        return None

    cross_span = far - near
    if cross_span < 8:
        return None
    pitch = scan_size / best_n
    gap_widths = [re - le for le, re in edges if re > le]
    median_gap = float(np.median(gap_widths)) if gap_widths else 0.0
    return {
        "estimated_frames": int(best_n),
        "gap_quality": round(float(gap_quality), 4),
        "pitch": float(pitch),
        "cross_span": int(cross_span),
        "median_gap": median_gap,
        "gap_to_pitch": round(median_gap / pitch, 4) if pitch > 0 else 0.0,
        "implied_frame_ratio": float(pitch) / float(cross_span),
    }


def _detect_120_film_region(arr: np.ndarray, is_horizontal: bool):
    """Detect film strip boundaries for 120 using cross-axis variance."""
    # Use 10th percentile instead of 25th: the 25th percentile is too
    # aggressive and cuts off low-texture frame areas (sky, water) on the
    # right edge of 120 scans.  10th catches almost the full film width
    # while still excluding extreme scan margins.
    if is_horizontal:
        row_var = np.var(arr.astype(np.float32), axis=1)
        film_rows = np.where(row_var > np.percentile(row_var, 10))[0]
        if len(film_rows):
            return int(film_rows[0]), int(film_rows[-1] + 1)
        return 0, arr.shape[0]
    else:
        col_var = np.var(arr.astype(np.float32), axis=0)
        film_cols = np.where(col_var > np.percentile(col_var, 10))[0]
        if len(film_cols):
            return int(film_cols[0]), int(film_cols[-1] + 1)
        return 0, arr.shape[1]


def _refine_120_gap_edges_multiband(
    arr: np.ndarray,
    is_horizontal: bool,
    gap_edges,
    pitch: float,
    film_region,
):
    """Refine each gap from three independent cross-axis intensity bands.

    A strong scene edge can dominate the full-strip projection. Splitting the
    film into three bands and taking the median edge position requires support
    from more than one part of the frame while preserving real per-gap widths.
    """
    if not gap_edges or pitch <= 0:
        return gap_edges

    scan_size = arr.shape[1] if is_horizontal else arr.shape[0]
    near, far = film_region
    if far - near < 3:
        return gap_edges

    band_bounds = np.linspace(near, far, 4, dtype=int)
    search_half = max(80, int(pitch * 0.08))
    center_guard = max(8, int(pitch * 0.005))
    min_width = max(20, int(pitch * 0.01))
    max_width = max(min_width + 1, int(pitch * 0.18))
    max_spread = max(20, int(pitch * 0.06))
    refined = []

    # PERF-OPT-001: each band projection/gradient is gap-independent, so
    # compute the three once instead of once per gap (11 gaps on a 120
    # roll).  uint8 uses the native float32-accumulation mean, bit-equal
    # to the legacy astype(float32) mean; other dtypes keep the old path.
    band_gradients = []
    for band_index in range(3):
        band_near = int(band_bounds[band_index])
        band_far = int(band_bounds[band_index + 1])
        if band_far <= band_near:
            band_gradients.append(None)
            continue
        if arr.dtype == np.uint8:
            if is_horizontal:
                projection = arr[band_near:band_far, :].mean(axis=0, dtype=np.float32)
            else:
                projection = arr[:, band_near:band_far].mean(axis=1, dtype=np.float32)
        elif is_horizontal:
            projection = np.mean(arr[band_near:band_far, :].astype(np.float32), axis=0)
        else:
            projection = np.mean(arr[:, band_near:band_far].astype(np.float32), axis=1)
        band_gradients.append(np.abs(np.diff(projection, prepend=projection[0])))

    for original_left, original_right in gap_edges:
        center = (original_left + original_right) // 2
        left_positions = []
        right_positions = []

        for band_index in range(3):
            gradient = band_gradients[band_index]
            if gradient is None:
                continue

            left_start = max(0, center - search_half)
            left_end = max(left_start, center - center_guard)
            right_start = min(scan_size, center + center_guard)
            right_end = min(scan_size, center + search_half)
            if left_end <= left_start or right_end <= right_start:
                continue

            left_positions.append(
                left_start + int(np.argmax(gradient[left_start:left_end]))
            )
            right_positions.append(
                right_start + int(np.argmax(gradient[right_start:right_end]))
            )

        if len(left_positions) < 2 or len(right_positions) < 2:
            refined.append((original_left, original_right))
            continue

        left = int(np.median(left_positions))
        right = int(np.median(right_positions))
        width = right - left
        positions_consistent = (
            max(left_positions) - min(left_positions) <= max_spread
            and max(right_positions) - min(right_positions) <= max_spread
        )
        if positions_consistent and min_width <= width <= max_width:
            refined.append((left, right))
        else:
            refined.append((original_left, original_right))

    return refined


def _refine_135_gap_edges_multiband(
    arr: np.ndarray,
    is_horizontal: bool,
    gap_edges,
    pitch: float,
    film_region,
):
    """Three-band median consensus for the 135 pipeline (P1-2).

    Generalises the 120 three-band idea: ``_analyze_single_config`` only sees
    a 1D projection, so a single-band artefact (a scratch, hair or stain that
    exists in just one cross-axis band) can drag the edge found by the
    full-height projection.  Here each gap edge is re-located independently
    in three cross-axis bands of the film strip and combined by median, so
    the polluted band is outvoted by the two clean bands.

    Per-band edge semantics deliberately mirror ``_refine_gap_edges_to_plateau``
    (gradient peak → walk outward until the gradient drops to
    ``_GAP_REFINE_GRAD_FRAC`` of the peak with hysteresis), NOT the raw
    gradient-argmax used by the 120 version: the 135 baseline edges are
    anchored at the *end* of the transition zone, and on real scans with wide
    transitions the argmax lands systematically ~15–20 px earlier, which would
    regress the 135 truth fixtures.  Median-of-tails stays within a few px of
    the full-band result on clean strips and only bites when one band
    disagrees.

    ``film_region`` is the cross-axis band to split into thirds; the caller
    passes the detected 135 long edges (available at that point in
    ``analyze_image`` and more faithful than the full height).  Degenerate
    regions or bands keep the input edge unchanged.
    """
    if not gap_edges or pitch <= 0:
        return gap_edges

    scan_size = arr.shape[1] if is_horizontal else arr.shape[0]
    near, far = film_region
    if far - near < 3:
        return gap_edges

    band_bounds = np.linspace(near, far, 4, dtype=int)
    # Window around the *current* edge (not the gap centre): the input edges
    # are already plateau-refined, so only a local re-vote is wanted.  The
    # window is outward-biased: a plateau artefact drags the naive edge
    # *inward*, so the true edge lies outward of the input.  The inward side
    # gets only a small guard — a symmetric wide window can capture the gap's
    # *opposite* edge gradient (observed on real scans when search_half
    # exceeds the gap half-width) and jump the vote across the whole gap.
    search_half = max(30, int(pitch * 0.05))
    in_guard = max(8, int(pitch * 0.005))
    walk_max = max(30, min(400, int(pitch * 0.05)))
    max_move = max(25, min(300, int(pitch * 0.04)))
    min_width = max(6, int(pitch * 0.004))
    max_width = max(min_width + 1, int(pitch * 0.14))
    # Acceptance guards: the bands must agree with each other (a single-band
    # artefact scatters the votes; frame-texture gradients on real scans can
    # win the argmax in two bands ~200+ px away, which must be rejected), and
    # the consensus must disagree with the input by more than a deadzone —
    # per-band tail-walks have a small systematic bias vs the full-band walk
    # on wide real transitions, and the 135 input edges are already
    # truth-anchored, so sub-deadzone "corrections" are pure regression.
    spread_limit = max(8, int(pitch * 0.003))
    deadzone = max(8, int(pitch * 0.002))
    grad_frac = _GAP_REFINE_GRAD_FRAC
    hysteresis = _GAP_REFINE_HYSTERESIS
    min_peak = _GAP_REFINE_MIN_PEAK
    smooth_k = np.ones(5) / 5.0

    band_grads = []
    for b in range(3):
        bn, bf = int(band_bounds[b]), int(band_bounds[b + 1])
        if bf <= bn:
            band_grads.append(None)
            continue
        if is_horizontal:
            proj = np.mean(arr[bn:bf, :].astype(np.float32), axis=0) / 255.0
        else:
            proj = np.mean(arr[:, bn:bf].astype(np.float32), axis=1) / 255.0
        grad = np.zeros_like(proj)
        grad[1:-1] = np.abs(proj[2:] - proj[:-2]) / 2.0
        if len(proj) > 1:
            grad[0] = abs(proj[1] - proj[0])
            grad[-1] = abs(proj[-1] - proj[-2])
        band_grads.append(np.convolve(grad, smooth_k, mode="same"))

    def _band_edge(grad, edge, direction):
        """Tail-walk one edge in one band; None when unsupported."""
        if grad is None:
            return None
        n = len(grad)
        if direction < 0:
            s0 = max(0, edge - search_half)
            s1 = min(n, edge + in_guard)
        else:
            s0 = max(0, edge - in_guard)
            s1 = min(n, edge + search_half)
        if s1 <= s0:
            return None
        peak_rel = int(np.argmax(grad[s0:s1]))
        peak_idx = s0 + peak_rel
        peak_val = float(grad[peak_idx])
        if peak_val < min_peak:
            return None
        threshold = peak_val * grad_frac
        streak = 0
        if direction < 0:
            rng = range(peak_idx - 1, max(-1, peak_idx - 1 - walk_max), -1)
        else:
            rng = range(peak_idx + 1, min(n, peak_idx + 1 + walk_max))
        for idx in rng:
            if grad[idx] <= threshold:
                streak += 1
                if streak >= hysteresis:
                    candidate = idx + (streak - 1) if direction < 0 else idx - (streak - 1)
                    if abs(candidate - edge) <= max_move:
                        return int(candidate)
                    return None
            else:
                streak = 0
        return None

    def _consensus(votes, edge):
        """Median of per-band votes, accepted only on consistent,
        meaningful disagreement with the input edge."""
        if len(votes) < 2:
            return edge
        if max(votes) - min(votes) > spread_limit:
            return edge
        med = int(np.median(votes))
        if abs(med - edge) <= deadzone:
            return edge
        return med

    refined = []
    for le, re in gap_edges:
        if re <= le:
            refined.append((le, re))
            continue
        left_votes = [v for v in (_band_edge(g, le, -1) for g in band_grads) if v is not None]
        right_votes = [v for v in (_band_edge(g, re, +1) for g in band_grads) if v is not None]
        new_le = _consensus(left_votes, le)
        new_re = _consensus(right_votes, re)
        width = new_re - new_le
        if new_le < new_re and min_width <= width <= max_width:
            if refined:
                new_le = max(new_le, refined[-1][1] + 1)
                new_re = max(new_re, new_le + 1)
            refined.append((int(new_le), int(new_re)))
        else:
            refined.append((le, re))
    return refined


def _detect_120_gaps(
    arr: np.ndarray,
    is_horizontal: bool,
    expected_frames_hint: Optional[int] = None,
    film_format: Optional[str] = None,
):
    """Detect frame gaps for 120 film using gradient projection + regularity.

    Two-stage approach:
    1. Clip the scan axis to the real frame content (P2-3): a bright
       uniform leader/trailer is indistinguishable from an extra frame at
       the projection level, so frame-count enumeration must run inside the
       content extent, not the whole scan.
    2. Use the classic pitch-window search to determine the best frame count.
    3. Refine gap positions for that frame count with a multi-candidate
       combinatorial search that strongly prioritises frame-height regularity.
    """
    h, w = arr.shape
    scan_size = h if not is_horizontal else w

    near, far = _detect_120_film_region(arr, is_horizontal)

    # Gradient projection on film region
    if is_horizontal:
        film = arr[near:far, :]
        diff = np.abs(film[:, 1:].astype(np.float32) - film[:, :-1].astype(np.float32))
        grad_proj = np.mean(diff, axis=0)
        grad_proj = np.pad(grad_proj, (0, 1), mode="edge")
        bright = np.mean(arr[near:far, :].astype(np.float32), axis=0)
    else:
        film = arr[:, near:far]
        diff = np.abs(film[1:, :].astype(np.float32) - film[:-1, :].astype(np.float32))
        grad_proj = np.mean(diff, axis=1)
        grad_proj = np.pad(grad_proj, (0, 1), mode="edge")
        bright = np.mean(arr[:, near:far].astype(np.float32), axis=1)

    # ------------------------------------------------------------------
    # P2-3: leader/trailer exclusion (shared 135 scan-edge detector,
    # generalised with a wider border allowance — a 120 roll can carry a
    # physically long bright leader/trailer).  Cuts narrower than
    # ~2.5 % of the scan are rejected: on real whole-film scans the
    # detector otherwise "finds" the thin film-base margin at the scanner
    # surround (measured at 37–111 px on the truth-reviewed fixtures,
    # where the reviewed frame 1 legitimately starts at scan 0), and
    # cropping there would eat real film.  A genuine leader is a large
    # uniform band (test fixture: 14–17 % of the scan).
    # ------------------------------------------------------------------
    bright_norm = bright / 255.0
    first_cut = _detect_scan_edge(
        bright_norm, mode="peak", expected_frames=1,
        from_end=False, max_border_ratio=0.45,
    )
    last_cut = _detect_scan_edge(
        bright_norm, mode="peak", expected_frames=1,
        from_end=True, max_border_ratio=0.45,
    )
    min_cut_width = max(100, int(scan_size * 0.025))
    if first_cut is None or first_cut < min_cut_width:
        first_cut = 0
    if last_cut is None or scan_size - last_cut < min_cut_width:
        last_cut = scan_size
    if last_cut - first_cut < max(200, int(scan_size * 0.15)):
        # Degenerate crop (bogus or overlapping cuts) — keep the full scan.
        first_cut, last_cut = 0, scan_size

    if first_cut or last_cut != scan_size:
        grad_proj = grad_proj[first_cut:last_cut]
        bright = bright[first_cut:last_cut]
        scan_size = last_cut - first_cut

    # Coarse smooth for stage-1 frame-count selection (suppresses noise)
    k = max(11, scan_size // 100)
    if k % 2 == 0:
        k += 1
    kernel = np.ones(k) / k
    padded = np.pad(grad_proj, (k // 2, k // 2), mode="edge")
    smooth = np.convolve(padded, kernel, mode="valid")

    # Fine smooth for stage-1 pair validation and stage-2 boundary
    # detection.  A narrower kernel (scan_size//200) keeps the two edges of
    # a 120 gap as separate peaks instead of merging them into one broad
    # hump.  Computed before Stage 1 so the frame-count scorer can reuse it.
    k_fine = max(11, scan_size // 200)
    if k_fine % 2 == 0:
        k_fine += 1
    kernel_fine = np.ones(k_fine) / k_fine
    padded_fine = np.pad(grad_proj, (k_fine // 2, k_fine // 2), mode="edge")
    smooth_fine = np.convolve(padded_fine, kernel_fine, mode="valid")

    # ------------------------------------------------------------------
    # Stage 1: frame-count selection (classic approach)
    # ------------------------------------------------------------------
    best_valid_pairs = 0
    best_count_score = -float("inf")
    best_n = 2
    best_initial_boundaries = []

    if expected_frames_hint is not None and int(expected_frames_hint) >= 1:
        frame_counts = (int(expected_frames_hint),)
    else:
        # Enumeration ceiling: the registry's frames_per_roll for an explicit
        # 120 format, otherwise a generous default of 12.
        spec = format_spec(film_format)
        max_count = 12
        if spec is not None and spec.family == "120" and spec.frames_per_roll:
            max_count = spec.frames_per_roll
        frame_counts = range(2, max_count + 1)

    for n_frames in frame_counts:
        pitch = scan_size / n_frames
        boundaries = [0]
        anchor_strengths = []
        valid_pairs = 0
        max_pair_half = int(pitch * 0.045)
        for f in range(1, n_frames):
            center = int(f * pitch)
            search_r = max(5, int(pitch * 0.12))
            s0 = max(0, center - search_r)
            s1 = min(len(smooth), center + search_r)
            if s1 > s0:
                window = smooth[s0:s1]
                rel = int(np.argmax(window))
                boundaries.append(s0 + rel)
                anchor_strengths.append(float(window[rel]))
            else:
                boundaries.append(center)
                anchor_strengths.append(0.0)

            # Pair validation on the fine gradient: does this pitch window
            # actually contain a gap — two strong fine-gradient peaks with a
            # plausible gap half-width?  Near-miss frame counts land most
            # windows inside frame content, where the top-2 fine peaks are
            # noise (barely above the window median) or too far apart, so
            # the count of validated pairs separates the true frame count
            # from close alternatives (e.g. 7 vs 10 on a 10-frame roll)
            # much more reliably than raw anchor strength, which is nearly
            # flat across counts because content argmaxes still find strong
            # edges.
            fs0 = max(0, center - search_r)
            fs1 = min(len(smooth_fine), center + search_r)
            local = smooth_fine[fs0:fs1]
            fpeaks = []
            for i in range(1, len(local) - 1):
                if local[i] > local[i - 1] and local[i] > local[i + 1]:
                    fpeaks.append((fs0 + i, float(local[i])))
            fpeaks.sort(key=lambda x: x[1], reverse=True)
            if len(fpeaks) >= 2:
                p1, p2 = fpeaks[0][0], fpeaks[1][0]
                left, right = min(p1, p2), max(p1, p2)
                half = (right - left) // 2
                med = float(np.median(local)) if len(local) else 0.0
                if (
                    20 <= half <= max_pair_half * 2
                    and med > 0
                    and fpeaks[0][1] >= 1.15 * med
                    and fpeaks[1][1] >= 1.15 * med
                ):
                    valid_pairs += 1
        boundaries.append(scan_size)

        heights = [boundaries[i + 1] - boundaries[i] for i in range(len(boundaries) - 1)]
        if any(h <= 0 for h in heights):
            continue

        avg_boundary_score = float(np.mean(anchor_strengths)) if anchor_strengths else 0
        cv = float(np.std(heights) / np.mean(heights)) if np.mean(heights) > 0 else 1.0

        film_span = far - near
        median_height = float(np.median(heights))
        detected_ratio = (
            max(film_span, median_height) / min(film_span, median_height)
            if min(film_span, median_height) > 0 else 0
        )
        # This is a coarse whole-strip geometry heuristic, not the final frame
        # aspect ratio. Film-base margins can shift the measured ratio toward
        # a non-120 standard, so keep the broad registry here; final 120 aspect
        # snapping below is restricted to MEDIUM_FORMAT_ASPECT_RATIOS.
        known_ratios = KNOWN_ASPECT_RATIOS
        ratio_dist = (
            min(abs(detected_ratio / r - 1.0) for r in known_ratios)
            if detected_ratio > 0 else 1.0
        )

        max_dev = (
            max(abs(h - median_height) / median_height for h in heights)
            if median_height > 0 else 1.0
        )
        if max_dev > 0.25:
            score = -1.0
        else:
            score = avg_boundary_score * (1.0 - min(cv, 1.0)) * (1.0 - min(ratio_dist * 2, 1.0))

        # Primary key: the number of pitch windows that actually validated
        # as gaps; secondary key: the legacy regularity score.  When no
        # candidate validates (e.g. extremely low-contrast scans) all
        # first keys are 0 and the legacy score alone decides, exactly as
        # before.
        rank = (valid_pairs, score)
        if rank > (best_valid_pairs, best_count_score):
            best_valid_pairs, best_count_score = rank
            best_n = n_frames
            best_initial_boundaries = boundaries

    # ------------------------------------------------------------------
    # Brightness projection smoothing (needed for stage-2 candidates and
    # edge refinement).  ``bright`` was computed before the P2-3 content
    # clip, so it is already cropped to the content extent here.
    # ------------------------------------------------------------------
    k2 = max(11, scan_size // 100)
    if k2 % 2 == 0:
        k2 += 1
    kernel2 = np.ones(k2) / k2
    padded2 = np.pad(bright, (k2 // 2, k2 // 2), mode="edge")
    smooth_bright = np.convolve(padded2, kernel2, mode="valid")

    # ------------------------------------------------------------------
    # Stage 2: direct gap-edge detection from fine gradient peaks.
    # Each 120 gap has two physical edges (frame-to-gap boundaries).
    # We locate them as the two strongest gradient peaks around the
    # expected pitch position.  This avoids the "single-centre + fixed
    # half-width" model that drifts into frame content when the centre
    # is off.
    #
    # Search centres reuse the Stage 1 anchors (best_initial_boundaries)
    # when they are available: Stage 1 already snapped each gap to the
    # strongest gradient peak inside its ±12 % pitch window, so anchoring
    # Stage 2 on f * pitch would re-introduce the equal-spacing assumption
    # and mis-centre the window on strips whose pitch drifts along the
    # roll (scanner feed irregularity).  Because the anchor already
    # localises the gap, the fine search uses a tighter ±8 % window: on
    # low-contrast real scans a strong *scene* edge up to ~12 % of pitch
    # away can outrank a genuine gap edge in raw gradient strength (observed
    # on real 120 fixtures, where a content edge 0.117·pitch from the
    # anchor buried the true gap edge at rank ~13), and no brightness
    # plateau test separates them — only keeping it out of the candidate
    # pool does.  ±8 % still covers the coarse-smoothing anchor bias
    # (≤ k/2) plus the full gap width at any realistic scan resolution.
    # ------------------------------------------------------------------
    n_frames = best_n
    pitch = scan_size / n_frames
    use_stage1_anchors = len(best_initial_boundaries) == n_frames + 1
    min_gap_half = max(20, int(pitch * 0.018))
    max_gap_half = int(pitch * 0.045)
    search_r = max(80, int(pitch * 0.12))
    anchor_search_r = max(80, int(pitch * 0.08))

    def _brightness_fallback(center):
        """When gradient peaks are too weak or too close, fall back to
        brightness threshold crossing."""
        s0 = max(0, center - search_r)
        s1 = min(scan_size, center + search_r)
        window = smooth_bright[s0:s1]
        if len(window) < 8:
            half = min_gap_half
            return (max(0, center - half), min(scan_size, center + half))
        wmax = float(np.max(window))
        wmin = float(np.min(window))
        if wmax - wmin < 12:
            half = min_gap_half
            return (max(0, center - half), min(scan_size, center + half))
        threshold = (wmax + wmin) / 2
        above = int(np.sum(window > threshold))
        below = int(np.sum(window < threshold))
        mask = window > threshold if above > below else window < threshold
        segments = []
        in_seg = False
        seg_start = 0
        for j in range(len(mask)):
            if mask[j]:
                if not in_seg:
                    in_seg = True
                    seg_start = j
            else:
                if in_seg:
                    segments.append((seg_start, j))
                    in_seg = False
        if in_seg:
            segments.append((seg_start, len(mask)))
        center_rel = center - s0
        best_seg = None
        best_dist = float("inf")
        for st, en in segments:
            length = en - st
            if length < min_gap_half or length > max_gap_half * 2:
                continue
            seg_center = st + length // 2
            dist = abs(seg_center - center_rel)
            if dist < best_dist:
                best_dist = dist
                best_seg = (st, en)
        if best_seg:
            le = s0 + best_seg[0]
            re = s0 + best_seg[1]
            return (int(le), int(re))
        half = min_gap_half
        return (max(0, center - half), min(scan_size, center + half))

    gap_edges = []
    for f in range(1, n_frames):
        if use_stage1_anchors:
            center = int(best_initial_boundaries[f])
            gap_search_r = anchor_search_r
        else:
            center = int(f * pitch)
            gap_search_r = search_r
        s0 = max(0, center - gap_search_r)
        s1 = min(len(smooth_fine), center + gap_search_r)
        local = smooth_fine[s0:s1]

        peaks = []
        for i in range(1, len(local) - 1):
            if local[i] > local[i - 1] and local[i] > local[i + 1]:
                peaks.append((s0 + i, float(local[i])))
        peaks.sort(key=lambda x: x[1], reverse=True)

        found = False
        if len(peaks) >= 2:
            # Double-strong-peak logic over the candidate pool: the gap's
            # physical edges are among the strongest fine-gradient peaks in
            # the anchored window, but on real scans strong *scene* edges
            # can outrank a genuine gap edge.  A pair is therefore only
            # accepted when the brightness core between its peaks is a real
            # plateau: clearly distinct from the flanks (contrast) and
            # uniform (core std well below the contrast).  The core is
            # inset from both peaks by the brightness-smoothing radius —
            # the fine-gradient peaks can sit a few px off the physical
            # edges, and sampling edge-to-edge lets the transition flanks
            # inflate the core spread and reject genuine gaps.  Among
            # valid pairs the strongest wins; when nothing validates the
            # brightness fallback below takes over (it segments the plateau
            # directly and is robust to one weak edge).
            core_inset = k2 // 2 + 2
            best_pair = None
            best_strength = -1.0
            for a in range(min(len(peaks), 8)):
                for b in range(a + 1, min(len(peaks), 8)):
                    p1, p2 = peaks[a][0], peaks[b][0]
                    left, right = min(p1, p2), max(p1, p2)
                    half = (right - left) // 2
                    # Relaxed gate: accept anything between a minimal sliver
                    # and twice the theoretical max.  Real scans vary in
                    # resolution.
                    if not (20 <= half <= max_gap_half * 2):
                        continue
                    if right - left <= 2 * core_inset + 4:
                        continue
                    core = smooth_bright[left + core_inset:right - core_inset]
                    if len(core) < 4:
                        continue
                    flank_w = max(16, half)
                    fl = smooth_bright[max(0, left - flank_w):left]
                    fr = smooth_bright[right:min(scan_size, right + flank_w)]
                    flanks = np.concatenate([fl, fr]) if len(fl) and len(fr) else (fl if len(fl) else fr)
                    if len(flanks) < 4:
                        continue
                    contrast = abs(float(np.median(core)) - float(np.median(flanks)))
                    core_std = float(np.std(core))
                    if contrast < 2.0 or contrast <= 3.0 * core_std:
                        continue
                    strength = peaks[a][1] + peaks[b][1]
                    if strength > best_strength:
                        best_strength = strength
                        best_pair = (int(left), int(right))
            if best_pair is not None:
                gap_edges.append(best_pair)
                found = True

        if not found:
            # Fallback: brightness threshold
            gap_edges.append(_brightness_fallback(center))

    # Preserve each measured physical gap width. Real 120 scans can contain
    # uneven inter-frame spacing, and forcing every gap to the strip median
    # moves both crop edges into frame content. Candidate gates above already
    # bound implausibly narrow or wide pairs; fallback gaps remain conservative.
    gap_edges = _refine_120_gap_edges_multiband(
        arr,
        is_horizontal,
        gap_edges,
        pitch,
        (near, far),
    )

    # Back to absolute scan coordinates (the P2-3 content clip shifted the
    # origin by first_cut).
    if first_cut:
        gap_edges = [(int(le) + first_cut, int(re) + first_cut) for le, re in gap_edges]

    # 0..1-normalised brightness projection of the film region over the
    # FULL scan axis (uncropped); callers score gap quality at absolute
    # edge positions.  ``bright_norm`` still holds the full-length values.
    k_full = max(11, len(bright_norm) // 100)
    if k_full % 2 == 0:
        k_full += 1
    padded_full = np.pad(bright_norm, (k_full // 2, k_full // 2), mode="edge")
    bright_proj = np.convolve(
        padded_full, np.ones(k_full) / k_full, mode="valid"
    ).astype(np.float64)

    return gap_edges, (near, far), best_n, bright_proj, first_cut, last_cut


def analyze_image_120(
    image_path: str,
    original_path: Optional[str] = None,
    aspect_ratio_hint: Optional[float] = None,
    expected_frames_hint: Optional[int] = None,
    film_format: Optional[str] = None,
    route_reason: Optional[str] = None,
) -> dict:
    """Independent detection pipeline for 120 / medium-format film strips.

    Uses a gradient-projection + regularity model rather than the 135
    sprocket-hole-based pipeline.  Designed for whole-roll scans where
    frames are separated by narrow physical gaps and no sprocket holes
    are present.
    """
    arr = _load_image_array(image_path, contrast_enhance=False)
    return _analyze_120_array(arr, image_path, original_path, aspect_ratio_hint,
                              expected_frames_hint, film_format, route_reason)


def _analyze_120_array(arr, image_path, original_path, aspect_ratio_hint,
                       expected_frames_hint, film_format, route_reason):
    thumb_h, thumb_w = arr.shape
    is_horizontal = thumb_w >= thumb_h

    # Use original if available (same scaling logic as 135 branch)
    orig_arr = arr
    orig_h, orig_w = thumb_h, thumb_w
    if original_path and original_path != image_path:
        try:
            orig_arr = _load_image_array(original_path, contrast_enhance=False)
            orig_h, orig_w = orig_arr.shape
        except Exception:
            pass

    from negativecutter_core.multi_strip import detect_multi_strip_120

    same_orientation = (orig_w >= orig_h) == (thumb_w >= thumb_h)
    det_arr = orig_arr if same_orientation else arr
    multi = detect_multi_strip_120(
        det_arr,
        film_format=film_format,
        aspect_ratio=aspect_ratio_hint,
        expected_frames=expected_frames_hint,
    )
    if multi is not None:
        det_h, det_w = det_arr.shape
        sx = thumb_w / det_w
        sy = thumb_h / det_h
        for fr in multi["frames"]:
            fr["left"] = max(0, min(thumb_w - 1, int(round(fr["left"] * sx))))
            fr["right"] = max(fr["left"] + 1, min(thumb_w, int(round(fr["right"] * sx))))
            fr["top"] = max(0, min(thumb_h - 1, int(round(fr["top"] * sy))))
            fr["bottom"] = max(fr["top"] + 1, min(thumb_h, int(round(fr["bottom"] * sy))))
            fr["frameWidth"] = fr["right"] - fr["left"]
        multi["sourceWidth"] = thumb_w
        multi["sourceHeight"] = thumb_h
        multi["debug"]["imageWidth"] = thumb_w
        multi["debug"]["imageHeight"] = thumb_h
        multi["debug"]["isHorizontal"] = is_horizontal
        multi["debug"]["routeReason"] = route_reason
        multi["debug"]["usedOriginalForLongEdge"] = det_arr is orig_arr and original_path is not None
        return multi

    scale_h = thumb_h / orig_h
    scale_w = thumb_w / orig_w
    scan_scale = scale_w if is_horizontal else scale_h
    cross_scale = scale_h if is_horizontal else scale_w

    # Detect on original
    (
        orig_edges,
        orig_long_edges,
        n_frames,
        orig_bright_proj,
        scan_first_cut,
        scan_last_cut,
    ) = _detect_120_gaps(
        orig_arr,
        is_horizontal,
        expected_frames_hint,
        film_format=film_format,
    )
    orig_cross_size = orig_w if not is_horizontal else orig_h
    orig_scan_size = orig_w if is_horizontal else orig_h
    # P2-3: content extent in original coordinates; None means "no cut".
    first_offset_raw = scan_first_cut if scan_first_cut > 0 else None
    last_offset_raw = scan_last_cut if scan_last_cut < orig_scan_size else None

    # Auto-detect aspect ratio from geometry
    auto_aspect_raw: Optional[float] = None
    if aspect_ratio_hint is not None:
        aspect_ratio = aspect_ratio_hint
    else:
        if orig_edges:
            boundaries = [0]
            for le, re in orig_edges:
                boundaries.append(le)
                boundaries.append(re)
            boundaries.append(orig_h if not is_horizontal else orig_w)
            frame_dims = [
                boundaries[i + 1] - boundaries[i]
                for i in range(0, len(boundaries) - 1, 2)
            ]
            frame_dims = [d for d in frame_dims if d > 0]
            if len(frame_dims) >= 2:
                if len(frame_dims) >= 4:
                    frame_dims = frame_dims[1:-1]
                median_scan = float(np.median(frame_dims))
                long_span = orig_long_edges[1] - orig_long_edges[0]
                if long_span > 0:
                    raw_ratio = max(median_scan, long_span) / min(median_scan, long_span)
                    known = MEDIUM_FORMAT_ASPECT_RATIOS
                    best = min(known, key=lambda r: abs(raw_ratio - r) / r)
                    if abs(raw_ratio - best) / best <= 0.03:
                        aspect_ratio = best
                    else:
                        aspect_ratio = raw_ratio
                    auto_aspect_raw = raw_ratio
                else:
                    aspect_ratio = 1.0
            else:
                aspect_ratio = 1.0
        else:
            aspect_ratio = 1.0

    # Refine long edges using aspect ratio constraint
    if orig_edges and aspect_ratio and aspect_ratio > 0:
        boundaries = [0]
        for le, re in orig_edges:
            boundaries.append(le)
            boundaries.append(re)
        boundaries.append(orig_h if not is_horizontal else orig_w)
        frame_dims = [
            boundaries[i + 1] - boundaries[i]
            for i in range(0, len(boundaries) - 1, 2)
        ]
        frame_dims = [d for d in frame_dims if d > 0]
        if frame_dims:
            median_scan = float(np.median(frame_dims))
            long_span = orig_long_edges[1] - orig_long_edges[0]
            if median_scan >= long_span:
                target_span = int(round(median_scan / aspect_ratio))
            else:
                target_span = int(round(median_scan * aspect_ratio))
            if target_span > 0 and target_span <= orig_cross_size:
                # Only refine when the variance-based edge deviates
                # significantly from the theoretical ratio.  For 120 film
                # the variance threshold already sits close to the physical
                # film boundary; shrinking it to match a standard ratio
                # would crop legitimate film-base margins.
                long_span = orig_long_edges[1] - orig_long_edges[0]
                if abs(long_span - target_span) / target_span > 0.05:
                    center = (orig_long_edges[0] + orig_long_edges[1]) // 2
                    new_near = max(0, center - target_span // 2)
                    new_far = min(orig_cross_size, new_near + target_span)
                    if new_far > orig_cross_size:
                        new_far = orig_cross_size
                        new_near = max(0, new_far - target_span)
                    orig_long_edges = (new_near, new_far)

    # Long edge confidence (re-use 135 helper)
    near_conf, far_conf, near_diag, far_diag = _long_edge_confidence(
        orig_arr, is_horizontal, orig_long_edges, orig_cross_size
    )

    # Scale back to thumbnail
    thumb_scan = thumb_w if is_horizontal else thumb_h
    chosen_edges = _thumbnail_gaps(orig_edges, scan_scale, thumb_scan)
    long_edges = (
        int(orig_long_edges[0] * cross_scale),
        int(orig_long_edges[1] * cross_scale),
    )
    first_offset = (
        int(first_offset_raw * scan_scale) if first_offset_raw is not None else 0
    )
    last_offset = (
        int(last_offset_raw * scan_scale) if last_offset_raw is not None else None
    )

    # Build frames (P2-3: outer frames clamp to the detected content extent
    # instead of spanning the whole scan — same first_offset/last_offset
    # mechanism as the 135 pipeline)
    frames = build_frames(
        chosen_edges, thumb_w, thumb_h, is_horizontal, long_edges,
        first_offset, last_offset,
    )

    if scan_scale < 1 or cross_scale < 1:
        _fit_thumbnail_frames(frames, chosen_edges, is_horizontal, thumb_w, thumb_h)

    # Override relative coords with original precision
    n = len(frames) - 1
    for i, fr in enumerate(frames):
        if is_horizontal:
            orig_left = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                0 if i == 0 else orig_edges[i - 1][1]
            )
            orig_right = last_offset_raw if (i == n and last_offset_raw is not None) else (
                orig_w if i == n else orig_edges[i][0]
            )
            orig_top, orig_bottom = orig_long_edges
        else:
            orig_top = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                0 if i == 0 else orig_edges[i - 1][1]
            )
            orig_bottom = last_offset_raw if (i == n and last_offset_raw is not None) else (
                orig_h if i == n else orig_edges[i][0]
            )
            orig_left, orig_right = orig_long_edges
        fr["relativeTop"] = round(orig_top / orig_h, 6) if orig_h > 0 else 0.0
        fr["relativeBottom"] = round(orig_bottom / orig_h, 6) if orig_h > 0 else 1.0
        fr["relativeLeft"] = round(orig_left / orig_w, 6) if orig_w > 0 else 0.0
        fr["relativeRight"] = round(orig_right / orig_w, 6) if orig_w > 0 else 1.0

    # Per-frame confidence: score gap quality from the real brightness
    # projection (best of peak/valley polarity) instead of a constant.
    peak_gap_quality = _gap_quality_score(orig_bright_proj, orig_edges, "peak")
    valley_gap_quality = _gap_quality_score(orig_bright_proj, orig_edges, "valley")
    gap_quality_score = max(peak_gap_quality, valley_gap_quality)

    # P1-4: strip skew via the shared 135 estimator — the same estimator
    # and the same five safety gates in rotation.py (never bypassed).  The
    # polarity follows the dual-polarity gap-quality winner; with no usable
    # polarity (both scores non-positive, e.g. a single-frame strip) fall
    # back to "peak".
    if valley_gap_quality > peak_gap_quality:
        rotation_mode = "valley"
    else:
        rotation_mode = "peak"

    # The estimator argmaxes the band projection inside each gap window;
    # on a flat gap plateau that argmax jitters by many px between the two
    # cross-axis bands (the plateau noise dominates a genuine sub-degree
    # skew and trips the consistency gate).  Pre-smooth the input along the
    # scan axis with a box kernel ≈ the median measured gap width: each gap
    # then forms a single bump whose apex sits stably at the gap centre, so
    # the per-band apex offsets reflect the true skew.  This only feeds the
    # estimator — the five gates still validate its output, and frame/gap
    # detection above is untouched.
    # Z1 fusion: the estimator reads only the two cross-axis band
    # projections, so compute those in f64 on the original and apply the
    # box cumsum in 1D — mathematically identical to the former 2D pass,
    # without materialising the smoothed 2D image (see
    # _rotation_presmooth_band_projections).  Fallback (kernel disabled or
    # under-resolved cross axis) keeps the plain-projection estimator,
    # matching the former rot_input = orig_arr behaviour.  The kernel is
    # clamped to the scan length below: the former 2D cumsum with k > scan
    # still emitted a scan-length result (extremely wide smoothing), while
    # the clamped k = scan (odd) preserves length with one fewer tap —
    # a bounded difference reachable only when scan < 15 or a single gap
    # spans the full width, still guarded by the five safety gates.
    gap_widths = [re - le for le, re in orig_edges if re > le]
    if gap_widths:
        rot_kernel = max(15, int(round(float(np.median(gap_widths)))))
    else:
        rot_kernel = max(15, int(round(0.06 * (orig_w if is_horizontal else orig_h))))
    cross_size = orig_h if is_horizontal else orig_w
    scan_size = orig_w if is_horizontal else orig_h
    if rot_kernel > 3 and cross_size >= 10:
        if rot_kernel % 2 == 0:
            rot_kernel += 1
        rot_kernel = min(rot_kernel, scan_size if scan_size % 2 == 1 else scan_size - 1)
        if rot_kernel > 3:
            rotation_est = _estimate_rotation_from_projections(
                _rotation_presmooth_band_projections(
                    orig_arr, rot_kernel, is_horizontal
                ),
                n_frames,
                scan_size,
                cross_size,
                rotation_mode,
            )
        else:
            rotation_est = estimate_rotation_with_diagnostics(
                orig_arr, n_frames, orig_w, orig_h, is_horizontal, rotation_mode
            )
    else:
        rotation_est = estimate_rotation_with_diagnostics(
            orig_arr, n_frames, orig_w, orig_h, is_horizontal, rotation_mode
        )
    crop_angle = round(float(rotation_est.angle), 2)

    for fr in frames:
        fr["confidence"] = round(
            _frame_confidence(fr, float(aspect_ratio), is_horizontal, gap_quality_score, near_conf, far_conf),
            3,
        )
    needs_review = any(
        fr.get("confidence", 0.0) < _FRAME_CONFIDENCE_REVIEW_THRESHOLD for fr in frames
    )

    debug_info = {
        "imageHeight": thumb_h,
        "imageWidth": thumb_w,
        "isHorizontal": is_horizontal,
        "usedOriginalForLongEdge": original_path is not None,
        "gapEdges": chosen_edges,
        "longEdges": long_edges,
        "mode": "gradient",
        "aspectRatio": round(float(aspect_ratio), 4),
        "filmFormat": film_format,
        "routeReason": route_reason,
        "expectedFramesHint": expected_frames_hint,
        "gapQualityScore": round(float(gap_quality_score), 4),
        "scanEdges": [scan_first_cut, scan_last_cut],
        "rotationMode": rotation_mode,
        "rotationEstimate": rotation_est.as_dict(),
        "longEdgeConfidence": {
            "near": round(near_conf, 3),
            "far": round(far_conf, 3),
            "near_diag": near_diag,
            "far_diag": far_diag,
        },
    }
    if auto_aspect_raw is not None:
        debug_info["autoAspectRaw"] = round(float(auto_aspect_raw), 4)

    return {
        "frameCount": len(frames),
        "sourceWidth": thumb_w,
        "sourceHeight": thumb_h,
        "frames": frames,
        "cropAngle": crop_angle,
        "needsReview": needs_review,
        "debug": debug_info,
    }


def _instant_frames_from_cards(cards, width, height, scale_x=1.0, scale_y=1.0):
    """Convert PolaroidCard detections to the standard frames JSON shape.

    Each frame keeps the axis-aligned bounding box used by every other
    consumer, plus ``corners`` (card quad, TL/TR/BR/BL) and ``photoBox``
    (photo area inside the white border, or None) so an interactive client
    can offer borderless crops via perspective rectification.
    """
    frames = []
    for i, card in enumerate(cards):
        quad = np.asarray(card.corners, dtype=np.float64) * [scale_x, scale_y]
        photo = (
            np.asarray(card.photo_corners, dtype=np.float64) * [scale_x, scale_y]
            if card.photo_corners is not None
            else None
        )
        xs, ys = quad[:, 0], quad[:, 1]
        left = max(0, min(int(math.floor(xs.min())), width - 1))
        right = max(left + 1, min(int(math.ceil(xs.max())), width))
        top = max(0, min(int(math.floor(ys.min())), height - 1))
        bottom = max(top + 1, min(int(math.ceil(ys.max())), height))
        frames.append(
            {
                "index": i + 1,
                "top": top,
                "bottom": bottom,
                "left": left,
                "right": right,
                "relativeTop": round(top / height, 6) if height > 0 else 0.0,
                "relativeBottom": round(bottom / height, 6) if height > 0 else 1.0,
                "relativeLeft": round(left / width, 6) if width > 0 else 0.0,
                "relativeRight": round(right / width, 6) if width > 0 else 1.0,
                "frameWidth": right - left,
                "corners": [[round(float(x), 2), round(float(y), 2)] for x, y in quad],
                "photoBox": (
                    [[round(float(x), 2), round(float(y), 2)] for x, y in photo]
                    if photo is not None
                    else None
                ),
                "cropAngle": round(float(card.angle_deg), 2),
                "confidence": round(float(card.confidence), 3),
            }
        )
    return frames


def _analyze_image_instant(
    arr,
    original_path,
    thumb_w,
    thumb_h,
    film_format,
    include_review_frames,
    t0,
):
    """Detect Instax/polaroid cards and build the standard analyze result."""
    from .polaroid import detect_polaroid_cards

    det_arr = arr
    det_h, det_w = arr.shape[:2]
    used_original = False
    if original_path:
        try:
            orig_arr = _load_image_array(original_path)
            det_arr = orig_arr
            det_h, det_w = orig_arr.shape[:2]
            used_original = (det_w, det_h) != (thumb_w, thumb_h)
        except Exception:
            det_arr = arr
            det_h, det_w = arr.shape[:2]

    cards = detect_polaroid_cards(det_arr)
    scale_x = thumb_w / det_w
    scale_y = thumb_h / det_h
    frames = _instant_frames_from_cards(cards, thumb_w, thumb_h, scale_x, scale_y)

    crop_angle = (
        round(float(np.median([c.angle_deg for c in cards])), 2) if cards else 0.0
    )
    needs_review = not cards or any(
        fr["confidence"] < _FRAME_CONFIDENCE_REVIEW_THRESHOLD for fr in frames
    )
    elapsed = time.time() - t0

    debug_info = {
        "imageHeight": thumb_h,
        "imageWidth": thumb_w,
        "detector": "instant",
        "filmFormat": film_format,
        "usedOriginal": used_original,
        "detectedWidth": det_w,
        "detectedHeight": det_h,
        "cardCount": len(cards),
        "elapsedSeconds": round(elapsed, 3),
    }

    # ---- needsReview fuse: never return suspicious coordinates to Lightroom ----
    if needs_review:
        result = {
            "error": "检测结果可疑：拍立得卡片置信度过低或未检测到卡片。可能原因：底板与卡片对比度不足、扫描分辨率过低、胶片格式选择错误。建议导出为 TIFF/JPEG 后重试，或手动指定胶片格式。",
            "needsReview": True,
            "debug": debug_info,
        }
        if include_review_frames and frames:
            result.update({
                "frameCount": len(frames),
                "sourceWidth": thumb_w,
                "sourceHeight": thumb_h,
                "frames": frames,
                "cropAngle": crop_angle,
            })
        return result

    return {
        "frameCount": len(frames),
        "sourceWidth": thumb_w,
        "sourceHeight": thumb_h,
        "frames": frames,
        "cropAngle": crop_angle,
        "needsReview": needs_review,
        "debug": debug_info,
    }


def _route_strip(arr, expected_frames, film_format):
    thumb_h, thumb_w = arr.shape
    is_horizontal = thumb_w >= thumb_h
    # P1-5: in fully automatic mode (no explicit format, no frame count),
    # probe the projection for signal features (frame pitch vs film
    # cross-span, gap quality) so the router can fix the two systematic
    # misroutes of the raw strip ratio.  Any probe failure leaves
    # signal=None and the legacy geometric conclusion untouched.
    probe = None
    if expected_frames <= 0 and not normalize_format_code(film_format):
        try:
            probe = _probe_routing_signal(arr, is_horizontal)
        except Exception:
            probe = None
    return _should_use_120(
        thumb_w,
        thumb_h,
        expected_frames,
        film_format,
        signal=probe,
    )


def _load_pillow_strip(path, same_source, expected_frames, film_format):
    """Route on luminance; only decode RGB for the selected 135 source."""
    rgb = None
    with Image.open(path) as img:
        raw = _read_pillow_pixels(img, "mean")
        arr = _stretch_uint8(raw, suppress_bright_bands=True)
        use_120, reason = _route_strip(arr, expected_frames, film_format)
        if use_120:
            return _stretch_uint8(raw, contrast_enhance=False), None, True, reason
        del raw
        color = img.mode not in ("L", "I", "I;16", "I;16B", "I;16N", "1", "LA")
        if same_source and color:
            try:
                rgb = _read_pillow_pixels(img, "max")
            except (OSError, ValueError, MemoryError):
                # Luminance is still usable if RGB conversion fails.
                pass
    # Release the Pillow raster before allocating a full float32 plane.
    del img
    maximum = None
    if rgb is not None:
        maximum = _stretch_uint8(rgb, channel_mode="max", suppress_bright_bands=True)
    return arr, maximum, False, reason


def analyze_image(
    image_path: str,
    expected_frames: int = 6,
    cleanup_scale: float = 0.5,
    original_path: Optional[str] = None,
    aspect_ratio: Optional[float] = 3 / 2,
    lr_width: Optional[int] = None,
    lr_height: Optional[int] = None,
    include_review_frames: bool = False,
    film_format: Optional[str] = None,
) -> dict:
    """
    Analyse a scanned film strip and detect frame boundaries.

    Parameters
    ----------
    image_path : str
        Path to the image to analyse (thumbnail or full-res).
    expected_frames : int
        Expected number of frames; 0 triggers auto-detection.
    cleanup_scale : float
        Factor controlling how aggressively gap edges are cleaned.
    original_path : str, optional
        Path to the original full-resolution image.  When provided,
        the detector will always load ``original_path`` and run all
        detection (projection, gap, long-edge, scan-edge) on the
        original pixels for maximum accuracy.  Coordinates are then
        scaled back to thumbnail space before being returned.
    include_review_frames : bool
        Include low-confidence frames in an error result so an interactive
        client can display them for manual correction. The default keeps the
        Lightroom safety behavior of withholding suspicious coordinates.

    Returns
    -------
    dict
        Compatible with the legacy ``detect_thumb.py`` JSON output:
        ``frameCount``, ``sourceWidth``, ``sourceHeight``,
        ``frames[]``, ``cropAngle``, ``debug``.
    """
    t0 = time.time()

    # Explicit 120 routing is independent of dimensions. Skip the
    # contrast-enhanced routing image: this pipeline uses raw luminance.
    family = format_family(film_format)
    if family == "120":
        return analyze_image_120(
            image_path,
            original_path,
            aspect_ratio,
            expected_frames_hint=expected_frames if expected_frames > 0 else None,
            film_format=film_format,
            route_reason="explicit_format",
        )

    same_source = not original_path or original_path == image_path
    orig_arr_max = None
    if family != "instant" and Path(image_path).suffix.lower() not in (".dng", ".fff"):
        input_loader = "pillow"
        arr, orig_arr_max, use_120, route_reason = _load_pillow_strip(
            image_path, same_source, expected_frames, film_format
        )
        if use_120:
            return _analyze_120_array(arr, image_path, original_path, aspect_ratio,
                                      None, film_format, route_reason)
    else:
        arr, input_loader = _load_image_array(
            image_path, return_loader=True, suppress_bright_bands=True
        )
        if family == "instant":
            return _analyze_image_instant(
                arr, original_path, arr.shape[1], arr.shape[0], film_format,
                include_review_frames, t0,
            )
        use_120, route_reason = _route_strip(arr, expected_frames, film_format)
        if use_120:
            return analyze_image_120(
                image_path,
                original_path,
                aspect_ratio,
                expected_frames_hint=expected_frames if expected_frames > 0 else None,
                film_format=film_format,
                route_reason=route_reason,
            )

    thumb_h, thumb_w = arr.shape
    is_horizontal = thumb_w >= thumb_h

    # ------------------------------------------------------------------
    # Always run detection on the original image when available
    # ------------------------------------------------------------------
    cross_size = thumb_h if is_horizontal else thumb_w
    orig_arr = arr
    orig_h, orig_w = thumb_h, thumb_w
    orig_loader = input_loader
    if not same_source:
        try:
            # P1-6: leak masking happens inside the loader, before the
            # percentile stretch (post-stretch the leak/plateau gap is gone).
            (orig_arr, orig_loader), (orig_arr_max, _) = _load_image_arrays_both(
                original_path, suppress_bright_bands=True
            )
            orig_h, orig_w = orig_arr.shape
        except Exception:
            pass

    # Validate DNG decode size for image_path when no original is provided
    if not original_path and Path(image_path).suffix.lower() == ".dng":
        _validate_dng_decode_size(thumb_w, thumb_h, lr_width, lr_height, input_loader)

    if original_path and Path(original_path).suffix.lower() == ".dng":
        _validate_dng_decode_size(orig_w, orig_h, lr_width, lr_height, orig_loader)

    # Scale factors for converting original coordinates back to thumbnail
    scale_h = thumb_h / orig_h
    scale_w = thumb_w / orig_w
    scan_scale = scale_w if is_horizontal else scale_h
    cross_scale = scale_h if is_horizontal else scale_w

    # ------------------------------------------------------------------
    # All detection runs on orig_arr (higher resolution when available)
    # ------------------------------------------------------------------
    def _projection_and_smoothed(a):
        if is_horizontal:
            proj = np.mean(a, axis=0) / 255.0
        else:
            proj = np.mean(a, axis=1) / 255.0
        padded_proj = np.pad(proj, (window_size // 2, window_size // 2), mode="edge")
        return proj, np.convolve(padded_proj, kernel, mode="valid")

    # ------------------------------------------------------------------
    # Channel-mode candidates (colour input only): the legacy luma-mean
    # projection and a max(R, G, B) projection that preserves gaps bright
    # in a single channel.  Both are scored with the same frame
    # configuration; the max candidate must beat mean by >= 10 % on the
    # final score (shape first, variance as tiebreak) to take over.
    # ------------------------------------------------------------------
    channel_mode = "mean"
    if is_horizontal:
        orig_projection = np.mean(orig_arr, axis=0) / 255.0
    else:
        orig_projection = np.mean(orig_arr, axis=1) / 255.0
    orig_scan_size = len(orig_projection)

    base_pstep = orig_scan_size / max(expected_frames if expected_frames > 0 else 6, 1)
    window_size = max(5, min(21, int(base_pstep * 0.08)))
    if window_size % 2 == 0:
        window_size += 1
    kernel = np.ones(window_size) / window_size
    _, orig_smoothed = _projection_and_smoothed(orig_arr)

    auto_detected = expected_frames <= 0

    def _channel_candidate(smoothed_proj):
        """Evaluate one channel's projection with the shared frame config.

        Returns (frames, edges4, failed, score); score follows the existing
        shape-priority / variance-tiebreak rule, lower is better.
        """
        if auto_detected:
            frames_guess, edges4, failed = _auto_detect_frames(
                smoothed_proj, orig_scan_size, cleanup_scale
            )
        else:
            frames_guess = expected_frames
            edges4 = _analyze_single_config(
                smoothed_proj, orig_scan_size, expected_frames, cleanup_scale
            )
            failed = False
        ve, vv, pe, pv = edges4
        peak_shape = _validate_gap_shape(
            smoothed_proj, [0] + [(le + re) // 2 for le, re in pe] + [orig_scan_size], "peak"
        )
        valley_shape = _validate_gap_shape(
            smoothed_proj, [0] + [(le + re) // 2 for le, re in ve] + [orig_scan_size], "valley"
        )
        if peak_shape > 0 and valley_shape <= 0:
            score = pv
        elif valley_shape > 0 and peak_shape <= 0:
            score = vv
        else:
            score = min(pv, vv)
        if failed:
            score = float("inf")
        return frames_guess, edges4, failed, score

    mean_frames, mean_result, mean_failed, mean_score = _channel_candidate(orig_smoothed)
    sel_frames, sel_result, sel_failed = mean_frames, mean_result, mean_failed

    if orig_arr_max is not None and orig_arr_max.shape == orig_arr.shape and not np.array_equal(orig_arr, orig_arr_max):
        # PERF-OPT-001: a max candidate identical to the mean array (true
        # for every grayscale/16-bit source) scores identically, so skip
        # the duplicate candidate evaluation entirely.
        max_projection, max_smoothed = _projection_and_smoothed(orig_arr_max)
        max_frames, max_result, max_failed, max_score = _channel_candidate(max_smoothed)
        if math.isfinite(mean_score):
            improvement = (mean_score - max_score) / max(mean_score, 1e-9)
        else:
            improvement = float("inf") if math.isfinite(max_score) else 0.0
        if improvement >= 0.10:
            channel_mode = "max"
            orig_arr = orig_arr_max
            orig_projection, orig_smoothed = max_projection, max_smoothed
            sel_frames, sel_result, sel_failed = max_frames, max_result, max_failed

    if auto_detected:
        expected_frames = sel_frames
        if sel_failed:
            debug_info = {
                "imageHeight": thumb_h,
                "imageWidth": thumb_w,
                "isHorizontal": is_horizontal,
                "usedOriginalForLongEdge": original_path is not None,
                "loader": orig_loader,
                "decodedWidth": orig_w,
                "decodedHeight": orig_h,
                "lrWidth": lr_width,
                "lrHeight": lr_height,
                "channelMode": channel_mode,
                "autoDetectFailed": True,
            }
            return {
                "error": "无法可靠确定帧数：未找到与胶片间隔一致的可信配置。建议手动指定帧数或胶片格式后重试。",
                "needsReview": True,
                "debug": debug_info,
            }
        valley_edges, valley_variance, peak_edges, peak_variance = sel_result
    else:
        valley_edges, valley_variance, peak_edges, peak_variance = sel_result

    # ---- mode selection: prefer the mode whose gap shape matches the data ----
    peak_shape = _validate_gap_shape(orig_smoothed, [0] + [(le + re) // 2 for le, re in peak_edges] + [orig_scan_size], "peak")
    valley_shape = _validate_gap_shape(orig_smoothed, [0] + [(le + re) // 2 for le, re in valley_edges] + [orig_scan_size], "valley")

    # Strong shape preference: if one mode has positive shape score and the
    # other is negative, shape wins over variance.
    if peak_shape > 0 and valley_shape <= 0:
        orig_chosen_edges = peak_edges
        chosen_mode = "peak"
    elif valley_shape > 0 and peak_shape <= 0:
        orig_chosen_edges = valley_edges
        chosen_mode = "valley"
    elif peak_variance < valley_variance:
        orig_chosen_edges = peak_edges
        chosen_mode = "peak"
    else:
        orig_chosen_edges = valley_edges
        chosen_mode = "valley"

    # Long-edge detection on original image
    orig_long_edges = detect_long_edges(orig_arr, is_horizontal, chosen_mode)
    orig_cross_size = orig_w if not is_horizontal else orig_h
    if orig_long_edges == (0, orig_cross_size):
        opposite_mode = "peak" if chosen_mode == "valley" else "valley"
        orig_long_edges = detect_long_edges(orig_arr, is_horizontal, opposite_mode)

    # Auto-detect aspect ratio when caller did not specify one
    auto_aspect_raw: Optional[float] = None
    if aspect_ratio is None:
        aspect_ratio, auto_aspect_raw = _auto_aspect_ratio(
            orig_chosen_edges, orig_long_edges, orig_scan_size, orig_cross_size
        )

    # Aspect-ratio constrained refinement on original image
    orig_proportional = _detect_long_edges_proportional(
        orig_arr, is_horizontal, orig_chosen_edges, aspect_ratio=aspect_ratio
    )
    if orig_proportional:
        prop_near, prop_far = orig_proportional
        prop_span = prop_far - prop_near
        orig_span = orig_long_edges[1] - orig_long_edges[0]
        min_reasonable = max(20, int(orig_cross_size * 0.05))

        # Edge-bleed guard: if the proportional window is pushed against the
        # image boundary, it has likely drifted into the film-base margin.
        # Fall back to direct detection rather than adopting a boundary that
        # will trigger zero-margin tightening and produce visible bleed.
        edge_buffer = max(3, int(orig_cross_size * 0.005))
        touches_edge = (
            prop_near <= edge_buffer or prop_far >= orig_cross_size - edge_buffer
        )

        # Prefer the proportional result (gap-driven, more reliable) whenever
        # it produces a reasonable span — unless it would aggressively crop
        # valid content that the direct detector saw.
        if not touches_edge and prop_span >= min_reasonable:
            if orig_long_edges == (0, orig_cross_size):
                # Direct detection failed entirely — use proportional
                orig_long_edges = orig_proportional
            elif prop_span >= orig_span * 0.92:
                # Proportional agrees with direct (within 8 %) — use the
                # gap-driven result for precision
                orig_long_edges = orig_proportional
        elif not touches_edge and orig_long_edges == (0, orig_cross_size) and prop_span > 0:
            # Last resort: even a short proportional result beats nothing
            orig_long_edges = orig_proportional

    # Final sanity on original coordinates
    if (orig_long_edges[1] - orig_long_edges[0]) < max(10, int(orig_cross_size * 0.03)):
        orig_long_edges = (0, orig_cross_size)

    # Refine on original image
    orig_prev_long_edges = orig_long_edges
    refined = _refine_long_edges(
        orig_arr, is_horizontal, orig_chosen_edges, orig_prev_long_edges,
        aspect_ratio=aspect_ratio,
        search_margin=max(25, min(150, int(orig_cross_size * 0.02))),
    )
    orig_long_edges = refined if refined else orig_prev_long_edges

    # Confidence-gated symmetry mirror: trust the high-confidence side and
    # mirror its margin only when the opposite side is clearly missed.
    # Both-high or both-low (or both-medium) leaves the asymmetric crop intact,
    # which preserves legal off-centre framings instead of clobbering them.
    near_long_conf, far_long_conf, near_long_diag, far_long_diag = (
        _long_edge_confidence(orig_arr, is_horizontal, orig_long_edges, orig_cross_size)
    )
    if orig_long_edges != (0, orig_cross_size):
        left_margin = orig_long_edges[0]
        right_margin = orig_cross_size - orig_long_edges[1]
        margin_diff = abs(left_margin - right_margin)
        asymmetric = (
            margin_diff > max(10, int(orig_cross_size * 0.02))
            and max(left_margin, right_margin) > 5
        )
        # Mirroring a margin at or beyond the midpoint collapses or
        # reverses the crop. Keep the refined edges in that case.
        if asymmetric:
            if near_long_conf >= _LONG_EDGE_CONF_HIGH and far_long_conf < _LONG_EDGE_CONF_LOW:
                if 2 * left_margin < orig_cross_size:
                    orig_long_edges = (left_margin, orig_cross_size - left_margin)
            elif far_long_conf >= _LONG_EDGE_CONF_HIGH and near_long_conf < _LONG_EDGE_CONF_LOW:
                if 2 * right_margin < orig_cross_size:
                    orig_long_edges = (right_margin, orig_cross_size - right_margin)
            # Both-high / both-low / mixed: keep the asymmetric edges as-is.

    # Zero-margin tightening: walk inward from the physical image edges to
    # locate the film-base / content transition.  This runs for every scan
    # because it is now content-aware: if a side lacks a clear film-base
    # strip, the walk safely returns the current edge unchanged.
    orig_long_edges = _tighten_zero_margin(
        orig_arr, is_horizontal, orig_long_edges, orig_cross_size
    )

    # Plateau-refinement: the initial plateau-walk places gap edges at 15 %
    # of the transition from plateau toward content.  This leaves most of the
    # gradient zone inside adjacent frames, causing visible bleed.  Walk each
    # edge outward until the signal stabilises at frame-content level.
    orig_chosen_edges = _refine_gap_edges_to_plateau(
        orig_arr, is_horizontal, orig_chosen_edges,
        orig_long_edges, orig_cross_size, chosen_mode
    )

    # P1-2: three-band median consensus on the 2D original.  The 1D
    # projection pipeline cannot see that an artefact (scratch/hair/stain)
    # exists in only one cross-axis band; re-locating each edge per band and
    # taking the median outvotes the polluted band.  Uses the detected long
    # edges as the cross-axis film region (they are available here and more
    # faithful than the full height); degenerate regions fall back to the
    # input edges unchanged inside the helper.
    orig_chosen_edges = _refine_135_gap_edges_multiband(
        orig_arr,
        is_horizontal,
        orig_chosen_edges,
        orig_scan_size / max(expected_frames, 1),
        orig_long_edges,
    )

    # Safety margin for cross-direction edges: the automatic walk often stops
    # at the very first row/column that deviates from film-base, but that row
    # can still carry a visible film-base tint.  Nudge inward a small fixed
    # distance to guarantee a clean content edge.
    _CROSS_SAFETY = max(12, int(orig_cross_size * 0.005))
    # Keep the measured band when both margins would consume it.
    near, far = orig_long_edges
    if far - near > 2 * _CROSS_SAFETY:
        orig_long_edges = (near + _CROSS_SAFETY, far - _CROSS_SAFETY)

    # Scan-edge detection on original image projection (use unsmoothed for sharper edges)
    first_offset_raw = _detect_scan_edge(orig_projection, chosen_mode, expected_frames, from_end=False)
    last_offset_raw = _detect_scan_edge(orig_projection, chosen_mode, expected_frames, from_end=True)

    # Scan-direction safety margin: same reason as cross-direction.
    _SCAN_SAFETY = max(30, int(orig_scan_size * 0.001))
    if first_offset_raw is not None:
        first_offset_raw = min(first_offset_raw + _SCAN_SAFETY, orig_scan_size - 1)
    if last_offset_raw is not None:
        last_offset_raw = max(last_offset_raw - _SCAN_SAFETY, 1)

    # ------------------------------------------------------------------
    # Scale all original coordinates back to thumbnail space
    # ------------------------------------------------------------------
    thumb_scan = thumb_w if is_horizontal else thumb_h
    chosen_edges = _thumbnail_gaps(orig_chosen_edges, scan_scale, thumb_scan)
    long_edges = (int(orig_long_edges[0] * cross_scale), int(orig_long_edges[1] * cross_scale))
    prev_long_edges = (int(orig_prev_long_edges[0] * cross_scale), int(orig_prev_long_edges[1] * cross_scale))
    first_offset = int(first_offset_raw * scan_scale) if first_offset_raw is not None else 0
    last_offset = int(last_offset_raw * scan_scale) if last_offset_raw is not None else None

    # Build frames using thumbnail dimensions so relative coords match Lightroom
    frames = build_frames(chosen_edges, thumb_w, thumb_h, is_horizontal, long_edges, first_offset, last_offset)

    # Override relative coordinates with original-image precision.
    # Absolute coords stay in thumbnail space for debug/visualization compatibility.
    n = len(frames) - 1
    for i, frame in enumerate(frames):
        if is_horizontal:
            orig_left = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                orig_chosen_edges[i - 1][1] if i > 0 else 0
            )
            orig_right = last_offset_raw if (i == n and last_offset_raw is not None) else (
                orig_chosen_edges[i][0] if i < n else orig_w
            )
            orig_top, orig_bottom = orig_long_edges
        else:
            orig_top = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                orig_chosen_edges[i - 1][1] if i > 0 else 0
            )
            orig_bottom = last_offset_raw if (i == n and last_offset_raw is not None) else (
                orig_chosen_edges[i][0] if i < n else orig_h
            )
            orig_left, orig_right = orig_long_edges
        frame["relativeTop"] = round(orig_top / orig_h, 6) if orig_h > 0 else 0.0
        frame["relativeBottom"] = round(orig_bottom / orig_h, 6) if orig_h > 0 else 1.0
        frame["relativeLeft"] = round(orig_left / orig_w, 6) if orig_w > 0 else 0.0
        frame["relativeRight"] = round(orig_right / orig_w, 6) if orig_w > 0 else 1.0

    # --- Enforce strict 3:2 / 2:3 aspect ratio on MIDDLE frames only ---
    # First and last frames may be truncated by scan edges; we only force
    # exact ratio on the complete middle frames.
    if aspect_ratio and len(frames) > 0:
        n = len(frames) - 1

        # Collect scan-direction dimensions for MIDDLE frames only (index 1..n-1)
        middle_scan_dims = []
        for i in range(1, n):
            if is_horizontal:
                left_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                    orig_chosen_edges[i - 1][1] if i > 0 else 0
                )
                right_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                    orig_chosen_edges[i][0] if i < n else orig_w
                )
                middle_scan_dims.append(right_b - left_b)
            else:
                top_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                    orig_chosen_edges[i - 1][1] if i > 0 else 0
                )
                bottom_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                    orig_chosen_edges[i][0] if i < n else orig_h
                )
                middle_scan_dims.append(bottom_b - top_b)

        if middle_scan_dims:
            unified_scan_dim = int(np.median(middle_scan_dims))
        else:
            # Fallback: only 2 frames, compute from available frames
            all_scan_dims = []
            for i in range(len(frames)):
                if is_horizontal:
                    left_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                        orig_chosen_edges[i - 1][1] if i > 0 else 0
                    )
                    right_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                        orig_chosen_edges[i][0] if i < n else orig_w
                    )
                    all_scan_dims.append(right_b - left_b)
                else:
                    top_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                        orig_chosen_edges[i - 1][1] if i > 0 else 0
                    )
                    bottom_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                        orig_chosen_edges[i][0] if i < n else orig_h
                    )
                    all_scan_dims.append(bottom_b - top_b)
            unified_scan_dim = int(np.median(all_scan_dims)) if all_scan_dims else 0

        unified_cross_dim = int(round(unified_scan_dim / aspect_ratio))

        # If image doesn't have enough cross-space, shrink scan-dim to fit
        if unified_cross_dim > orig_cross_size:
            unified_cross_dim = orig_cross_size
            unified_scan_dim = int(round(unified_cross_dim * aspect_ratio))

        # Middle frames are full 135 frames — enforce strict 3:2 ratio.
        # Use the detected cross-direction span (already tightened to the
        # film-base / content boundary) as the fixed edge, then derive the
        # exact scan dimension from it: scan = cross * aspect_ratio.  This
        # shrinks the crop inward when the detected ratio is slightly wider
        # than 3:2, which eliminates the residual film-base bleed that a
        # pure outward expansion would reintroduce.
        cross_span = orig_long_edges[1] - orig_long_edges[0]
        strict_scan_dim = int(round(cross_span * aspect_ratio))

        # Rebuild MIDDLE frames with strict 3:2 dimensions
        for i, fr in enumerate(frames):
            is_middle = (0 < i < n)
            if not is_middle:
                # First / last frame: keep original scan dim, but use unified width
                # (do NOT shrink width when height is truncated)
                if is_horizontal:
                    left_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                        orig_chosen_edges[i - 1][1] if i > 0 else 0
                    )
                    right_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                        orig_chosen_edges[i][0] if i < n else orig_w
                    )
                    new_left = max(0, left_b)
                    new_right = min(orig_w, right_b)
                    fr["left"] = int(new_left * scan_scale)
                    fr["right"] = int(new_right * scan_scale)
                    fr["top"] = int(orig_long_edges[0] * cross_scale)
                    fr["bottom"] = int(orig_long_edges[1] * cross_scale)
                    fr["relativeLeft"] = round(new_left / orig_w, 6) if orig_w > 0 else 0.0
                    fr["relativeRight"] = round(new_right / orig_w, 6) if orig_w > 0 else 1.0
                    fr["relativeTop"] = round(orig_long_edges[0] / orig_h, 6) if orig_h > 0 else 0.0
                    fr["relativeBottom"] = round(orig_long_edges[1] / orig_h, 6) if orig_h > 0 else 1.0
                    fr["frameWidth"] = new_right - new_left
                else:
                    top_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                        orig_chosen_edges[i - 1][1] if i > 0 else 0
                    )
                    bottom_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                        orig_chosen_edges[i][0] if i < n else orig_h
                    )
                    new_top = max(0, top_b)
                    new_bottom = min(orig_h, bottom_b)
                    fr["top"] = int(new_top * scan_scale)
                    fr["bottom"] = int(new_bottom * scan_scale)
                    fr["left"] = int(orig_long_edges[0] * cross_scale)
                    fr["right"] = int(orig_long_edges[1] * cross_scale)
                    fr["relativeTop"] = round(new_top / orig_h, 6) if orig_h > 0 else 0.0
                    fr["relativeBottom"] = round(new_bottom / orig_h, 6) if orig_h > 0 else 1.0
                    fr["relativeLeft"] = round(orig_long_edges[0] / orig_w, 6) if orig_w > 0 else 0.0
                    fr["relativeRight"] = round(orig_long_edges[1] / orig_w, 6) if orig_w > 0 else 1.0
                    fr["frameWidth"] = new_bottom - new_top
                continue

            if is_horizontal:
                left_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                    orig_chosen_edges[i - 1][1] if i > 0 else 0
                )
                right_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                    orig_chosen_edges[i][0] if i < n else orig_w
                )
                center_scan = (left_b + right_b) // 2
                new_left = max(0, center_scan - strict_scan_dim // 2)
                new_right = min(orig_w, new_left + strict_scan_dim)
                if new_right > orig_w:
                    new_right = orig_w
                    new_left = max(0, new_right - strict_scan_dim)

                # --- Hard-clamp protection: never cross the gap centre into a
                # neighbouring middle frame.
                prev_gap_center = (orig_chosen_edges[i - 1][0] + orig_chosen_edges[i - 1][1]) // 2
                next_gap_center = (orig_chosen_edges[i][0] + orig_chosen_edges[i][1]) // 2
                if new_left < prev_gap_center:
                    new_left = prev_gap_center
                if new_right > next_gap_center:
                    new_right = next_gap_center

                fr["left"] = int(new_left * scan_scale)
                fr["right"] = int(new_right * scan_scale)
                fr["top"] = int(orig_long_edges[0] * cross_scale)
                fr["bottom"] = int(orig_long_edges[1] * cross_scale)
                fr["relativeLeft"] = round(new_left / orig_w, 6) if orig_w > 0 else 0.0
                fr["relativeRight"] = round(new_right / orig_w, 6) if orig_w > 0 else 1.0
                fr["relativeTop"] = round(orig_long_edges[0] / orig_h, 6) if orig_h > 0 else 0.0
                fr["relativeBottom"] = round(orig_long_edges[1] / orig_h, 6) if orig_h > 0 else 1.0
                fr["frameWidth"] = new_right - new_left
            else:
                top_b = first_offset_raw if (i == 0 and first_offset_raw is not None) else (
                    orig_chosen_edges[i - 1][1] if i > 0 else 0
                )
                bottom_b = last_offset_raw if (i == n and last_offset_raw is not None) else (
                    orig_chosen_edges[i][0] if i < n else orig_h
                )
                center_scan = (top_b + bottom_b) // 2
                new_top = max(0, center_scan - strict_scan_dim // 2)
                new_bottom = min(orig_h, new_top + strict_scan_dim)
                if new_bottom > orig_h:
                    new_bottom = orig_h
                    new_top = max(0, new_bottom - strict_scan_dim)

                # Hard-clamp protection (see horizontal branch above).
                prev_gap_center = (orig_chosen_edges[i - 1][0] + orig_chosen_edges[i - 1][1]) // 2
                next_gap_center = (orig_chosen_edges[i][0] + orig_chosen_edges[i][1]) // 2
                if new_top < prev_gap_center:
                    new_top = prev_gap_center
                if new_bottom > next_gap_center:
                    new_bottom = next_gap_center

                fr["top"] = int(new_top * scan_scale)
                fr["bottom"] = int(new_bottom * scan_scale)
                fr["left"] = int(orig_long_edges[0] * cross_scale)
                fr["right"] = int(orig_long_edges[1] * cross_scale)
                fr["relativeTop"] = round(new_top / orig_h, 6) if orig_h > 0 else 0.0
                fr["relativeBottom"] = round(new_bottom / orig_h, 6) if orig_h > 0 else 1.0
                fr["relativeLeft"] = round(orig_long_edges[0] / orig_w, 6) if orig_w > 0 else 0.0
                fr["relativeRight"] = round(orig_long_edges[1] / orig_w, 6) if orig_w > 0 else 1.0
                fr["frameWidth"] = new_bottom - new_top

        # Update thumbnail-space long edges for debug output
        long_edges = (int(orig_long_edges[0] * cross_scale), int(orig_long_edges[1] * cross_scale))

    if scan_scale < 1 or cross_scale < 1:
        _fit_thumbnail_frames(frames, chosen_edges, is_horizontal, thumb_w, thumb_h)

    rotation_estimate = estimate_rotation_with_diagnostics(
        orig_arr, expected_frames, orig_w, orig_h, is_horizontal, chosen_mode
    )
    crop_angle = rotation_estimate.angle

    # Per-frame confidence + global needsReview flag
    chosen_gap_shape = peak_shape if chosen_mode == "peak" else valley_shape
    for fr in frames:
        fr["confidence"] = round(
            _frame_confidence(
                fr, float(aspect_ratio), is_horizontal,
                chosen_gap_shape, near_long_conf, far_long_conf,
            ),
            3,
        )
    needs_review = any(
        fr.get("confidence", 0.0) < _FRAME_CONFIDENCE_REVIEW_THRESHOLD
        for fr in frames
    )

    # Coordinate sanity: reject frames that would invert after INSET in Lightroom
    for fr in frames:
        if fr.get("relativeLeft", 0) >= fr.get("relativeRight", 1):
            needs_review = True
        if fr.get("relativeTop", 0) >= fr.get("relativeBottom", 1):
            needs_review = True
        scan_dim = (fr.get("right", 0) - fr.get("left", 0)) if is_horizontal else (fr.get("bottom", 0) - fr.get("top", 0))
        if scan_dim <= 0:
            needs_review = True

    elapsed = time.time() - t0

    debug_info = {
        "imageHeight": thumb_h,
        "imageWidth": thumb_w,
        "isHorizontal": is_horizontal,
        "usedOriginalForLongEdge": original_path is not None,
        "loader": orig_loader,
        "decodedWidth": orig_w,
        "decodedHeight": orig_h,
        "lrWidth": lr_width,
        "lrHeight": lr_height,
        "gapEdges": chosen_edges,
        "longEdges": long_edges,
        "prevLongEdges": prev_long_edges,
        "mode": chosen_mode,
        "channelMode": channel_mode,
        "valleyVariance": round(valley_variance, 2),
        "peakVariance": round(peak_variance, 2),
    }
    if auto_detected:
        debug_info["autoDetectedFrames"] = expected_frames
    debug_info["aspectRatio"] = round(float(aspect_ratio), 4)
    if auto_aspect_raw is not None:
        debug_info["autoAspectRaw"] = round(float(auto_aspect_raw), 4)
    debug_info["longEdgeConfidence"] = {
        "near": round(near_long_conf, 3),
        "far": round(far_long_conf, 3),
        "near_diag": near_long_diag,
        "far_diag": far_long_diag,
    }
    debug_info["rotationEstimate"] = rotation_estimate.as_dict()

    # ---- needsReview fuse: never return suspicious coordinates to Lightroom ----
    if needs_review:
        result = {
            "error": "检测结果可疑：帧边界置信度过低或坐标异常。可能原因：分辨率过低、扫描方向与预期不符、胶片格式选择错误。建议导出为 TIFF/JPEG 后重试，或手动指定胶片格式。",
            "needsReview": True,
            "debug": debug_info,
        }
        if include_review_frames:
            result.update({
                "frameCount": len(frames),
                "sourceWidth": thumb_w,
                "sourceHeight": thumb_h,
                "frames": frames,
                "cropAngle": round(crop_angle, 2),
            })
        return result

    return {
        "frameCount": len(frames),
        "sourceWidth": thumb_w,
        "sourceHeight": thumb_h,
        "frames": frames,
        "cropAngle": round(crop_angle, 2),
        "needsReview": needs_review,
        "debug": debug_info,
    }


if __name__ == "__main__":
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="FilmCrop frame detector")
    parser.add_argument("image_path", help="Path to the image to analyse")
    parser.add_argument("--frames", type=int, default=6, help="Expected number of frames (0=auto)")
    parser.add_argument("--cleanup-scale", type=float, default=0.5, help="Gap cleanup scale factor")
    parser.add_argument("--original", type=str, default=None, help="Path to original full-res image")
    parser.add_argument("--lr-width", type=int, default=None, help="Lightroom source width")
    parser.add_argument("--lr-height", type=int, default=None, help="Lightroom source height")
    args = parser.parse_args()

    if not Path(args.image_path).exists():
        print(json.dumps({"error": f"file not found: {args.image_path}"}), file=sys.stderr)
        sys.exit(1)

    result = analyze_image(
        args.image_path,
        args.frames,
        args.cleanup_scale,
        args.original,
        lr_width=args.lr_width,
        lr_height=args.lr_height,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
