import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DevelopmentToolsTests(unittest.TestCase):
    def test_signature_target_is_executable_for_onedir_and_bundle_for_app(self):
        builder = load("build_developer_previews")
        for root, target in [(Path("/tmp/engine"), Path("/tmp/engine/NegativeCutter")),
                             (Path("/tmp/Product.app"), Path("/tmp/Product.app"))]:
            with mock.patch.object(builder, "run") as run:
                builder.verify_macos(root)
                self.assertEqual(run.call_args.args[-1], target)

    def test_luajit_cli_receives_path_as_one_argument_and_propagates_failure(self):
        runner = load("run_lua_test")
        with mock.patch.object(sys, "argv", ["runner", "/tmp/path with spaces/test.lua"]), \
             mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(runner.shutil, "which", return_value="/opt/bin/luajit"), \
             mock.patch.object(runner.subprocess, "run", return_value=mock.Mock(returncode=7)) as run:
            self.assertEqual(runner.main(), 7)
            run.assert_called_once_with(["/opt/bin/luajit", str(Path("/tmp/path with spaces/test.lua").resolve())], check=False)

    def test_manifest_rejects_tampering_extra_files_and_external_symlinks(self):
        builder = load("build_developer_previews")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "file").write_text("original")
            (root / builder.MANIFEST).write_text(builder.inventory(root))
            builder.verify_manifest(root)
            (root / "file").write_text("changed")
            with self.assertRaises(ValueError):
                builder.verify_manifest(root)
            (root / "outside").symlink_to("/tmp")
            with self.assertRaises(ValueError):
                builder.inventory(root)

    def test_manifest_rejects_internal_documents(self):
        builder = load("build_developer_previews")
        for name in ("AGENTS.md", "release-HANDOFF.md", "task_plan.md", "marketing/private.txt"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("internal")
                with self.assertRaises(ValueError):
                    builder.inventory(root)

    def test_engine_self_test_reports_product_version(self):
        import json
        result = subprocess.run([sys.executable, str(ROOT / "NegativeCutter-135.lrplugin/detect_thumb.py"),
                                 "--self-test"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["version"], "2.4.8")


if __name__ == "__main__":
    unittest.main()
