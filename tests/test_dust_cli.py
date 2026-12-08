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


def _make_striped_tiff(path: Path) -> None:
    y = np.linspace(90, 130, 400, dtype=np.float32)[:, None]
    x = np.linspace(0, 20, 500, dtype=np.float32)[None, :]
    img = np.dstack([y + x] * 3).astype(np.uint8)
    img[:, 250:252] = np.clip(img[:, 250:252].astype(int) + 45, 0, 255)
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

    def test_stripes_flag_repairs_vertical_stripe(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_striped_tiff(src)
            proc = _run_dust("--input", str(src), "--output", str(dst),
                             "--stripes")

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertGreaterEqual(payload["stripeBands"], 1)
            self.assertGreater(payload["stripePixels"], 0)

            repaired = cv2.imread(str(dst))
            self.assertIsNotNone(repaired)
            self.assertLess(abs(int(repaired[200, 250, 0]) - int(repaired[200, 246, 0])), 10)

    def test_release_smoke_fixture_repairs_dust_and_stripe(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.png"
            dst = Path(tmp) / "out.png"
            img = np.full((300, 400, 3), (120, 110, 130), dtype=np.uint8)
            cv2.circle(img, (200, 150), 3, (255, 255, 255), -1)
            cv2.circle(img, (300, 200), 4, (0, 0, 0), -1)
            img[:, 99:101] = (165, 155, 175)
            cv2.imwrite(str(src), img)
            proc = _run_dust("--input", str(src), "--output", str(dst), "--stripes")

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertGreaterEqual(payload["spotCount"], 2)
            self.assertGreaterEqual(payload["stripeBands"], 1)
            repaired = cv2.imread(str(dst))
            self.assertLess(int(repaired[150, 200, 0]), 200)
            self.assertGreater(int(repaired[200, 300, 0]), 40)
            self.assertLess(abs(int(repaired[120, 100, 0]) - int(repaired[120, 90, 0])), 10)

    def test_combined_dust_and_stripes_are_both_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_dusted_tiff(src)
            img = cv2.imread(str(src))
            img[:, 250:252] = np.clip(img[:, 250:252].astype(int) + 45, 0, 255)
            cv2.imwrite(str(src), img)
            proc = _run_dust("--input", str(src), "--output", str(dst), "--stripes")

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["spotCount"], 2)
            self.assertGreaterEqual(payload["stripeBands"], 1)
            repaired = cv2.imread(str(dst))
            self.assertLess(int(repaired[100, 100, 0]), 200)
            self.assertLess(int(repaired[250, 300, 0]), 200)
            self.assertLess(abs(int(repaired[200, 250, 0]) - int(repaired[200, 246, 0])), 10)

    def test_stripe_only_mode_leaves_dust_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_dusted_tiff(src)
            img = cv2.imread(str(src))
            img[:, 250:252] = np.clip(img[:, 250:252].astype(int) + 45, 0, 255)
            cv2.imwrite(str(src), img)
            proc = _run_dust("--input", str(src), "--output", str(dst),
                             "--stripes", "--no-dust")

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["spotCount"], 0)
            self.assertEqual(payload["maskedPixels"], 0)
            self.assertGreaterEqual(payload["stripeBands"], 1)
            repaired = cv2.imread(str(dst))
            self.assertGreater(int(repaired[100, 100, 0]), 200)
            self.assertLess(abs(int(repaired[200, 250, 0]) - int(repaired[200, 246, 0])), 10)

    def test_without_stripes_flag_stripe_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.tif"
            dst = Path(tmp) / "out.tif"
            _make_striped_tiff(src)
            proc = _run_dust("--input", str(src), "--output", str(dst))

            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["stripePixels"], 0)

            repaired = cv2.imread(str(dst))
            self.assertIsNotNone(repaired)
            self.assertGreater(int(repaired[200, 250, 0]) - int(repaired[200, 246, 0]), 30)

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
