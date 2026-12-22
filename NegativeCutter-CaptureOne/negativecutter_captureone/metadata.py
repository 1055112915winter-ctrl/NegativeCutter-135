"""Small, dependency-free metadata readers used by the Capture One bridge."""

from __future__ import annotations

import io
import struct
from pathlib import Path
from typing import BinaryIO, Optional


_ORIENTATION_TAG = 274
_TYPE_SHORT = 3


def _read_exact(handle: BinaryIO, size: int) -> bytes:
    value = handle.read(size)
    if len(value) != size:
        raise ValueError("truncated TIFF metadata")
    return value


def _file_size(handle: BinaryIO) -> int:
    current = handle.tell()
    handle.seek(0, 2)
    size = handle.tell()
    handle.seek(current)
    return size


def _valid_orientation(value: int) -> Optional[int]:
    return value if 1 <= value <= 8 else None


def _read_classic_ifd(
    handle: BinaryIO,
    endian: str,
    ifd_offset: int,
) -> Optional[int]:
    size = _file_size(handle)
    if ifd_offset < 8 or ifd_offset + 2 > size:
        return None
    handle.seek(ifd_offset)
    entry_count = struct.unpack(endian + "H", _read_exact(handle, 2))[0]
    if entry_count > 100_000 or ifd_offset + 2 + entry_count * 12 > size:
        return None
    for _ in range(entry_count):
        entry = _read_exact(handle, 12)
        tag, value_type, count = struct.unpack(endian + "HHI", entry[:8])
        if tag != _ORIENTATION_TAG or value_type != _TYPE_SHORT or count < 1:
            continue
        if count * 2 <= 4:
            return _valid_orientation(struct.unpack(endian + "H", entry[8:10])[0])
        value_offset = struct.unpack(endian + "I", entry[8:12])[0]
        if value_offset + 2 > size:
            return None
        current = handle.tell()
        handle.seek(value_offset)
        value = struct.unpack(endian + "H", _read_exact(handle, 2))[0]
        handle.seek(current)
        return _valid_orientation(value)
    return None


def _read_bigtiff_ifd(
    handle: BinaryIO,
    endian: str,
    ifd_offset: int,
) -> Optional[int]:
    size = _file_size(handle)
    if ifd_offset < 16 or ifd_offset + 8 > size:
        return None
    handle.seek(ifd_offset)
    entry_count = struct.unpack(endian + "Q", _read_exact(handle, 8))[0]
    if entry_count > 100_000 or ifd_offset + 8 + entry_count * 20 > size:
        return None
    for _ in range(entry_count):
        entry = _read_exact(handle, 20)
        tag, value_type = struct.unpack(endian + "HH", entry[:4])
        count = struct.unpack(endian + "Q", entry[4:12])[0]
        if tag != _ORIENTATION_TAG or value_type != _TYPE_SHORT or count < 1:
            continue
        if count * 2 <= 8:
            return _valid_orientation(struct.unpack(endian + "H", entry[12:14])[0])
        value_offset = struct.unpack(endian + "Q", entry[12:20])[0]
        if value_offset + 2 > size:
            return None
        current = handle.tell()
        handle.seek(value_offset)
        value = struct.unpack(endian + "H", _read_exact(handle, 2))[0]
        handle.seek(current)
        return _valid_orientation(value)
    return None


def read_tiff_orientation(path: Path) -> Optional[int]:
    """Return TIFF/DNG EXIF orientation (1..8), or ``None`` when unavailable.

    The installed bridge deliberately uses only Python's standard library.
    Reading this single IFD tag here avoids adding Pillow as a second runtime
    dependency beside the already bundled detection engine.
    """

    try:
        with Path(path).open("rb") as handle:
            return _read_tiff_stream(handle)
    except (OSError, ValueError, struct.error):
        return None


def _read_tiff_stream(handle: BinaryIO) -> Optional[int]:
    header = _read_exact(handle, 16)
    byte_order = header[:2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return None

    magic = struct.unpack(endian + "H", header[2:4])[0]
    if magic == 42:
        ifd_offset = struct.unpack(endian + "I", header[4:8])[0]
        return _read_classic_ifd(handle, endian, ifd_offset)
    if magic == 43:
        offset_size, reserved = struct.unpack(endian + "HH", header[4:8])
        if offset_size != 8 or reserved != 0:
            return None
        ifd_offset = struct.unpack(endian + "Q", header[8:16])[0]
        return _read_bigtiff_ifd(handle, endian, ifd_offset)
    return None


def read_jpeg_orientation(path: Path) -> Optional[int]:
    """Read EXIF orientation from a JPEG APP1 segment using stdlib only."""

    try:
        with Path(path).open("rb") as handle:
            if _read_exact(handle, 2) != b"\xff\xd8":
                return None
            while True:
                marker_prefix = _read_exact(handle, 1)
                if marker_prefix != b"\xff":
                    continue
                marker_raw = _read_exact(handle, 1)
                while marker_raw == b"\xff":
                    marker_raw = _read_exact(handle, 1)
                marker = marker_raw[0]
                if marker == 0xD9:
                    return None
                if marker == 0x00 or marker == 0x01 or 0xD0 <= marker <= 0xD8:
                    continue
                seg_len = struct.unpack(">H", _read_exact(handle, 2))[0]
                if seg_len < 2:
                    return None
                payload = _read_exact(handle, seg_len - 2)
                if marker == 0xE1 and payload.startswith(b"Exif\0\0"):
                    return _read_tiff_stream(io.BytesIO(payload[6:]))
    except (OSError, ValueError, struct.error):
        return None


def read_orientation(path: Path) -> Optional[int]:
    suffix = Path(path).suffix.lower()
    if suffix in {".tif", ".tiff", ".dng"}:
        return read_tiff_orientation(Path(path))
    if suffix in {".jpg", ".jpeg"}:
        return read_jpeg_orientation(Path(path))
    return None
