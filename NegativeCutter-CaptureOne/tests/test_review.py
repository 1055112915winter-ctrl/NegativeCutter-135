import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from negativecutter_captureone import cli
from negativecutter_captureone.geometry import GeometryError, build_plan
from negativecutter_captureone.review import (
    EngineError,
    resolve_review_helper,
    run_drag_review,
)


def sample_detection():
    return {
        "frameCount": 2,
        "sourceWidth": 1000,
        "sourceHeight": 500,
        "cropAngle": 0.0,
        "needsReview": True,
        "frames": [
            {"index": 1, "relativeTop": 0.1, "relativeBottom": 0.9, "relativeLeft": 0.05, "relativeRight": 0.45},
            {"index": 2, "relativeTop": 0.1, "relativeBottom": 0.9, "relativeLeft": 0.55, "relativeRight": 0.95},
        ],
    }


class ReviewGeometryTests(unittest.TestCase):
    def test_allow_review_accepts_needs_review_and_confirmed_frames(self):
        confirmed = [
            {"position": 0, "relativeTop": 0.2, "relativeBottom": 0.8, "relativeLeft": 0.1, "relativeRight": 0.4},
        ]
        detection = sample_detection()
        detection["frames"] = confirmed
        plan = build_plan(detection, 1000, 500, metadata_orientation=1, allow_review=True)
        self.assertEqual(plan.crops[0].center_x, 250)
        self.assertEqual(plan.crops[0].center_y, 250)
        with self.assertRaises(GeometryError):
            build_plan(sample_detection(), 1000, 500, metadata_orientation=1)

    def test_review_frames_outside_bounds_fail_closed(self):
        bad = [{"position": 0, "relativeTop": -0.2, "relativeBottom": 0.5, "relativeLeft": 0.1, "relativeRight": 0.4}]
        detection = sample_detection()
        detection["frames"] = bad
        with self.assertRaises(GeometryError):
            build_plan(detection, 1000, 500, metadata_orientation=1, allow_review=True)


class ReviewHelperTests(unittest.TestCase):
    def test_resolve_explicit_helper_requires_executable_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "NegativeCutterReview"
            with self.assertRaises(EngineError):
                resolve_review_helper(explicit_helper=helper)
            helper.write_text("#!/bin/sh\n")
            helper.chmod(0o755)
            self.assertEqual(resolve_review_helper(explicit_helper=helper), [str(helper)])

    @mock.patch("negativecutter_captureone.review._make_review_thumbnail")
    @mock.patch("negativecutter_captureone.review.subprocess.run")
    def test_run_drag_review_parses_confirmed_and_canceled(self, run, make_thumb):
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "thumb.jpg"
            thumb.write_bytes(b"jpeg")
            make_thumb.return_value = thumb
            helper = Path(tmp) / "NegativeCutterReview"
            helper.write_text("bin")
            helper.chmod(0o755)

            def fake_run(cmd, **kwargs):
                req = json.loads(Path(cmd[2]).read_text())
                self.assertEqual(req["sourceWidth"], 1000)
                self.assertEqual(len(req["frames"]), 2)
                Path(cmd[4]).write_text(json.dumps({"status": "canceled"}))
                return subprocess.CompletedProcess(cmd, 0, "", "")

            run.side_effect = fake_run
            result = run_drag_review(Path(tmp) / "scan.tif", 1000, 500, sample_detection()["frames"], explicit_helper=helper)
            self.assertEqual(result["status"], "canceled")
            self.assertEqual(run.call_args.args[0][0], str(helper))


class ReviewCliTests(unittest.TestCase):
    def run_cli(self, review_return):
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "scan.tif"
            img.write_bytes(b"raw")
            argv = ["detect", "--image", str(img), "--c1-width", "1000", "--c1-height", "500", "--review", "--protocol", "tsv"]
            buf = io.StringIO()
            with mock.patch.object(cli, "detect", return_value=sample_detection()), \
                    mock.patch.object(cli, "run_drag_review", return_value=review_return), \
                    mock.patch("sys.stderr", new=io.StringIO()), \
                    redirect_stdout(buf):
                rc = cli.main(argv)
            return rc, buf.getvalue()

    def test_cli_review_canceled_emits_canceled_line(self):
        rc, out = self.run_cli({"status": "canceled", "frames": []})
        self.assertEqual(rc, 0)
        self.assertIn("CANCELED", out)
        self.assertNotIn("FRAME", out)

    def test_cli_review_confirmed_uses_adjusted_rectangles(self):
        frames = [
            {"position": 0, "relativeTop": 0.0, "relativeBottom": 0.5, "relativeLeft": 0.5, "relativeRight": 1.0},
            {"position": 1, "relativeTop": 0.5, "relativeBottom": 1.0, "relativeLeft": 0.0, "relativeRight": 0.5},
        ]
        rc, out = self.run_cli({"status": "confirmed", "frames": frames})
        self.assertEqual(rc, 0)
        self.assertIn("FRAME\t1\t750\t375\t500\t250", out)
        self.assertIn("FRAME\t2\t250\t125\t500\t250", out)


if __name__ == "__main__":
    unittest.main()


from negativecutter_captureone.geometry import build_inplace_plan


class InPlaceAndRedetectTests(unittest.TestCase):
    def test_build_inplace_plan_roundtrip_and_validation(self):
        frames = [
            {"position": 0, "relativeTop": 0.2, "relativeBottom": 0.6, "relativeLeft": 0.1, "relativeRight": 0.3},
            {"position": 1, "relativeTop": 0.1, "relativeBottom": 0.5, "relativeLeft": 0.4, "relativeRight": 0.8},
        ]
        plan = build_inplace_plan(frames, 1000, 500)
        self.assertEqual(plan.rotation, 0.0)
        self.assertEqual(plan.crops[0].as_dict(), {
            "index": 1, "centerX": 200, "centerY": 300, "width": 200, "height": 200,
        })
        self.assertEqual(plan.crops[1].as_dict(), {
            "index": 2, "centerX": 600, "centerY": 350, "width": 400, "height": 200,
        })
        with self.assertRaises(GeometryError):
            build_inplace_plan([{"relativeTop": 0.5, "relativeBottom": 0.5, "relativeLeft": 0, "relativeRight": 1}], 1000, 500)

    def test_cli_edit_crops_confirm_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "scan.tif"
            img.write_bytes(b"raw")
            argv = ["edit-crops", "--image", str(img), "--c1-width", "1000", "--c1-height", "500",
                    "--crop", "200,300,200,200", "--crop", "600,350,400,200"]
            for mock_ret, expect_rc, must_contain, must_not in [
                ({"status": "confirmed", "frames": [
                    {"position": 0, "relativeTop": 0.0, "relativeBottom": 0.2, "relativeLeft": 0.0, "relativeRight": 0.4},
                    {"position": 1, "relativeTop": 0.2, "relativeBottom": 0.8, "relativeLeft": 0.2, "relativeRight": 0.6},
                ]}, 0, "FRAME\t1\t200\t450\t400\t100", None),
                ({"status": "canceled", "frames": []}, 0, "CANCELED", "FRAME"),
            ]:
                buf = io.StringIO()
                with mock.patch.object(cli, "run_drag_review", return_value=mock_ret) as rd, \
                        mock.patch("sys.stderr", new=io.StringIO()), redirect_stdout(buf):
                    rc = cli.main(argv)
                out = buf.getvalue()
                self.assertEqual(rc, expect_rc)
                self.assertIn(must_contain, out)
                if must_not:
                    self.assertNotIn(must_not, out)
                # verify initial boxes passed to native review match input pixel crops (bottom-left origin)
                if mock_ret["status"] == "confirmed":
                    init_frames = rd.call_args.args[3]
                    self.assertEqual(len(init_frames), 2)
                    self.assertAlmostEqual(init_frames[0]["relativeTop"], 0.2)
                    self.assertAlmostEqual(init_frames[0]["relativeBottom"], 0.6)

    def test_cli_detect_raw_returns_relative_frames_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "scan.dng"
            img.write_bytes(b"raw")
            buf = io.StringIO()
            with mock.patch.object(cli, "detect", return_value=sample_detection()), redirect_stdout(buf):
                rc = cli.main(["detect-raw", "--image", str(img), "--c1-width", "1000", "--c1-height", "500", "--frames", "4"])
            payload = json.loads(buf.getvalue())
            self.assertEqual(rc, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["sourceWidth"], 1000)
            self.assertEqual(len(payload["frames"]), 2)
            self.assertIn("relativeLeft", payload["frames"][0])

    @mock.patch("negativecutter_captureone.review._make_review_thumbnail")
    @mock.patch("negativecutter_captureone.review.subprocess.run")
    def test_run_drag_review_passes_c1_ui_options_in_request(self, run, make_thumb):
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "thumb.jpg"
            thumb.write_bytes(b"jpeg")
            make_thumb.return_value = thumb
            helper = Path(tmp) / "NegativeCutterReview"
            helper.write_text("bin")
            helper.chmod(0o755)

            def fake_run(cmd, **kwargs):
                req = json.loads(Path(cmd[2]).read_text())
                self.assertTrue(req["allowEditFrames"])
                self.assertTrue(req["allowInvert"])
                self.assertEqual(req["redetect"]["executable"], "/usr/local/bin/bridge")
                Path(cmd[4]).write_text(json.dumps({"status": "canceled"}))
                return subprocess.CompletedProcess(cmd, 0, "", "")

            run.side_effect = fake_run
            run_drag_review(
                Path(tmp) / "scan.tif", 1000, 500, sample_detection()["frames"],
                explicit_helper=helper, allow_edit_frames=True, allow_invert=True,
                redetect={"executable": "/usr/local/bin/bridge", "args": ["detect-raw"]},
            )


class NoDuplicateEntryContractTests(unittest.TestCase):
    def test_c1_keeps_exactly_three_applescript_sources_and_worker_handles_inplace(self):
        scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
        names = sorted(p.name for p in scripts_dir.glob("*.applescript"))
        self.assertEqual(len(names), 3)
        source = (scripts_dir / "worker.applescript").read_text(encoding="utf-8")
        self.assertIn("edit-crops", source)
        self.assertIn("inPlaceMode", source)
