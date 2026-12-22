import struct
import tempfile
import unittest
from pathlib import Path

from negativecutter_captureone.metadata import read_orientation, read_tiff_orientation


def classic_tiff(endian, orientation):
    order = b"II" if endian == "<" else b"MM"
    header = order + struct.pack(endian + "H", 42) + struct.pack(endian + "I", 8)
    entry = (
        struct.pack(endian + "HHI", 274, 3, 1)
        + struct.pack(endian + "H", orientation)
        + b"\0\0"
    )
    return header + struct.pack(endian + "H", 1) + entry + struct.pack(endian + "I", 0)


def big_tiff(endian, orientation):
    order = b"II" if endian == "<" else b"MM"
    header = (
        order
        + struct.pack(endian + "H", 43)
        + struct.pack(endian + "HH", 8, 0)
        + struct.pack(endian + "Q", 16)
    )
    entry = (
        struct.pack(endian + "HHQ", 274, 3, 1)
        + struct.pack(endian + "H", orientation)
        + b"\0" * 6
    )
    return header + struct.pack(endian + "Q", 1) + entry + struct.pack(endian + "Q", 0)


class MetadataTests(unittest.TestCase):
    def write(self, payload, suffix=".tif"):
        handle = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        path = Path(handle.name)
        try:
            handle.write(payload)
        finally:
            handle.close()
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_reads_classic_tiff_both_byte_orders(self):
        for endian in ("<", ">"):
            with self.subTest(endian=endian):
                self.assertEqual(read_tiff_orientation(self.write(classic_tiff(endian, 7))), 7)

    def test_reads_bigtiff_both_byte_orders(self):
        for endian in ("<", ">"):
            with self.subTest(endian=endian):
                self.assertEqual(read_tiff_orientation(self.write(big_tiff(endian, 5))), 5)

    def test_dng_routes_through_tiff_reader(self):
        self.assertEqual(read_orientation(self.write(classic_tiff("<", 6), ".dng")), 6)

    def test_malformed_and_non_tiff_inputs_fail_closed(self):
        self.assertIsNone(read_tiff_orientation(self.write(b"not-a-tiff")))
        self.assertIsNone(read_orientation(self.write(b"data", ".jpg")))


if __name__ == "__main__":
    unittest.main()


def jpeg_with_exif(tiff_payload, with_jfif=True):
    exif_block = b"Exif\0\0" + tiff_payload
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif_block) + 2) + exif_block
    jfif = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" if with_jfif else b""
    return b"\xff\xd8" + jfif + app1 + b"\xff\xd9"


class JpegMetadataTests(unittest.TestCase):
    def test_reads_exif_orientation_5_to_8_both_endians(self):
        for orientation in (2, 3, 4, 5, 6, 7, 8):
            for endian in ("<", ">"):
                with self.subTest(orientation=orientation, endian=endian):
                    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
                    try:
                        tmp.write(jpeg_with_exif(classic_tiff(endian, orientation)))
                    finally:
                        tmp.close()
                    self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
                    self.assertEqual(read_orientation(Path(tmp.name)), orientation)

    def test_malformed_jpeg_fails_closed(self):
        for payload in (b"\xff\xd8\xff\xd9", b"\xff\xd8\xff\xe1\x00\x20Exif\0\0II", b"\xff\xd8\xff\xe1\x00\x02\xff\xd9"):
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp.write(payload)
                name = tmp.name
            self.addCleanup(Path(name).unlink, missing_ok=True)
            self.assertIsNone(read_orientation(Path(name)))
