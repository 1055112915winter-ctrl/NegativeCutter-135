"""P0-6 contract tests: max-channel projection candidate for the 135 pipeline.

Target behavior (not yet implemented):
  For colour input the detector builds two projection candidates — the mean
  grayscale and max(R, G, B) — scores both by gap shape / variance, switches
  to the max-channel projection only when it wins by >= 10 %, and reports the
  choice as debug["channelMode"] in {"mean", "max"}.  Grayscale input always
  reports "mean".
"""

import sys
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import _grayscale_2d, _load_image_array, analyze_image


FRAMES = 6
FRAME_W = 600
GAP_W = 60
HEIGHT = 600
FILM_TOP = 100
FILM_BOTTOM = 500


def make_color_strip(gap_rgb, content_rgb, noise=20, seed=1):
    """Horizontal 135 strip with colour-channel-controlled gaps/content."""
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    rng = np.random.default_rng(seed)
    img = np.full((HEIGHT, width, 3), 30, dtype=np.uint8)
    x = 0
    for k in range(FRAMES):
        block = np.clip(
            np.array(content_rgb)[None, None, :]
            + rng.integers(-noise, noise + 1,
                           (FILM_BOTTOM - FILM_TOP, FRAME_W, 3)),
            0, 255,
        ).astype(np.uint8)
        img[FILM_TOP:FILM_BOTTOM, x:x + FRAME_W] = block
        x += FRAME_W
        if k < FRAMES - 1:
            # Slight texture so gap plateaus carry strict local maxima.
            gap = np.clip(
                np.array(gap_rgb)[None, None, :]
                + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W, 3)),
                0, 255,
            ).astype(np.uint8)
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = gap
            x += GAP_W
    return img


def make_gray_strip(seed=1):
    rng = np.random.default_rng(seed)
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    x = 0
    for k in range(FRAMES):
        img[FILM_TOP:FILM_BOTTOM, x:x + FRAME_W] = (
            100 + rng.integers(-30, 31, (FILM_BOTTOM - FILM_TOP, FRAME_W))
        )
        x += FRAME_W
        if k < FRAMES - 1:
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = (
                230 + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W))
            )
            x += GAP_W
    return img


def analyze_135(img):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image(
            str(path),
            expected_frames=FRAMES,
            original_path=str(path),
            aspect_ratio=3 / 2,
            film_format="35mm",
        )


class MaxChannelProjectionTests(unittest.TestCase):
    def test_same_source_135_decodes_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "反差 135.tif")
            for fmt, count, mode, gap, content in (
                ("35mm", FRAMES, "max", (220, 40, 40), (30, 120, 100)),
                (None, 0, "mean", (230, 230, 230), (100, 100, 100)),
            ):
                Image.fromarray(make_color_strip(gap, content)).save(path)
                for original in (None, path):
                    with self.subTest(original=original, fmt=fmt):
                        with patch.object(Image, "open", wraps=Image.open) as opened:
                            result = analyze_image(path, count, original_path=original,
                                                   film_format=fmt)
                        self.assertEqual(result["debug"]["channelMode"], mode)
                        self.assertEqual(result["frameCount"], FRAMES)
                        opened.assert_called_once_with(path)

    def test_small_thumbnail_preserves_gaps_and_relative_crops(self):
        strip = make_color_strip((220, 40, 40), (30, 120, 100))
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "原 图.tif")
            thumb = str(Path(tmp) / "缩 图.tif")
            for vertical in (False, True):
                image = Image.fromarray(strip)
                if vertical:
                    image = image.transpose(Image.Transpose.ROTATE_90)
                image.save(path)
                full = analyze_image(path, FRAMES, original_path=path, film_format="35mm",
                                     include_review_frames=True)
                for size in (32, FRAMES):
                    with self.subTest(vertical=vertical, size=size):
                        image.resize((3, size) if vertical else (size, 3)).save(thumb)
                        small = analyze_image(thumb, FRAMES, original_path=path,
                                              film_format="35mm", include_review_frames=True)
                        gaps = small["debug"]["gapEdges"]
                        self.assertEqual(len(gaps), FRAMES - 1)
                        for left, right in gaps:
                            self.assertGreaterEqual(right - left, int(size > FRAMES))
                        axis = ("top", "bottom") if vertical else ("left", "right")
                        for i, (a, b) in enumerate(zip(full["frames"], small["frames"], strict=True)):
                            for key in ("relativeLeft", "relativeRight", "relativeTop", "relativeBottom"):
                                self.assertEqual(a[key], b[key])
                            self.assertLess(b[axis[0]], b[axis[1]])
                            self.assertGreaterEqual(b[axis[0]], gaps[i-1][1] if i else 0)
                            self.assertLessEqual(b[axis[1]], gaps[i][0] if i < len(gaps) else size)

    def test_single_pixel_cross_axis_remains_visible(self):
        image = Image.fromarray(make_color_strip((220, 40, 40), (30, 120, 100)))
        with tempfile.TemporaryDirectory() as tmp:
            full = str(Path(tmp) / "原图.tif")
            thumb = str(Path(tmp) / "极小预览.tif")
            image.save(full)
            image.resize((5, 1)).save(thumb)
            result = analyze_image(thumb, FRAMES, original_path=full, film_format="35mm",
                                   include_review_frames=True)
            self.assertEqual(len(result["frames"]), FRAMES)
            for frame in result["frames"]:
                self.assertEqual((frame["top"], frame["bottom"]), (0, 1))
                self.assertTrue(0 <= frame["left"] < frame["right"] <= 5)

    def test_debug_reports_channel_mode(self):
        img = make_color_strip(gap_rgb=(230, 230, 230), content_rgb=(100, 100, 100))
        result = analyze_135(img)
        self.assertIn("channelMode", result.get("debug", {}))

    def test_max_channel_rescues_washed_gaps(self):
        # Gap is bright only in R: RGB(220,40,40).  Content is G/B-dominant
        # (30,120,100).  Mean-grayscale (ITU-R 601) gap ~= 94 vs content ~ 91
        # (< 5 % contrast), while max(R,G,B) keeps 220 vs 120 (~83 %).
        img = make_color_strip(gap_rgb=(220, 40, 40), content_rgb=(30, 120, 100))
        result = analyze_135(img)
        debug = result.get("debug", {})
        self.assertEqual(debug.get("channelMode"), "max")
        self.assertEqual(result.get("frameCount"), FRAMES)
        self.assertFalse(result.get("needsReview", True))

    def test_channel_selection_preserves_one_sided_crop(self):
        # A strong edge beyond the midpoint cannot be mirrored safely.
        for gap, content, mode in (((220, 40, 40), (30, 120, 100), "max"),
                                   ((230, 230, 230), (100, 100, 100), "mean")):
            img = make_color_strip(gap_rgb=gap, content_rgb=content)
            for edges in ((0, FILM_TOP), (FILM_BOTTOM, HEIGHT)):
                with self.subTest(mode=mode, edges=edges), patch(
                    "negativecutter_core.detector._refine_long_edges", return_value=edges
                ):
                    debug = analyze_135(img)["debug"]
                    self.assertEqual(debug["channelMode"], mode)
                    near, far = debug["longEdges"]
                    self.assertLess(near, far)
                    self.assertGreaterEqual(near, edges[0])
                    self.assertLessEqual(far, edges[1])

    def test_grayscale_keeps_mean(self):
        # Red on legacy code too (the debug field does not exist yet).
        result = analyze_135(make_gray_strip())
        self.assertEqual(result.get("debug", {}).get("channelMode"), "mean")

    # ----- P1-5 shape matrix (30b5374 / 7a1f06f) -----
    #
    # Decoders can hand the detector (H, W), (H, W, 1), (H, W, 3) or
    # (H, W, 4) arrays in uint8 / uint16 / float32.  _grayscale_2d is the
    # normalizer every loader funnels through; end-to-end, analyze_image
    # must not crash on any shape/dtype a TIFF decodable by Pillow can
    # carry, must report a channelMode, and must keep the decoded
    # (height, width) in debug.  Shapes the normalizer rejects
    # (e.g. (H, W, 2)) are pinned as ValueError at the unit level.

    @given(
        st.sampled_from([1, 3, 4]),
        st.sampled_from(["uint8", "uint16", "float32"]),
        st.sampled_from(["mean", "max"]),
    )
    @settings(max_examples=36, deadline=None)
    def test_grayscale_2d_shape_matrix(self, channels, dtype_name, mode):
        rng = np.random.default_rng(7)
        h, w = 40, 64
        dtype = np.dtype(dtype_name)
        if dtype_name == "uint8":
            arr = rng.integers(0, 256, (h, w, channels), dtype=np.uint8)
        elif dtype_name == "uint16":
            arr = rng.integers(0, 65536, (h, w, channels), dtype=np.uint16)
        else:
            arr = rng.random((h, w, channels), dtype=np.float32)
        out = _grayscale_2d(arr, channel_mode=mode)
        self.assertEqual(out.shape, (h, w), (dtype_name, channels, mode))

    @given(st.sampled_from(["uint8", "uint16", "float32"]), st.sampled_from(["mean", "max"]))
    @settings(max_examples=6, deadline=None)
    def test_grayscale_2d_2d_passthrough(self, dtype_name, mode):
        arr = np.zeros((20, 30), dtype=np.dtype(dtype_name))
        self.assertEqual(_grayscale_2d(arr, channel_mode=mode).shape, (20, 30))

    def test_uint8_reduction_uses_one_float_plane(self):
        # Strided RGBA input must ignore alpha and leave the source intact.
        rgba = np.random.default_rng(7).integers(256, size=(512, 512, 4), dtype=np.uint8)
        original = rgba.copy()
        rgb = rgba[..., :3].astype(np.float32)
        for mode in ("mean", "max"):
            with self.subTest(mode=mode):
                expected = getattr(rgb, mode)(axis=2)
                tracing = tracemalloc.is_tracing()
                if not tracing:
                    tracemalloc.start()
                try:
                    before = tracemalloc.get_traced_memory()[0]
                    actual = _grayscale_2d(rgba, channel_mode=mode)
                    peak = tracemalloc.get_traced_memory()[1] - before
                finally:
                    if not tracing:
                        tracemalloc.stop()
                np.testing.assert_array_equal(actual, expected, strict=True)
                np.testing.assert_array_equal(rgba, original)
                if not tracing:
                    # Allow bounded NumPy iterator buffers, no extra scan plane.
                    self.assertLess(peak, expected.nbytes + 192 * 1024)

    def test_grayscale_2d_rejects_two_channel(self):
        with self.assertRaises(ValueError):
            _grayscale_2d(np.zeros((10, 10, 2), dtype=np.uint8))

    def _write_variant(self, tmp, name, gray):
        """Write one decoded variant of the same 135 strip as TIFF."""
        path = Path(tmp) / f"{name}.tif"
        if name == "u8-2d":
            Image.fromarray(gray).save(path)
        elif name == "u8-1ch-display":
            # Pillow has no (H,W,1) TIFF mode; the (H,W,1) array shape is
            # covered at the _grayscale_2d unit level above.  Display-wise
            # single-channel input reaches the detector as mode L.
            Image.fromarray(gray).save(path)
        elif name == "u8-rgb":
            Image.fromarray(np.stack([gray] * 3, axis=2)).save(path)
        elif name == "u8-rgba":
            Image.fromarray(
                np.dstack([gray, gray, gray, np.full_like(gray, 255)])
            ).save(path)
        elif name == "u16-2d":
            Image.fromarray((gray.astype(np.uint16) * 257)).save(path)
        elif name == "u16-rgb":
            # 16-bit RGB TIFF via the vendored tifffile (Pillow cannot
            # write (H,W,3) uint16).
            sys.path.insert(0, str(ROOT / "APP"))
            from filmcrop._vendor import tifffile

            tifffile.imwrite(
                path,
                np.stack([gray] * 3, axis=2).astype(np.uint16) * 257,
                photometric="rgb",
            )
        elif name == "f32-2d":
            Image.fromarray((gray.astype(np.float32) / 255.0)).save(path)
        else:  # pragma: no cover
            raise AssertionError(name)
        return path

    @given(st.sampled_from(["u8-2d", "u8-rgb", "u8-rgba", "u16-2d", "u16-rgb", "f32-2d"]))
    @settings(max_examples=6, deadline=None, derandomize=True)
    def test_analyze_shape_matrix_no_crash(self, variant):
        gray = make_gray_strip(seed=3)
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_variant(tmp, variant, gray)
            result = analyze_image(
                str(path),
                expected_frames=FRAMES,
                original_path=str(path),
                aspect_ratio=3 / 2,
                film_format="35mm",
            )
            debug = result.get("debug", {})
            self.assertIn(debug.get("channelMode"), ("mean", "max"), variant)
            self.assertEqual(debug.get("imageHeight"), HEIGHT, variant)
            self.assertEqual(debug.get("imageWidth"), gray.shape[1], variant)
            # No crash and no loader exception leaked as a Python error:
            # detection either succeeds or reports needsReview.
            self.assertTrue(
                result.get("frameCount") == FRAMES or result.get("needsReview"),
                (variant, result.get("error")),
            )


if __name__ == "__main__":
    unittest.main()
