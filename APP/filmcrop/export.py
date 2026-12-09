"""
FilmCrop export utilities: JSON sidecar, XMP sidecar, and cropped image export.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from PIL import Image
import numpy as np


def _bits_per_sample(img: Image.Image) -> int:
    tags = getattr(img, "tag_v2", None)
    bits = tags.get(258) if tags is not None else None
    if isinstance(bits, (tuple, list)) and bits:
        return max(int(value) for value in bits)
    if isinstance(bits, int):
        return bits
    return 16 if img.mode in ("I;16", "I;16B", "I;16N", "I") else 8


def _apply_tiff_orientation(arr: np.ndarray, orientation: int) -> np.ndarray:
    if orientation == 2:
        return np.fliplr(arr)
    if orientation == 3:
        return np.rot90(arr, 2)
    if orientation == 4:
        return np.flipud(arr)
    if orientation == 5:
        return np.swapaxes(arr, 0, 1)
    if orientation == 6:
        return np.rot90(arr, 3)
    if orientation == 7:
        return np.flip(np.swapaxes(arr, 0, 1), axis=(0, 1))
    if orientation == 8:
        return np.rot90(arr, 1)
    return arr


def _load_16bit_tiff(path: str, orientation: int) -> np.ndarray:
    from filmcrop._vendor import tifffile

    try:
        arr = tifffile.memmap(path)
    except ValueError:
        arr = tifffile.imread(path)
    return _apply_tiff_orientation(arr, orientation)


def to_json(frames: list, source_width: int, source_height: int, crop_angle: float = 0.0, debug: dict | None = None) -> str:
    """Serialize frame data to the legacy detect_thumb.py JSON format."""
    data: dict = {
        "frameCount": len(frames),
        "sourceWidth": source_width,
        "sourceHeight": source_height,
        "cropAngle": round(crop_angle, 2),
        "frames": frames,
    }
    if debug is not None:
        data["debug"] = debug
    return json.dumps(data, indent=2, ensure_ascii=False)


def to_xmp(
    frames: list,
    source_width: int,
    source_height: int,
    image_name: str = "image",
    crop_angle: float = 0.0,
) -> str:
    """
    Generate an XMP sidecar string with per-frame crop metadata.

    The output is a single XMP file that contains:

    * Standard Adobe Camera Raw (``crs:``) crop fields for the first
      frame so Lightroom can read a native crop rectangle directly.
    * A custom ``filmcrop:Frames`` RDF sequence preserving all detected
      frame boundaries with both pixel and relative coordinates.
    * Required Dublin Core (``dc:title``) and XMP Media Management
      (``xmpMM:DocumentID``) fields.

    Parameters
    ----------
    frames :
        List of frame dicts (must contain ``index``, ``top``, ``bottom``,
        ``left``, ``right``, ``relativeTop``, ``relativeBottom``,
        ``relativeLeft``, ``relativeRight``).
    source_width, source_height :
        Dimensions of the source image in pixels.
    image_name :
        Value for ``dc:title`` (XML-escaped automatically).
    crop_angle :
        Rotation angle in degrees for the first-frame ``crs:CropAngle``.

    Returns
    -------
    str
        Well-formed XMP XML.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    safe_title = escape(image_name, {"\"": "&quot;"})
    doc_id = "xmp.did:filmcrop"

    # First-frame standard Camera Raw crop (relative 0-1)
    if frames:
        first = frames[0]
        crs_top = first.get("relativeTop", 0.0)
        crs_left = first.get("relativeLeft", 0.0)
        crs_bottom = first.get("relativeBottom", 1.0)
        crs_right = first.get("relativeRight", 1.0)
    else:
        crs_top = crs_left = 0.0
        crs_bottom = crs_right = 1.0

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">',
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"',
        '           xmlns:xmp="http://ns.adobe.com/xap/1.0/"',
        '           xmlns:dc="http://purl.org/dc/elements/1.1/"',
        '           xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"',
        '           xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"',
        '           xmlns:filmcrop="http://filmcrop.io/ns/1.0/">',
        '    <rdf:Description rdf:about=""',
        f'                     dc:title="{safe_title}"',
        f'                     xmp:CreateDate="{now}"',
        f'                     xmpMM:DocumentID="{doc_id}"',
        '                     crs:HasCrop="True"',
        f'                     crs:CropTop="{crs_top:.6f}"',
        f'                     crs:CropLeft="{crs_left:.6f}"',
        f'                     crs:CropBottom="{crs_bottom:.6f}"',
        f'                     crs:CropRight="{crs_right:.6f}"',
        f'                     crs:CropAngle="{crop_angle:.2f}">',
        '      <filmcrop:Frames>',
        '        <rdf:Seq>',
    ]

    for frame in frames:
        lines.append("          <rdf:li>")
        lines.append("            <rdf:Description")
        for key in (
            "index",
            "relativeTop",
            "relativeBottom",
            "relativeLeft",
            "relativeRight",
            "top",
            "bottom",
            "left",
            "right",
        ):
            val = frame.get(key)
            if val is None:
                default = 0 if key != "index" else 0
                if key in ("bottom", "right"):
                    default = source_height if key == "bottom" else source_width
                val = default
            lines.append(f'              filmcrop:{key}="{val}"')
        lines.append("            />")
        lines.append("          </rdf:li>")

    lines.extend([
        "        </rdf:Seq>",
        "      </filmcrop:Frames>",
        "    </rdf:Description>",
        "  </rdf:RDF>",
        "</x:xmpmeta>",
        "",
    ])

    return "\n".join(lines)


def validate_xmp(xmp_string: str) -> tuple[bool, str]:
    """
    Perform a basic structural validation of an XMP string.

    Checks:
    * Well-formed XML
    * Presence of ``xmpMM:DocumentID``
    * Presence of ``dc:title``
    * Presence of ``filmcrop:Frames/rdf:Seq``
    * At least one ``rdf:li`` with ``filmcrop:index``

    Returns
    -------
    tuple[bool, str]
        ``(is_valid, message)``
    """
    try:
        root = ET.fromstring(xmp_string)
    except ET.ParseError as exc:
        return False, f"XML parse error: {exc}"

    # XMP uses many namespaces; search broadly
    text = xmp_string
    required = {
        "xmpMM:DocumentID": "xmpMM:DocumentID" in text,
        "dc:title": 'dc:title=' in text or 'dc:title="' in text,
        "filmcrop:Frames": "filmcrop:Frames" in text,
        "rdf:Seq": "<rdf:Seq>" in text,
    }

    missing = [k for k, v in required.items() if not v]
    if missing:
        return False, f"Missing required elements: {', '.join(missing)}"

    if "filmcrop:index" not in text:
        return False, "No filmcrop:index attributes found in frame list"

    return True, "XMP structure looks valid"


def crop_and_save(
    image_path: str,
    frames: list,
    output_dir: str,
    fmt: str = "tiff",
    quality: int = 95,
    color_space: str = "sRGB",
    on_frame: "callable | None" = None,
    is_cancelled: "callable | None" = None,
    crop_target: str = "card",
) -> List[str]:
    """
    Crop each frame from *image_path* and save to *output_dir*.

    Uses Pillow for standard formats and a memory-mapped TIFF path for
    16-bit RGB TIFF output so channel depth is not silently reduced.

    Parameters
    ----------
    fmt : str
        Output format: ``tiff``, ``jpeg``, or ``png``.
    quality : int
        JPEG quality (1-100); ignored for TIFF/PNG.
    color_space : str
        ICC profile hint (``sRGB`` or ``Adobe RGB``).  The original
        image's ICC profile is preserved when possible; for JPEG
        exports the profile is embedded if the source contained one.
    is_cancelled : callable, optional
        Checked before each frame; when it returns true the export stops
        and the files written so far are returned.
    crop_target : str
        Polaroid default: ``card`` preserves the white border; ``photo``
        rectifies only the detected photo region. Frames may override this
        with their own ``cropTarget`` value.

    Returns
    -------
    List[str]
        Paths to the written files.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    base_name = Path(image_path).stem
    written: List[str] = []

    with Image.open(image_path) as img:
        icc_profile = img.info.get("icc_profile")
        fmt_lower = fmt.lower()
        is_16bit_rgb_tiff = (
            img.format == "TIFF"
            and img.mode in ("RGB", "RGBA")
            and _bits_per_sample(img) > 8
            and fmt_lower in ("tiff", "tif")
        )
        tiff_array = None
        if is_16bit_rgb_tiff:
            orientation = int(img.tag_v2.get(274, 1))
            tiff_array = _load_16bit_tiff(image_path, orientation)

        for frame in frames:
            if is_cancelled is not None and is_cancelled():
                break
            left = frame.get("left", 0)
            top = frame.get("top", 0)
            right = frame.get("right", img.width)
            bottom = frame.get("bottom", img.height)
            idx = frame.get("index", 1)
            suffix = f"_frame_{idx:02d}"
            save_kwargs: dict = {"icc_profile": icc_profile} if icc_profile else {}

            instant_array = None
            if frame.get("corners"):
                from negativecutter_core.polaroid import (
                    best_border_rotation,
                    quad_output_size,
                    rectify_card,
                    rectify_points,
                )

                target = str(frame.get("cropTarget", crop_target)).strip().lower()
                if target not in ("card", "photo"):
                    raise ValueError(f"unknown polaroid crop target: {target!r}")
                quad = frame.get("photoBox") if target == "photo" else frame.get("corners")
                if not quad:
                    # A requested borderless crop is impossible without a photo quad.
                    continue
                quad = np.asarray(quad, dtype=np.float64)
                if quad.shape != (4, 2) or not np.isfinite(quad).all():
                    raise ValueError("invalid polaroid corner metadata")
                edges = np.linalg.norm(np.roll(quad, -1, axis=0) - quad, axis=1)
                out_w = int(round(max(edges[0], edges[2])))
                out_h = int(round(max(edges[1], edges[3])))
                if out_w < 2 or out_h < 2:
                    continue
                source_array = tiff_array if tiff_array is not None else np.array(img)
                instant_array = rectify_card(source_array, quad, out_w, out_h)
                card_quad = np.asarray(frame["corners"], dtype=np.float64)
                card_w, card_h = quad_output_size(card_quad)
                photo_in_card = rectify_points(
                    frame["photoBox"], card_quad, card_w, card_h) \
                    if frame.get("photoBox") else None
                if target == "card":
                    probe_card = instant_array
                else:
                    probe_h = 480
                    probe_w = max(2, int(round(probe_h * card_w / max(card_h, 1))))
                    probe_card = rectify_card(source_array, card_quad, probe_w, probe_h)
                rotation = (best_border_rotation(probe_card, photo_in_card,
                                                 card_h, card_w)
                            if photo_in_card is not None
                            else card_border_rotation(probe_card))
                if rotation:
                    instant_array = np.rot90(instant_array, rotation)

            if tiff_array is not None:
                from filmcrop._vendor import tifffile

                dest = out / f"{base_name}{suffix}.tif"
                crop_array = (
                    instant_array if instant_array is not None
                    else tiff_array[top:bottom, left:right]
                )
                write_kwargs: dict = {"metadata": None}
                if crop_array.ndim == 3 and crop_array.shape[2] >= 3:
                    write_kwargs["photometric"] = "rgb"
                if icc_profile:
                    write_kwargs["extratags"] = [
                        (34675, "B", len(icc_profile), icc_profile, False)
                    ]
                tifffile.imwrite(dest, crop_array, **write_kwargs)
            else:
                crop = (
                    Image.fromarray(instant_array) if instant_array is not None
                    else img.crop((left, top, right, bottom))
                )
                if fmt_lower in ("tiff", "tif"):
                    dest = out / f"{base_name}{suffix}.tif"
                    crop.save(dest, format="TIFF", **save_kwargs)
                elif fmt_lower in ("jpeg", "jpg"):
                    dest = out / f"{base_name}{suffix}.jpg"
                    if crop.mode in ("I", "I;16", "I;16B", "I;16N", "RGBA"):
                        crop = crop.convert("RGB")
                    save_kwargs["quality"] = quality
                    crop.save(dest, format="JPEG", **save_kwargs)
                else:
                    dest = out / f"{base_name}{suffix}.png"
                    crop.save(dest, format="PNG", **save_kwargs)

            written.append(str(dest))
            if on_frame is not None:
                on_frame(idx, str(dest))

    return written
