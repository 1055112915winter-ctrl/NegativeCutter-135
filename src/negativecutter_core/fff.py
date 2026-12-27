"""Hasselblad Flextight 3F (.fff) decoding.

FlexColor 3F files are extended TIFF containers holding linear 16-bit RGB
pixels (usually uncompressed, sometimes planar or in a non-zero IFD alongside
smaller preview IFDs), not Bayer camera RAW. rawpy rejects them; Pillow
downgrades 16-bit RGB to 8-bit and cannot open planar variants.

This loader inspects the TIFF IFD chain directly, selects the largest image
IFD as the primary page, and decodes it via OpenCV (libtiff, lossless 16-bit)
when possible, with a pure-Python strip reader for planar / non-IFD0 pages and
Pillow / rawpy fallbacks. No third-party tifffile dependency is required.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any, Optional

import numpy as np

_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}


def _apply_orientation(arr: np.ndarray, orientation: int) -> np.ndarray:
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


def _read_tag_values(
    fh, type_id: int, count: int, value_field: bytes, endian: str, file_size: int
):
    size = _TYPE_SIZES.get(type_id, 1) * count
    if size <= 4:
        raw = value_field[:size]
    else:
        offset = struct.unpack(endian + "I", value_field)[0]
        if offset + size > file_size or count > 100_000_000:
            return None
        fh.seek(offset)
        raw = fh.read(size)
        if len(raw) != size:
            return None
    try:
        if type_id == 3:
            return list(struct.unpack(endian + "H" * count, raw))
        if type_id == 4:
            return list(struct.unpack(endian + "I" * count, raw))
        if type_id == 1 or type_id == 7:
            return list(raw)
        if type_id == 6:
            return list(struct.unpack(endian + "b" * count, raw))
        if type_id == 9:
            return list(struct.unpack(endian + "i" * count, raw))
        if type_id == 5:
            vals = struct.unpack(endian + "I" * (2 * count), raw)
            return [vals[i] / max(vals[i + 1], 1) for i in range(0, 2 * count, 2)]
        if type_id == 2:
            return raw.split(b"\x00")[0].decode("ascii", errors="replace")
        if type_id == 8:
            return list(struct.unpack(endian + "h" * count, raw))
        if type_id == 11:
            return list(struct.unpack(endian + "f" * count, raw))
    except (struct.error, ValueError):
        return None
    return None


def _parse_ifd(fh, offset: int, endian: str, file_size: int) -> tuple[dict, int]:
    if offset <= 0 or offset + 2 > file_size:
        return {}, 0
    fh.seek(offset)
    raw_n = fh.read(2)
    if len(raw_n) != 2:
        return {}, 0
    n_entries = struct.unpack(endian + "H", raw_n)[0]
    if n_entries > 4096 or offset + 2 + 12 * n_entries + 4 > file_size:
        return {}, 0
    entries_raw = fh.read(12 * n_entries)
    next_raw = fh.read(4)
    tags: dict[int, Any] = {}
    for i in range(n_entries):
        entry = entries_raw[i * 12:(i + 1) * 12]
        tag, type_id, count = struct.unpack(endian + "HHI", entry[:8])
        vals = _read_tag_values(fh, type_id, count, entry[8:12], endian, file_size)
        if vals is not None:
            tags[tag] = vals
    next_offset = struct.unpack(endian + "I", next_raw)[0] if len(next_raw) == 4 else 0
    return tags, next_offset


def _int_tag(tags: dict, tag: int, default: int) -> int:
    vals = tags.get(tag)
    if isinstance(vals, list) and vals:
        return int(vals[0])
    return int(default)


def _int_list_tag(tags: dict, tag: int) -> list[int]:
    vals = tags.get(tag)
    if isinstance(vals, list):
        return [int(v) for v in vals]
    return []


def _page_from_tags(tags: dict, chain_index: Optional[int]) -> Optional[dict]:
    w = _int_tag(tags, 256, 0)
    h = _int_tag(tags, 257, 0)
    offsets = _int_list_tag(tags, 273)
    counts = _int_list_tag(tags, 279)
    if w <= 0 or h <= 0 or not offsets or not counts:
        return None
    spp = _int_tag(tags, 277, 1)
    bps_list = _int_list_tag(tags, 258) or [8]
    bps = max(bps_list)
    return {
        "width": w,
        "height": h,
        "chain_index": chain_index,
        "tags": tags,
        "compression": _int_tag(tags, 259, 1),
        "bits_per_sample": bps,
        "samples_per_pixel": spp,
        "photometric": _int_tag(tags, 262, 1),
        "planar_config": _int_tag(tags, 284, 1),
        "rows_per_strip": _int_tag(tags, 278, h) or h,
        "orientation": _int_tag(tags, 274, 1),
        "strip_offsets": offsets,
        "strip_byte_counts": counts,
    }


def list_tiff_image_pages(path: str) -> tuple[str, list[dict]]:
    """Return (endian, image pages) sorted by IFD discovery order."""
    pages: list[dict] = []
    with open(path, "rb") as fh:
        header = fh.read(8)
        if len(header) != 8 or header[:2] not in (b"II", b"MM"):
            raise ValueError(f"Not a TIFF-based .fff file: {path}")
        endian = "<" if header[:2] == b"II" else ">"
        magic = struct.unpack(endian + "H", header[2:4])[0]
        if magic != 42:
            raise ValueError(f"Unsupported TIFF magic {magic} in .fff: {path}")
        file_size = Path(path).stat().st_size
        offset = struct.unpack(endian + "I", header[4:8])[0]
        visited = set()
        chain_index = 0
        pending_subifds: list[int] = []
        while offset and offset not in visited and chain_index < 256:
            visited.add(offset)
            tags, offset = _parse_ifd(fh, offset, endian, file_size)
            page = _page_from_tags(tags, chain_index)
            if page is not None:
                pages.append(page)
            sub = _int_list_tag(tags, 330)
            pending_subifds.extend(o for o in sub if o and o not in visited)
            chain_index += 1
        while pending_subifds:
            sub_off = pending_subifds.pop(0)
            if sub_off in visited:
                continue
            visited.add(sub_off)
            tags, next_sub = _parse_ifd(fh, sub_off, endian, file_size)
            page = _page_from_tags(tags, None)
            if page is not None:
                pages.append(page)
            for o in _int_list_tag(tags, 330):
                if o and o not in visited:
                    pending_subifds.append(o)
            if next_sub and next_sub not in visited:
                pending_subifds.append(next_sub)
    return endian, pages


def _select_primary_page(pages: list[dict]) -> dict:
    return max(
        pages,
        key=lambda p: (
            p["width"] * p["height"],
            sum(p["strip_byte_counts"]),
            -(p["chain_index"] if p["chain_index"] is not None else 999),
        ),
    )


def _unpack_packbits(data: bytes, expected: int) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n and len(out) < expected:
        header = data[i]
        i += 1
        if header <= 127:
            length = header + 1
            out.extend(data[i:i + length])
            i += length
        elif header >= 129:
            length = 257 - header
            if i < n:
                out.extend(data[i:i + 1] * length)
                i += 1
        else:
            continue
    return bytes(out)


def _decompress_strip(raw: bytes, compression: int, expected: int) -> bytes:
    if compression == 1:
        return raw
    if compression == 32773:
        return _unpack_packbits(raw, expected)
    if compression in (8, 32946):
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -15)
    raise ValueError(f"Unsupported strip compression {compression}")


def _read_pure_strips(path: str, page: dict, endian: str) -> np.ndarray:
    bps = page["bits_per_sample"]
    if bps not in (8, 16):
        raise ValueError(f"Unsupported BitsPerSample {bps}")
    bytes_per_sample = bps // 8
    dtype = np.dtype(("<u2" if endian == "<" else ">u2") if bps == 16 else "u1")
    w = page["width"]
    h = page["height"]
    spp = page["samples_per_pixel"]
    planar = page["planar_config"] == 2
    rps = max(1, page["rows_per_strip"])
    strips_per_plane = (h + rps - 1) // rps
    compression = page["compression"]
    offsets = page["strip_offsets"]
    counts = page["strip_byte_counts"]
    if len(offsets) < (strips_per_plane * (spp if planar else 1)):
        raise ValueError("Not enough strip offsets for image layout")

    def read_row_block(strip_idx: int, rows: int, channels: int) -> np.ndarray:
        o = offsets[strip_idx]
        c = counts[strip_idx] if strip_idx < len(counts) else 0
        expected = rows * w * channels * bytes_per_sample
        with open(path, "rb") as fh:
            fh.seek(o)
            raw = fh.read(c)
        if len(raw) != c:
            raise ValueError("Truncated strip data in .fff")
        dec = _decompress_strip(raw, compression, expected)
        if len(dec) < expected:
            raise ValueError(f"Short decoded strip: {len(dec)} < {expected}")
        arr = np.frombuffer(dec[:expected], dtype=dtype)
        return arr.reshape(rows, w, channels)

    if planar:
        planes = []
        for c in range(min(spp, 3)):
            blocks = []
            for s in range(strips_per_plane):
                r0 = s * rps
                rows = min(rps, h - r0)
                blk = read_row_block(c * strips_per_plane + s, rows, 1)[:, :, 0]
                blocks.append(blk)
            plane = np.concatenate(blocks, axis=0)[:h]
            planes.append(np.asarray(plane, dtype=np.uint16 if bps == 16 else np.uint8))
        arr = np.stack(planes, axis=-1)
    else:
        blocks = []
        for s in range(strips_per_plane):
            r0 = s * rps
            rows = min(rps, h - r0)
            blocks.append(read_row_block(s, rows, spp))
        full = np.concatenate(blocks, axis=0)[:h]
        if spp == 1:
            arr = full[:, :, 0]
        elif spp >= 3:
            arr = full[:, :, :3]
        else:
            arr = full[:, :, 0]
        arr = np.asarray(arr, dtype=np.uint16 if bps == 16 else np.uint8)

    if page["photometric"] == 0:
        arr = (65535 - arr) if arr.dtype == np.uint16 else (255 - arr)
    return np.ascontiguousarray(arr)


def _read_cv2(path: str, page: dict) -> Optional[np.ndarray]:
    if page["chain_index"] != 0 or page["planar_config"] == 2:
        return None
    try:
        import cv2
    except ImportError:
        return None
    logging_mod = getattr(getattr(cv2, "utils", None), "logging", None)
    prev_level = None
    try:
        if logging_mod is not None:
            prev_level = logging_mod.getLogLevel()
            logging_mod.setLogLevel(logging_mod.LOG_LEVEL_SILENT)
        arr = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    except Exception:
        return None
    finally:
        if logging_mod is not None and prev_level is not None:
            logging_mod.setLogLevel(prev_level)
    if arr is None or arr.shape[0] != page["height"] or arr.shape[1] != page["width"]:
        return None
    if arr.ndim == 3:
        if arr.shape[2] == 4:
            arr = arr[:, :, :3]
        arr = np.ascontiguousarray(arr[:, :, ::-1])
    return np.ascontiguousarray(arr)


def _read_pillow(path: str, page: dict) -> Optional[np.ndarray]:
    from PIL import Image

    try:
        with Image.open(path) as im:
            chain_index = page.get("chain_index")
            if chain_index is not None and chain_index > 0:
                im.seek(chain_index)
            if im.size != (page["width"], page["height"]):
                return None
            if im.mode in ("I;16", "I;16B", "I;16N", "I"):
                arr = np.array(im, dtype=np.uint16)
            elif im.mode == "L":
                arr = np.array(im)
            else:
                arr = np.array(im.convert("RGB"))
    except Exception:
        return None
    return arr


def _read_rawpy_fallback(path: str) -> np.ndarray:
    import rawpy

    with rawpy.imread(path) as raw:
        arr = np.array(raw.raw_image_visible)
    return np.ascontiguousarray(arr)


def _load_fff_with_loader(path: str) -> tuple[np.ndarray, str]:
    endian = "<"
    page = None
    try:
        endian, pages = list_tiff_image_pages(path)
        if pages:
            page = _select_primary_page(pages)
    except Exception:
        page = None

    if page is not None:
        orientation = page["orientation"]
        arr = _read_cv2(path, page)
        if arr is not None:
            return np.ascontiguousarray(_apply_orientation(arr, orientation)), "fff_cv2"

        if page["compression"] != 5:
            try:
                arr = _read_pure_strips(path, page, endian)
                return np.ascontiguousarray(_apply_orientation(arr, orientation)), "fff_tiff"
            except Exception:
                pass

        arr = _read_pillow(path, page)
        if arr is not None:
            return np.ascontiguousarray(_apply_orientation(arr, orientation)), "fff_pillow"

        try:
            arr = _read_pure_strips(path, page, endian)
            return np.ascontiguousarray(_apply_orientation(arr, orientation)), "fff_tiff"
        except Exception:
            pass

    try:
        arr = _read_rawpy_fallback(path)
        return arr, "fff_rawpy"
    except Exception as exc:
        raise ValueError(f"无法解码 .fff 文件: {Path(path).name} ({exc})") from exc


def load_fff_array(path: str) -> np.ndarray:
    """Decode a .fff file to a full-resolution uint8/uint16 grayscale or RGB array."""
    arr, _loader = _load_fff_with_loader(path)
    return arr


def load_fff_preview_array(path: str) -> tuple[np.ndarray, str, int]:
    """Decode .fff for GUI display/cropping, returning (array, loader, bit_depth)."""
    arr, loader = _load_fff_with_loader(path)
    bit_depth = 16 if arr.dtype == np.uint16 else 8
    return arr, loader, bit_depth
