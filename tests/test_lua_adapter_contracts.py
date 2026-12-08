import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "NegativeCutter-135.lrplugin"


class LuaAdapterContractTests(unittest.TestCase):
    def test_shared_process_path_applies_crop_cleanup_once(self):
        source = (ROOT / "NegativeCutter-135.lrplugin" / "ProcessAgent.lua").read_text(
            encoding="utf-8"
        )
        call = "CropCleaner.cleanFrames(result.frames, previewWidth, previewHeight, filmType)"

        self.assertEqual(source.count(call), 1)
        self.assertLess(source.index(call), source.index("ProcessAgent.directionAlign(deepCopy(result), photo)"))


class DustWorkflowContractTests(unittest.TestCase):
    def test_dust_dialog_defines_lrview_bind_before_use(self):
        source = (ROOT / "NegativeCutter-Dust.lrplugin" / "DustWorkflow.lua").read_text(
            encoding="utf-8"
        )

        self.assertIn("LrView.bind", source)
        self.assertRegex(
            source,
            r"local\s+f,\s*bind\s*=\s*LrView\.osFactory\(\),\s*LrView\.bind",
        )


class ErrorCenterContractTests(unittest.TestCase):
    def test_error_center_is_wired_into_plugin_flow(self):
        for name in (
            "ProcessAgent.lua",
            "RecognitionWorkflow.lua",
            "Init.lua",
            "FeedbackPack.lua",
        ):
            source = (PLUGIN / name).read_text(encoding="utf-8")
            self.assertIn("ErrorCenter", source, f"{name} must route errors through ErrorCenter")

        for name in ("DetectFrames.lua", "BatchProcess.lua"):
            source = (PLUGIN / name).read_text(encoding="utf-8")
            self.assertIn("workflow.presentOutcome(", source, f"{name} must offer feedback on failure")

    def test_feedback_entry_is_thin_over_feedback_pack(self):
        source = (PLUGIN / "Feedback.lua").read_text(encoding="utf-8")
        self.assertIn('FeedbackPack.run({ reason = "manual" })', source)
        self.assertNotIn("LrTasks.execute(copyCmd)", source)

    def test_lua_taxonomy_matches_core_registry(self):
        lua_source = (PLUGIN / "ErrorCenter.lua").read_text(encoding="utf-8")
        lua_entries = dict(
            (code, (category, hint))
            for code, category, hint in re.findall(
                r'^\s*([A-Z_]+)\s*=\s*\{\s*category\s*=\s*"([a-z]+)",\s*hint\s*=\s*"([^"]*)"\s*\},?\s*$',
                lua_source,
                flags=re.M,
            )
        )
        self.assertTrue(lua_entries, "ErrorCenter.lua taxonomy extraction failed")

        py_source = (ROOT / "src" / "negativecutter_core" / "errors.py").read_text(
            encoding="utf-8"
        )
        py_entries = dict(
            (code, (category, hint))
            for code, category, hint in re.findall(
                r'"([A-Z_]+)":\s*\(\s*"([a-z]+)",\s*"([^"]*)",?\s*\)',
                py_source,
                flags=re.S,
            )
        )
        self.assertTrue(py_entries, "errors.py registry extraction failed")

        self.assertEqual(
            sorted(lua_entries),
            sorted(py_entries),
            "Lua TAXONOMY codes must mirror the core ERROR_REGISTRY",
        )
        for code, (category, hint) in py_entries.items():
            with self.subTest(code=code):
                self.assertEqual(
                    lua_entries[code],
                    (category, hint),
                    f"{code} category/hint drifted between Lua and core",
                )


if __name__ == "__main__":
    unittest.main()

