"""Map detector rectangles into Capture One's pixel crop contract."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


class GeometryError(ValueError):
    """Raised when detector and Capture One coordinate spaces cannot align safely."""


@dataclass(frozen=True)
class CaptureOneCrop:
    index: int
    center_x: int
    center_y: int
    width: int
    height: int

    def as_dict(self) -> Dict[str, int]:
        return {
            "index": self.index,
            "centerX": self.center_x,
            "centerY": self.center_y,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class CaptureOnePlan:
    crops: Tuple[CaptureOneCrop, ...]
    rotation: float
    detector_width: int
    detector_height: int
    capture_one_width: int
    capture_one_height: int
    metadata_orientation: Optional[int]
    applied_orientation: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "frameCount": len(self.crops),
            "rotation": self.rotation,
            "detectorSize": [self.detector_width, self.detector_height],
            "captureOneSize": [self.capture_one_width, self.capture_one_height],
            "metadataOrientation": self.metadata_orientation,
            "appliedOrientation": self.applied_orientation,
            "frames": [crop.as_dict() for crop in self.crops],
        }


def _finite(value: Any, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise GeometryError("invalid %s" % name) from exc
    if not math.isfinite(parsed):
        raise GeometryError("non-finite %s" % name)
    return parsed


def _dimensions_match(
    first: Sequence[int],
    second: Sequence[int],
    tolerance: int = 2,
) -> bool:
    return (
        abs(int(first[0]) - int(second[0])) <= tolerance
        and abs(int(first[1]) - int(second[1])) <= tolerance
    )


def choose_orientation(
    detector_width: int,
    detector_height: int,
    capture_one_width: int,
    capture_one_height: int,
    metadata_orientation: Optional[int],
) -> int:
    """Choose a safe transform from decoded pixels to Capture One crop space."""

    detector_size = (detector_width, detector_height)
    capture_one_size = (capture_one_width, capture_one_height)
    if _dimensions_match(detector_size, capture_one_size):
        # EXIF 2/3/4 preserve width and height, so dimensions alone cannot
        # expose the display transform. Capture One honors this metadata in
        # its viewer/crop space just as Lightroom does for a 180-degree turn.
        if metadata_orientation in {2, 3, 4}:
            return int(metadata_orientation)
        return 1
    if _dimensions_match(
        (detector_height, detector_width),
        capture_one_size,
    ):
        if metadata_orientation in {5, 6, 7, 8}:
            return int(metadata_orientation)
        raise GeometryError(
            "Capture One dimensions are rotated, but TIFF/DNG orientation "
            "metadata does not identify the safe transform"
        )
    raise GeometryError(
        "detector size %dx%d does not match Capture One size %dx%d"
        % (
            detector_width,
            detector_height,
            capture_one_width,
            capture_one_height,
        )
    )


def transform_rect(
    rect: Iterable[float],
    orientation: int,
) -> Tuple[float, float, float, float]:
    """Transform top-origin ``(top,bottom,left,right)`` through EXIF orientation."""

    top, bottom, left, right = (_finite(item, "rectangle coordinate") for item in rect)
    if orientation == 1:
        transformed = (top, bottom, left, right)
    elif orientation == 2:
        transformed = (top, bottom, 1.0 - right, 1.0 - left)
    elif orientation == 3:
        transformed = (1.0 - bottom, 1.0 - top, 1.0 - right, 1.0 - left)
    elif orientation == 4:
        transformed = (1.0 - bottom, 1.0 - top, left, right)
    elif orientation == 5:
        transformed = (left, right, top, bottom)
    elif orientation == 6:
        transformed = (1.0 - right, 1.0 - left, top, bottom)
    elif orientation == 7:
        transformed = (1.0 - right, 1.0 - left, 1.0 - bottom, 1.0 - top)
    elif orientation == 8:
        transformed = (left, right, 1.0 - bottom, 1.0 - top)
    else:
        raise GeometryError("unsupported orientation %r" % orientation)

    top, bottom, left, right = transformed
    epsilon = 1e-6
    if top < -epsilon or left < -epsilon or bottom > 1.0 + epsilon or right > 1.0 + epsilon:
        raise GeometryError("crop rectangle lies outside the source image")
    top = min(1.0, max(0.0, top))
    bottom = min(1.0, max(0.0, bottom))
    left = min(1.0, max(0.0, left))
    right = min(1.0, max(0.0, right))
    if top >= bottom or left >= right:
        raise GeometryError("crop rectangle is inverted or empty")
    return top, bottom, left, right


def safe_rotation(angle: Any, orientation: int) -> float:
    """Keep the Lightroom safety fuse for Capture One rotation writes."""

    try:
        parsed = float(angle)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(parsed) or abs(parsed) <= 0.5 or abs(parsed) > 3.0:
        return 0.0
    if orientation in {5, 6, 7, 8}:
        parsed = -parsed
    return round(parsed, 2)


def _pixel_crop(
    index: int,
    rect: Tuple[float, float, float, float],
    width: int,
    height: int,
) -> CaptureOneCrop:
    top, bottom, left, right = rect
    crop_width = max(1, int(round((right - left) * width)))
    crop_height = max(1, int(round((bottom - top) * height)))
    center_x = int(round(((left + right) / 2.0) * width))
    # Detector coordinates originate at top-left; Capture One centerY uses
    # the bottom-left origin documented by its SDEF.
    center_y = int(round((1.0 - ((top + bottom) / 2.0)) * height))
    center_x = min(width, max(0, center_x))
    center_y = min(height, max(0, center_y))
    crop_width = min(width, crop_width)
    crop_height = min(height, crop_height)
    return CaptureOneCrop(index, center_x, center_y, crop_width, crop_height)


def build_plan(
    detection: Dict[str, Any],
    capture_one_width: int,
    capture_one_height: int,
    metadata_orientation: Optional[int],
    allow_review: bool = False,
) -> CaptureOnePlan:
    if detection.get("error"):
        raise GeometryError(str(detection["error"]))
    if detection.get("needsReview") and not allow_review:
        raise GeometryError("detector marked the result for manual review")
    detector_width = int(detection.get("sourceWidth") or 0)
    detector_height = int(detection.get("sourceHeight") or 0)
    if detector_width <= 0 or detector_height <= 0:
        raise GeometryError("detector returned invalid source dimensions")
    if capture_one_width <= 0 or capture_one_height <= 0:
        raise GeometryError("Capture One returned invalid source dimensions")
    orientation = choose_orientation(
        detector_width,
        detector_height,
        capture_one_width,
        capture_one_height,
        metadata_orientation,
    )
    raw_frames = detection.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise GeometryError("detector returned no frames")

    crops: List[CaptureOneCrop] = []
    for position, frame in enumerate(raw_frames, start=1):
        if not isinstance(frame, dict):
            raise GeometryError("detector returned a malformed frame")
        rect = transform_rect(
            (
                frame.get("relativeTop", 0.0),
                frame.get("relativeBottom", 1.0),
                frame.get("relativeLeft", 0.0),
                frame.get("relativeRight", 1.0),
            ),
            orientation,
        )
        index = int(frame.get("index") or position)
        crops.append(_pixel_crop(index, rect, capture_one_width, capture_one_height))

    return CaptureOnePlan(
        crops=tuple(crops),
        rotation=safe_rotation(detection.get("cropAngle", 0.0), orientation),
        detector_width=detector_width,
        detector_height=detector_height,
        capture_one_width=capture_one_width,
        capture_one_height=capture_one_height,
        metadata_orientation=metadata_orientation,
        applied_orientation=orientation,
    )


def build_inplace_plan(
    reviewed_frames: Any,
    width: int,
    height: int,
) -> CaptureOnePlan:
    """Convert reviewed C1-space relative rectangles into pixel crops without cloning or rotation changes."""

    if width <= 0 or height <= 0 or not isinstance(reviewed_frames, list) or not reviewed_frames:
        raise GeometryError("invalid in-place review frames or dimensions")
    crops: List[CaptureOneCrop] = []
    for position, frame in enumerate(reviewed_frames, start=1):
        if not isinstance(frame, dict):
            raise GeometryError("reviewed frame is not an object")
        rect = transform_rect(
            (
                frame.get("relativeTop", 0.0),
                frame.get("relativeBottom", 1.0),
                frame.get("relativeLeft", 0.0),
                frame.get("relativeRight", 1.0),
            ),
            1,
        )
        crops.append(_pixel_crop(position, rect, width, height))
    return CaptureOnePlan(
        crops=tuple(crops),
        rotation=0.0,
        detector_width=width,
        detector_height=height,
        capture_one_width=width,
        capture_one_height=height,
        metadata_orientation=1,
        applied_orientation=1,
    )
