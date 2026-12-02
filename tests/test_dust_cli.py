import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
ENGINE = ROOT / "NegativeCutter-135.lrplugin" / "detect_thumb.py"


def _make_dusted_tiff(path: Path, spots=((100, 100), (300, 250))) -> None:
    y = np.linspace(90, 130, 400, dtype=np.float32)[:, None]
    x = np.linspace(0, 20, 500, dtype=np.float32)[None, :]
    img = np.dstack([y + x] * 3).astype(np.uint8)
    for sx, sy in spots:
        cv2.circle(img, (sx, sy), 3, (255, 255, 255), -1)
    cv2.imwrite(str(path), img)


def _run_dust(*args):
    return subprocess.run(
        [sys.executable, str(ENGINE), "--dust-remove", *args],
        capture_output=True, text=True, timeout=120,
    )


class DustRemoveCliTest(unittest.TestCase):
    def test_success_contract_and_output_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_dusted_tiff(src)
            proc = _run_dust("--input", str(src), "--output", str(dst))

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["outputPath"], str(dst))
            self.assertEqual(payload["spotCount"], 2)
            self.assertGreater(payload["maskedPixels"], 0)
            self.assertIn("elapsedSec", payload)

            repaired = cv2.imread(str(dst))
            self.assertIsNotNone(repaired)
            self.assertLess(int(repaired[100, 100, 0]), 200)
            self.assertLess(int(repaired[250, 300, 0]), 200)

    def test_clean_image_reports_zero_spots_and_writes_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_dusted_tiff(src, spots=())
            proc = _run_dust("--input", str(src), "--output", str(dst))

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["spotCount"], 0)
            self.assertTrue(dst.is_file())

    def test_missing_input_returns_file_not_found_taxonomy(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_dust("--input", str(Path(tmp) / "nope.tif"),
                             "--output", str(Path(tmp) / "out.tif"))

        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertNotIn("ok", payload)
        self.assertEqual(payload["errorCode"], "FILE_NOT_FOUND")
        self.assertIn("category", payload)
        self.assertIn("hint", payload)

    def test_missing_output_argument_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            _make_dusted_tiff(src)
            proc = _run_dust("--input", str(src))

        self.assertEqual(proc.returncode, 2)
        self.assertIn("output", json.loads(proc.stdout)["error"])

    def test_undecodable_input_returns_decode_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "junk.tif"
            src.write_bytes(b"this is not an image")
            proc = _run_dust("--input", str(src),
                             "--output", str(Path(tmp) / "out.tif"))

        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["errorCode"], "IMAGE_DECODE_FAILED")


if __name__ == "__main__":
    unittest.main()
