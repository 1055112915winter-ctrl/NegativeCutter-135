import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core.errors import (
    CATEGORY_LABELS,
    ERROR_REGISTRY,
    category_label,
    classify,
    error_payload,
)


class ErrorTaxonomyTests(unittest.TestCase):
    def test_every_code_has_known_category_and_hint(self):
        self.assertTrue(ERROR_REGISTRY)
        for code, info in ERROR_REGISTRY.items():
            with self.subTest(code=code):
                self.assertEqual(info.code, code)
                self.assertIn(info.category, CATEGORY_LABELS)
                self.assertTrue(info.hint)

    def test_classify_is_case_insensitive_and_normalizes(self):
        self.assertEqual(classify(" unsupported_architecture ").category, "system")
        self.assertIs(classify("NO_SUCH_CODE"), classify(None))
        self.assertEqual(classify("NO_SUCH_CODE").code, "UNEXPECTED")

    def test_category_label_falls_back_to_unexpected(self):
        self.assertEqual(category_label("system"), "系统不兼容")
        self.assertEqual(category_label("bogus"), "未知异常")
        self.assertEqual(category_label(None), "未知异常")

    def test_error_payload_carries_classification(self):
        payload = error_payload("UNSUPPORTED_MACOS_VERSION", "macOS 12 below minimum")
        self.assertEqual(
            payload,
            {
                "errorCode": "UNSUPPORTED_MACOS_VERSION",
                "category": "system",
                "categoryLabel": "系统不兼容",
                "hint": ERROR_REGISTRY["UNSUPPORTED_MACOS_VERSION"].hint,
                "error": "macOS 12 below minimum",
            },
        )
        self.assertNotIn("error", error_payload("ENGINE_MISSING"))

    def test_system_codes_cover_the_self_test_failures(self):
        # detect_thumb.py --self-test emits these codes; they must stay
        # classifiable so adapters can point at system incompatibility.
        for code in (
            "UNSUPPORTED_PLATFORM",
            "UNSUPPORTED_ARCHITECTURE",
            "UNSUPPORTED_MACOS_VERSION",
        ):
            with self.subTest(code=code):
                self.assertEqual(classify(code).category, "system")


if __name__ == "__main__":
    unittest.main()
