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
