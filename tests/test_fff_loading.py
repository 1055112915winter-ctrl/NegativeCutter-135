import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
APP = ROOT / "APP"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from negativecutter_core import detector


def _pack_values(endian: str, type_id: int, values):
    if type_id == 3:
        return struct.pack(endian + "H" * len(values), *values)
    if type_id == 4:
        return struct.pack(endian + "I" * len(values), *values)
    if type_id in (1, 7):
        return bytes(values)
    raise ValueError(f"unsupported test tag type {type_id}")


def write_test_tiff(path, pages, byte_order=">"):
    """Write a minimal multi-IFD, multi-strip TIFF without external tifffile."""
    endian = byte_order
    bo_bytes = b"MM" if endian == ">" else b"II"
    buf = bytearray(bo_bytes + struct.pack(endian + "H", 42) + b"\x00\x00\x00\x00")

    ifd_offsets = []
    for page in pages:
        data = np.asarray(page["data"])
        planar = bool(page.get("planar", False))
        height, width = data.shape[:2]
        spp = 1 if data.ndim == 2 else int(data.shape[2])
        bps = 16 if data.dtype.itemsize >= 2 else 8
        dtype = np.dtype(f"{endian}u2") if bps == 16 else np.dtype("u1")
        rows_per_strip = int(page.get("rows_per_strip", height))
        strips_per_plane = (height + rows_per_strip - 1) // rows_per_strip
        n_strips = strips_per_plane * (spp if planar else 1)

        strips_bytes = []
        if planar and spp > 1:
            for c in range(spp):
                plane = np.ascontiguousarray(data[:, :, c]).astype(dtype)
                for s in range(strips_per_plane):
                    r0 = s * rows_per_strip
                    r1 = min(height, r0 + rows_per_strip)
                    strips_bytes.append(plane[r0:r1, :].tobytes())
        else:
            arr_bytes = np.ascontiguousarray(data).astype(dtype).tobytes()
            for s in range(strips_per_plane):
                r0 = s * rows_per_strip
                r1 = min(height, r0 + rows_per_strip)
                row_bytes = width * spp * (bps // 8)
                strips_bytes.append(arr_bytes[r0 * row_bytes:r1 * row_bytes])
        assert len(strips_bytes) == n_strips

        tags = [
            (254, 4, [int(page.get("new_subfile_type", 0))]),
            (256, 4, [width]),
            (257, 4, [height]),
            (258, 3, [bps] * spp),
            (259, 3, [int(page.get("compression", 1))]),
            (262, 3, [2 if spp >= 3 else 1]),
            (273, 4, [0] * n_strips),
            (277, 3, [spp]),
            (278, 4, [rows_per_strip]),
            (279, 4, [len(b) for b in strips_bytes]),
            (284, 3, [2 if planar else 1]),
        ]
        if "orientation" in page:
            tags.append((274, 3, [int(page["orientation"])]))
        tags.sort(key=lambda item: item[0])

        ifd_offset = len(buf)
        ifd_offsets.append(ifd_offset)
        n_entries = len(tags)
        ifd_size = 2 + 12 * n_entries + 4
        extra_start = ifd_offset + ifd_size

        def build_extra(tag_list):
            eb = bytearray()
            eo = []
            for tag, typ, vals in tag_list:
                raw = _pack_values(endian, typ, vals)
                if len(raw) <= 4:
                    eo.append((tag, typ, len(vals), raw + b"\x00" * (4 - len(raw))))
                else:
                    eo.append((tag, typ, len(vals), extra_start + len(eb)))
                    eb.extend(raw)
                    if len(eb) % 2:
                        eb.append(0)
            return eb, eo

        _eb0, _eo0 = build_extra(tags)
        pixel_base = extra_start + len(_eb0)
        running = pixel_base
        offsets = []
        for sb in strips_bytes:
            offsets.append(running)
            running += len(sb)

        tags = [(t, ty, offsets if t == 273 else v) for (t, ty, v) in tags]
        extra_buf, entries_out = build_extra(tags)

        ifd_block = bytearray(ifd_size)
        struct.pack_into(endian + "H", ifd_block, 0, n_entries)
        for idx, (tag, typ, cnt, vf) in enumerate(entries_out):
            pos = 2 + 12 * idx
            struct.pack_into(endian + "HH", ifd_block, pos, tag, typ)
            struct.pack_into(endian + "I", ifd_block, pos + 4, cnt)
            if isinstance(vf, int):
                struct.pack_into(endian + "I", ifd_block, pos + 8, vf)
            else:
                ifd_block[pos + 8:pos + 12] = vf
        buf.extend(ifd_block)
        buf.extend(extra_buf)
        for sb in strips_bytes:
            buf.extend(sb)

    for i, off in enumerate(ifd_offsets):
        next_off = ifd_offsets[i + 1] if i + 1 < len(ifd_offsets) else 0
        n_entries = struct.unpack_from(endian + "H", buf, off)[0]
        struct.pack_into(endian + "I", buf, off + 2 + 12 * n_entries, next_off)
    struct.pack_into(endian + "I", buf, 4, ifd_offsets[0])
    Path(path).write_bytes(bytes(buf))


class FffDecodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nc_fff_test_")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_loads_primary_ifd0_uint16_rgb_big_endian_not_thumbnails(self):
        h, w = 120, 160
        base = np.arange(h * w, dtype=np.uint16).reshape(h, w)
        main = np.stack([(base * 3) % 65535, (base * 5) % 65535, (base * 7) % 65535], axis=-1).astype(np.uint16)
        thumb8 = np.full((30, 40, 3), 200, dtype=np.uint8)
        small16 = np.full((30, 40, 3), 12345, dtype=np.uint16)
        path = self.dir / "scan.fff"
        write_test_tiff(path, [
            {"data": main, "new_subfile_type": 0},
            {"data": thumb8, "new_subfile_type": 1},
            {"data": small16, "new_subfile_type": 0},
        ], byte_order=">")

        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape, (h, w, 3))
        self.assertEqual(arr.dtype, np.uint16)
        np.testing.assert_array_equal(arr, main)

    def test_selects_largest_ifd_when_ifd0_is_thumbnail(self):
        h, w = 150, 210
        main = np.random.default_rng(4).integers(0, 65535, size=(h, w, 3), dtype=np.uint16)
        thumb = np.zeros((25, 35, 3), dtype=np.uint8)
        path = self.dir / "thumb_first.fff"
        write_test_tiff(path, [
            {"data": thumb, "new_subfile_type": 1},
            {"data": main, "new_subfile_type": 0},
        ], byte_order="<")

        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape, (h, w, 3))
        np.testing.assert_array_equal(arr, main)

    def test_planar_separate_uint16_rgb_decodes_via_pure_python_strips(self):
        h, w = 90, 130
        main = np.random.default_rng(9).integers(0, 65535, size=(h, w, 3), dtype=np.uint16)
        path = self.dir / "planar.fff"
        write_test_tiff(path, [
            {"data": main, "planar": True, "rows_per_strip": 20},
        ], byte_order=">")

        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape, (h, w, 3))
        np.testing.assert_array_equal(arr, main)

    def test_multi_strip_offsets_rows_per_strip_decode(self):
        h, w = 100, 80
        gray16 = np.random.default_rng(11).integers(0, 65535, size=(h, w), dtype=np.uint16)
        path = self.dir / "multistrip.fff"
        write_test_tiff(path, [
            {"data": gray16, "rows_per_strip": 16},
        ], byte_order="<")
        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape, (h, w))
        np.testing.assert_array_equal(arr, gray16)

    def test_orientation_6_is_applied(self):
        h, w = 40, 60
        gray = np.arange(h * w, dtype=np.uint16).reshape(h, w)
        path = self.dir / "orient6.fff"
        write_test_tiff(path, [{"data": gray, "orientation": 6}], byte_order=">")
        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape, (w, h))
        expected = np.rot90(gray, 3)
        np.testing.assert_array_equal(arr, expected)

    def test_lzw_fff_fallback_decodes(self):
        h, w = 60, 90
        rgb = np.random.default_rng(3).integers(0, 255, size=(h, w, 3), dtype=np.uint8)
        path = self.dir / "lzw.fff"
        Image.fromarray(rgb, mode="RGB").save(path, format="TIFF", compression="tiff_lzw")
        arr = detector.load_fff_array(str(path))
        self.assertEqual(arr.shape[:2], (h, w))

    def test_detector_load_image_array_and_preview_support_fff(self):
        h, w = 80, 120
        main = np.random.default_rng(5).integers(2000, 60000, size=(h, w, 3), dtype=np.uint16)
        path = self.dir / "api.fff"
        write_test_tiff(path, [{"data": main}], byte_order=">")

        gray = detector._load_image_array(str(path), contrast_enhance=False)
        self.assertEqual(gray.shape, (h, w))
        self.assertEqual(gray.dtype, np.uint8)

        preview, loader, bit_depth = detector.load_fff_preview_array(str(path))
        self.assertEqual(preview.shape, (h, w, 3))
        self.assertEqual(bit_depth, 16)
        self.assertTrue(isinstance(loader, str) and loader)


if __name__ == "__main__":
    unittest.main()
