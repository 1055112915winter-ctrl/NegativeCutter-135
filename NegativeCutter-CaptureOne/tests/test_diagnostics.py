import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from negativecutter_captureone import diagnostics


class ClassifyTests(unittest.TestCase):
    def test_known_code_maps_to_category_and_hint(self):
        category, label, hint = diagnostics.classify("UNSUPPORTED_ARCHITECTURE")
        self.assertEqual(category, "system")
        self.assertEqual(label, "系统不兼容")
        self.assertIn("CPU 架构", hint)

    def test_unknown_and_empty_codes_fall_back_to_unexpected(self):
        for code in (None, "", "NO_SUCH_CODE"):
            with self.subTest(code=code):
                category, label, hint = diagnostics.classify(code)
                self.assertEqual((category, label), ("unexpected", "未知异常"))
                self.assertEqual(hint, diagnostics.TAXONOMY["UNEXPECTED"][1])

    def test_category_label_fallback(self):
        self.assertEqual(diagnostics.category_label("file"), "文件与照片问题")
        self.assertEqual(diagnostics.category_label(None), "未知异常")
        self.assertEqual(diagnostics.category_label("bogus"), "未知异常")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = Path(self.temp_dir.name) / "errors.jsonl"
        patcher = mock.patch.object(diagnostics, "_store_path", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_record_and_recent_round_trip(self):
        diagnostics.record_error("NO_FRAMES_DETECTED", "未检测到帧", context={"image": "a.tif"})
        diagnostics.record_error("IMAGE_DECODE_FAILED", "decode boom")
        records = diagnostics.recent_errors(10)
        self.assertEqual([r["code"] for r in records], ["NO_FRAMES_DETECTED", "IMAGE_DECODE_FAILED"])
        first = records[0]
        self.assertEqual(first["source"], "captureone")
        self.assertEqual(first["categoryLabel"], "检测未匹配")
        self.assertEqual(first["context"], {"image": "a.tif"})
        self.assertIn("ts", first)

    def test_recent_skips_corrupt_lines(self):
        self.store.write_text('{"code":"OK"}\nnot-json\n\n', encoding="utf-8")
        records = diagnostics.recent_errors(5)
        self.assertEqual(len(records), 1)

    def test_store_is_truncated(self):
        with mock.patch.object(diagnostics, "_MAX_RECORDS", 5):
            for index in range(8):
                diagnostics.record_error("ENGINE_LOAD_FAILED", "fail %d" % index)
        lines = self.store.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5)
        self.assertIn("fail 7", lines[-1])

    def test_record_never_raises(self):
        with mock.patch.object(
            diagnostics, "_store_path", side_effect=RuntimeError("disk gone")
        ):
            diagnostics.record_error("UNEXPECTED", "still fine")

    def test_summarize_groups_by_label(self):
        lines = diagnostics.summarize_errors(
            [
                {"categoryLabel": "系统不兼容", "hint": "升级系统"},
                {"categoryLabel": "系统不兼容", "hint": "升级系统"},
                {"categoryLabel": "检测未匹配", "hint": "调整帧数"},
            ]
        )
        self.assertEqual(len(lines), 2)
        self.assertIn("系统不兼容 ×2", lines[0])
        self.assertIn("升级系统", lines[0])
        self.assertIn("检测未匹配 ×1", lines[1])


class FeedbackBundleTests(unittest.TestCase):
    def test_bundle_contains_diagnostics_errors_and_self_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = tmp_path / "errors.jsonl"
            with mock.patch.object(diagnostics, "_store_path", return_value=store):
                diagnostics.record_error("ENGINE_MISSING", "no engine")
                with mock.patch.object(
                    diagnostics, "_self_test_report", return_value='{"ok": true}'
                ):
                    bundle = diagnostics.build_feedback_bundle(tmp_path)
            self.assertTrue(bundle.name.startswith("NegativeCutter_C1_反馈_"))
            with zipfile.ZipFile(bundle) as zf:
                self.assertEqual(
                    sorted(zf.namelist()),
                    ["diagnostic.txt", "engine-self-test.json", "errors.jsonl"],
                )
                text = zf.read("diagnostic.txt").decode("utf-8")
                self.assertIn("【错误归类】", text)
                self.assertIn("软件或安装不兼容", text)
                self.assertIn("ENGINE_MISSING", zf.read("errors.jsonl").decode("utf-8"))
                self.assertEqual(zf.read("engine-self-test.json").decode("utf-8"), '{"ok": true}')


class TaxonomyContractTests(unittest.TestCase):
    """TAXONOMY 必须与仓库核心 src/negativecutter_core/errors.py 一致。"""

    def test_taxonomy_mirrors_core_registry(self):
        core = Path(__file__).resolve().parents[2] / "src" / "negativecutter_core" / "errors.py"
        if not core.is_file():
            self.skipTest("repository checkout not available beside the adapter")
        source = core.read_text(encoding="utf-8")
        core_entries = dict(
            (code, (category, hint))
            for code, category, hint in re.findall(
                r'"([A-Z_]+)":\s*\(\s*"([a-z]+)",\s*"([^"]*)",?\s*\)',
                source,
                flags=re.S,
            )
        )
        self.assertTrue(core_entries, "core registry extraction failed")
        self.assertEqual(
            sorted(diagnostics.TAXONOMY),
            sorted(core_entries),
            "adapter TAXONOMY codes must mirror the core ERROR_REGISTRY",
        )
        for code, expected in core_entries.items():
            with self.subTest(code=code):
                self.assertEqual(diagnostics.TAXONOMY[code], expected)


if __name__ == "__main__":
    unittest.main()
