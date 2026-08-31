import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from negativecutter_captureone.engine import EngineError, detect, resolve_engine_command


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.image = self.root / "scan.tif"
        self.image.write_bytes(b"fixture")
        self.engine = self.root / "NegativeCutter"
        self.engine.write_bytes(b"engine")
        # 错误记录持久化隔离到临时目录，不污染真实日志目录
        from negativecutter_captureone import diagnostics

        store = self.root / "errors.jsonl"
        patcher = mock.patch.object(diagnostics, "_store_path", return_value=store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def payload(self):
        return {
            "frameCount": 1,
            "sourceWidth": 100,
            "sourceHeight": 50,
            "cropAngle": 0,
            "needsReview": False,
            "frames": [{"index": 1, "relativeTop": 0, "relativeBottom": 1}],
        }

    @mock.patch("negativecutter_captureone.engine.subprocess.run")
    def test_detect_invokes_existing_json_contract(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 0, stdout="diagnostic\n" + json.dumps(self.payload()), stderr=""
        )
        result = detect(
            self.image,
            100,
            50,
            expected_frames=4,
            film_format="645",
            explicit_engine=self.engine,
        )
        self.assertEqual(result["frameCount"], 1)
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(self.engine))
        self.assertIn("--lr-width", command)
        self.assertIn("--format", command)
        self.assertIn("645", command)

    @mock.patch("negativecutter_captureone.engine.subprocess.run")
    def test_detector_error_is_fail_closed(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 1, stdout=json.dumps({"errorCode": "TEST", "error": "bad"}), stderr=""
        )
        with self.assertRaisesRegex(EngineError, "TEST: bad"):
            detect(self.image, 100, 50, explicit_engine=self.engine)

    @mock.patch("negativecutter_captureone.engine.subprocess.run")
    def test_detector_error_carries_structured_classification(self, run):
        run.return_value = subprocess.CompletedProcess(
            [],
            1,
            stdout=json.dumps(
                {
                    "errorCode": "IMAGE_DECODE_FAILED",
                    "error": "bad",
                    "category": "file",
                    "hint": "换文件",
                }
            ),
            stderr="",
        )
        with self.assertRaises(EngineError) as raised:
            detect(self.image, 100, 50, explicit_engine=self.engine)
        err = raised.exception
        self.assertEqual(str(err), "IMAGE_DECODE_FAILED: bad")
        self.assertEqual(err.code, "IMAGE_DECODE_FAILED")
        self.assertEqual(err.category, "file")
        self.assertEqual(err.hint, "换文件")

    @mock.patch("negativecutter_captureone.engine.subprocess.run")
    def test_unknown_engine_code_falls_back_to_unexpected(self, run):
        from negativecutter_captureone import diagnostics

        run.return_value = subprocess.CompletedProcess(
            [], 1, stdout=json.dumps({"errorCode": "TEST", "error": "bad"}), stderr=""
        )
        with self.assertRaises(EngineError) as raised:
            detect(self.image, 100, 50, explicit_engine=self.engine)
        err = raised.exception
        self.assertEqual(str(err), "TEST: bad")
        self.assertEqual(err.code, "TEST")
        self.assertEqual(err.category, "unexpected")
        self.assertEqual(err.hint, diagnostics.TAXONOMY["UNEXPECTED"][1])

    @mock.patch("negativecutter_captureone.engine.subprocess.run")
    def test_non_json_output_is_classified_as_no_output(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr="boom")
        with self.assertRaises(EngineError) as raised:
            detect(self.image, 100, 50, explicit_engine=self.engine)
        self.assertEqual(str(raised.exception), "detector failed: boom")
        self.assertEqual(raised.exception.code, "ENGINE_NO_OUTPUT")

    def test_explicit_python_entry_uses_current_interpreter(self):
        script = self.root / "detect.py"
        script.write_text("pass\n", encoding="utf-8")
        command = resolve_engine_command(explicit_engine=script)
        self.assertEqual(command[-1], str(script))
        self.assertTrue(command[0])

    def test_missing_explicit_engine_is_rejected(self):
        with self.assertRaisesRegex(EngineError, "does not exist"):
            resolve_engine_command(explicit_engine=self.root / "missing")


if __name__ == "__main__":
    unittest.main()
