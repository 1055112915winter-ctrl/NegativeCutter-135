import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "NegativeCutter - 检测与批量处理.applescript"
WORKER = ROOT / "scripts" / "worker.applescript"


class AppleScriptContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.launcher = LAUNCHER.read_text(encoding="utf-8")
        cls.source = WORKER.read_text(encoding="utf-8")

    def test_menu_script_launches_worker_without_waiting(self):
        self.assertIn("/usr/bin/nohup /bin/sh -c", self.launcher)
        self.assertIn("/bin/sleep 2; exec /usr/bin/osascript", self.launcher)
        self.assertIn("worker.scpt", self.launcher)
        self.assertIn(" 2>&1 </dev/null &", self.launcher)
        self.assertNotIn("selected variants", self.launcher)

    def test_script_uses_capture_one_variant_and_crop_contract(self):
        for required in (
            "selected variants",
            "parent image of sourceVariant",
            "dimensions of sourceImage",
            "set documentLocation to path of current document",
            "clone variant sourceVariant additive select false",
            "set crop of newVariant to {centerX, centerY, cropWidth, cropHeight}",
            "set rotation of adjustments of newVariant",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.source)
        self.assertIn('set sessionCandidate to sessionRoot & "/" & imageBasename', self.source)
        self.assertIn("set imagePath to sessionCandidate", self.source)

    def test_script_invokes_only_installed_bridge_with_quoted_paths(self):
        self.assertIn("quoted form of helperPath", self.source)
        self.assertIn("quoted form of imagePath", self.source)
        self.assertIn("--protocol tsv", self.source)
        self.assertNotIn("rm -", self.source)

    def test_menu_flow_is_non_modal_and_automatic(self):
        self.assertIn('set formatCode to "auto"', self.source)
        self.assertIn("set expectedFrames to 0", self.source)
        self.assertNotIn("choose from list", self.source)
        self.assertNotIn("display dialog", self.source)
        self.assertIn("display notification summaryText", self.source)
        self.assertIn('set logPath to applicationSupportPath', self.source)
        self.assertIn('quoted form of logPath', self.source)


if __name__ == "__main__":
    unittest.main()


class DragReviewAppleScriptContractTests(unittest.TestCase):
    def test_review_launcher_passes_review_flag_async(self):
        launcher = (ROOT / "scripts" / "NegativeCutter - 框位拖拽微调.applescript").read_text(encoding="utf-8")
        self.assertIn("worker.scpt", launcher)
        self.assertIn('" --review"', launcher)
        self.assertIn("/usr/bin/nohup", launcher)

    def test_worker_supports_review_flag_and_canceled_record(self):
        source = WORKER.read_text(encoding="utf-8")
        self.assertIn("on run argv", source)
        self.assertIn('argv contains "--review"', source)
        self.assertIn('" --review"', source)
        self.assertIn('recordType is "CANCELED"', source)

    def test_install_and_preview_scripts_stage_review_assets(self):
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        preview = (ROOT / "build_developer_preview.sh").read_text(encoding="utf-8")
        for content in (install, preview):
            self.assertIn("NegativeCutterReview", content)
            self.assertIn("框位拖拽微调", content)


class WorkerLockContractTests(unittest.TestCase):
    def test_worker_uses_atomic_lock_and_releases_on_exit(self):
        source = WORKER.read_text(encoding="utf-8")
        self.assertIn("worker.lock", source)
        self.assertIn('do shell script "/bin/mkdir "', source)
        self.assertIn('do shell script "/bin/rmdir "', source)
        self.assertIn("on runWorker(reviewMode)", source)
