import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "APP"))

from filmcrop.export import crop_and_save
from filmcrop._vendor import tifffile


class GuiColorExportTest(unittest.TestCase):
    def test_tiff_export_preserves_16bit_rgb_samples(self):
        source = FIXTURES / "rgb16_top_left.tif"
        frame = {
            "index": 1,
            "left": 2,
            "top": 2,
            "right": 14,
            "bottom": 10,
        }

        with tempfile.TemporaryDirectory() as tmp:
            with Image.open(source) as source_image:
                source_icc = source_image.info.get("icc_profile")
            [written] = crop_and_save(
                str(source),
                [frame],
                tmp,
                fmt="tiff",
                color_space="preserve",
            )
            with Image.open(written) as exported:
                bits_per_sample = exported.tag_v2.get(258)
                self.assertEqual(exported.mode, "RGB")
                self.assertEqual(tuple(bits_per_sample), (16, 16, 16))
                self.assertEqual(
                    exported.info.get("icc_profile"),
                    source_icc,
                )
                color = exported.getpixel((4, 3))

        self.assertNotEqual(color[0], color[1])
        self.assertNotEqual(color[1], color[2])

    def test_untagged_16bit_tiff_export_remains_untagged(self):
        pixels = np.zeros((8, 12, 3), dtype=np.uint16)
        pixels[:, :, 0] = 50000
        pixels[:, :, 1] = 25000
        frame = {"index": 1, "left": 2, "top": 1, "right": 10, "bottom": 7}

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "untagged.tif"
            tifffile.imwrite(source, pixels, photometric="rgb", metadata=None)
            [written] = crop_and_save(str(source), [frame], tmp, fmt="tiff")
            with Image.open(written) as exported:
                self.assertIsNone(exported.info.get("icc_profile"))

    def test_tiff_export_uses_same_orientation_as_gui_coordinates(self):
        source = FIXTURES / "rgb16_orientation7.tif"
        frame = {
            "index": 1,
            "left": 1,
            "top": 2,
            "right": 7,
            "bottom": 8,
        }
        with Image.open(source) as displayed_source:
            expected = displayed_source.getpixel((3, 4))

        with tempfile.TemporaryDirectory() as tmp:
            [written] = crop_and_save(str(source), [frame], tmp, fmt="tiff")
            with Image.open(written) as exported:
                self.assertEqual(exported.size, (6, 6))
                self.assertEqual(tuple(exported.tag_v2.get(258)), (16, 16, 16))
                actual = exported.getpixel((2, 2))

        self.assertEqual(actual, expected)

    def test_polaroid_photo_export_rectifies_instead_of_using_bounding_box(self):
        pixels = np.full((20, 24, 3), 20, dtype=np.uint8)
        pixels[2:18, 3:21] = 240
        pixels[4:15, 6:18] = 70
        frame = {
            "index": 1, "left": 3, "top": 2, "right": 21, "bottom": 18,
            "corners": [[3, 2], [20, 2], [20, 17], [3, 17]],
            "photoBox": [[6, 4], [17, 4], [17, 14], [6, 14]],
        }

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "instant.png"
            Image.fromarray(pixels).save(source)
            [written] = crop_and_save(
                str(source), [frame], tmp, fmt="png", crop_target="photo",
            )
            with Image.open(written) as exported:
                self.assertEqual(exported.size, (11, 10))
                self.assertEqual(exported.convert("RGB").getpixel((5, 5)), (70, 70, 70))
