import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "NegativeCutter - 检测与批量处理.applescript"


class AppleScriptContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SCRIPT.read_text(encoding="utf-8")

    def test_script_uses_capture_one_variant_and_crop_contract(self):
        for required in (
            "selected variants",
            "parent image of sourceVariant",
            "dimensions of sourceImage",
            "clone variant sourceVariant additive select false",
            "set crop of newVariant to {centerX, centerY, cropWidth, cropHeight}",
            "set rotation of adjustments of newVariant",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.source)

    def test_script_invokes_only_installed_bridge_with_quoted_paths(self):
        self.assertIn("quoted form of helperPath", self.source)
        self.assertIn("quoted form of imagePath", self.source)
        self.assertIn("--protocol tsv", self.source)
        self.assertNotIn("rm -", self.source)


if __name__ == "__main__":
    unittest.main()
