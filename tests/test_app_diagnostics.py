import importlib.util
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

_DIAGNOSTICS_PATH = ROOT / "APP" / "filmcrop" / "diagnostics.py"


def _load_diagnostics():
    """Load APP/filmcrop/diagnostics.py under a unique module name.

    The APP package ``filmcrop`` collides with the Lightroom plugin package of
    the same name, so this module is loaded by file path instead of
    ``import filmcrop.diagnostics`` to stay isolated across the test process.
    """
    spec = importlib.util.spec_from_file_location(
        "negativecutter_app_diagnostics", _DIAGNOSTICS_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diagnostics = _load_diagnostics()


class ClassifyExceptionTests(unittest.TestCase):
    def test_import_errors_map_to_dependency_load_failed(self):
        self.assertEqual(
            diagnostics.classify_exception(ImportError("No module named 'cv2'")),
            "DEPENDENCY_LOAD_FAILED",
        )
        self.assertEqual(
            diagnostics.classify_exception(ModuleNotFoundError("numpy")),
            "DEPENDENCY_LOAD_FAILED",
        )

    def test_permission_error_maps_to_execution_permission_denied(self):
        self.assertEqual(
            diagnostics.classify_exception(PermissionError("denied")),
            "EXECUTION_PERMISSION_DENIED",
        )

    def test_file_not_found_maps_to_file_not_found(self):
        self.assertEqual(
            diagnostics.classify_exception(FileNotFoundError("scan.tif")),
            "FILE_NOT_FOUND",
        )

    def test_decode_markers_map_to_image_decode_failed(self):
        for message in (
            "cannot identify image file '/tmp/a.tif'",
            "Truncated File Read",
            "image file is DAMAGED",
            "DECODE error at offset 12",
        ):
            with self.subTest(message=message):
                self.assertEqual(
                    diagnostics.classify_exception(ValueError(message)),
                    "IMAGE_DECODE_FAILED",
                )

    def test_memory_error_and_unknown_exceptions_map_to_unexpected(self):
        self.assertEqual(diagnostics.classify_exception(MemoryError()), "UNEXPECTED")
        self.assertEqual(diagnostics.classify_exception(RuntimeError("boom")), "UNEXPECTED")
        self.assertEqual(diagnostics.classify_exception(ValueError("some other failure")), "UNEXPECTED")


class _StoreTestCase(unittest.TestCase):
    """Redirect the JSONL store into a temp directory for each test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Path(self._tmp.name) / "nested" / "errors.jsonl"
        patcher = patch.object(diagnostics, "_store_path", lambda: self.store)
        self.addCleanup(patcher.stop)
        patcher.start()

    def _read_lines(self):
        return [
            json.loads(line)
            for line in self.store.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class RecordErrorTests(_StoreTestCase):
    def test_record_appends_classified_json_line(self):
        diagnostics.record_error("no_frames_detected", "未检测到帧", context="detect")

        records = self._read_lines()
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["source"], "app")
        self.assertEqual(rec["code"], "NO_FRAMES_DETECTED")
        self.assertEqual(rec["category"], "detection")
        self.assertEqual(rec["categoryLabel"], "检测未匹配")
        self.assertIn("胶片条带", rec["hint"])
        self.assertEqual(rec["message"], "未检测到帧")
        self.assertEqual(rec["context"], "detect")
        self.assertTrue(rec["ts"])

    def test_unknown_code_normalizes_to_unexpected(self):
        diagnostics.record_error("NOPE", "x")

        rec = self._read_lines()[0]
        self.assertEqual(rec["code"], "UNEXPECTED")
        self.assertEqual(rec["categoryLabel"], "未知异常")

    def test_store_is_truncated_to_last_200_records(self):
        for i in range(205):
            diagnostics.record_error("UNEXPECTED", f"m{i}")

        records = self._read_lines()
        self.assertEqual(len(records), 200)
        self.assertEqual(records[0]["message"], "m5")
        self.assertEqual(records[-1]["message"], "m204")

    def test_record_error_never_raises_on_io_failure(self):
        blocker = Path(self._tmp.name) / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        with patch.object(diagnostics, "_store_path", lambda: blocker / "errors.jsonl"):
            diagnostics.record_error("UNEXPECTED", "should be swallowed")


class RecentErrorsTests(_StoreTestCase):
    def test_missing_store_returns_empty_list(self):
        self.assertEqual(diagnostics.recent_errors(), [])

    def test_recent_errors_returns_newest_first_and_respects_n(self):
        for i in range(3):
            diagnostics.record_error("UNEXPECTED", f"m{i}")

        records = diagnostics.recent_errors(2)
        self.assertEqual([r["message"] for r in records], ["m2", "m1"])

    def test_recent_errors_skips_corrupt_lines(self):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text(
            '{"message": "ok", "categoryLabel": "未知异常"}\nnot-json\n',
            encoding="utf-8",
        )
        records = diagnostics.recent_errors()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["message"], "ok")


class SummarizeErrorsTests(unittest.TestCase):
    def test_aggregates_by_label_with_first_hint(self):
        records = [
            {"categoryLabel": "检测未匹配", "hint": "hint-detect"},
            {"categoryLabel": "未知异常", "hint": "hint-unexpected"},
            {"categoryLabel": "检测未匹配", "hint": "hint-detect-2"},
        ]
        self.assertEqual(
            diagnostics.summarize_errors(records),
            ["检测未匹配 ×2 — 建议：hint-detect", "未知异常 ×1 — 建议：hint-unexpected"],
        )

    def test_empty_records(self):
        self.assertEqual(diagnostics.summarize_errors([]), [])


class CollectEnvironmentTests(unittest.TestCase):
    def test_environment_has_expected_keys(self):
        env = diagnostics.collect_environment()
        for key in ("appVersion", "python", "platform", "machine", "numpy", "Pillow"):
            self.assertIn(key, env)
        self.assertTrue(env["python"])
        self.assertTrue(env["platform"])
        self.assertTrue(env["machine"])


class ExportFeedbackZipTests(_StoreTestCase):
    def test_zip_contains_diagnostic_text_records_and_environment(self):
        diagnostics.record_error("NO_FRAMES_DETECTED", "未检测到帧", context="detect")
        diagnostics.record_error("UNEXPECTED", "boom", context="export")

        dest = Path(self._tmp.name) / "out"
        zip_path = diagnostics.export_feedback_zip(dest)

        self.assertTrue(zip_path.is_file())
        self.assertTrue(zip_path.name.startswith("NegativeCutter_APP_反馈_"))
        self.assertEqual(zip_path.parent, dest)

        with zipfile.ZipFile(zip_path) as zf:
            self.assertEqual(
                sorted(zf.namelist()),
                ["diagnostic.txt", "environment.json", "errors.jsonl"],
            )
            text = zf.read("diagnostic.txt").decode("utf-8")
            env = json.loads(zf.read("environment.json").decode("utf-8"))
            lines = zf.read("errors.jsonl").decode("utf-8").splitlines()

        self.assertIn("【问题描述】", text)
        self.assertIn("【错误归类】", text)
        self.assertIn("NO_FRAMES_DETECTED", text)
        self.assertIn("检测未匹配 ×1", text)
        self.assertIn("小红书：李冬天 SimplyWinter", text)
        self.assertEqual(env, diagnostics.collect_environment())
        self.assertEqual(len(lines), 2)

    def test_zip_without_records_omits_jsonl(self):
        dest = Path(self._tmp.name) / "out"
        zip_path = diagnostics.export_feedback_zip(dest)

        with zipfile.ZipFile(zip_path) as zf:
            self.assertEqual(sorted(zf.namelist()), ["diagnostic.txt", "environment.json"])
            text = zf.read("diagnostic.txt").decode("utf-8")
        self.assertIn("（暂无错误记录）", text)


if __name__ == "__main__":
    unittest.main()
