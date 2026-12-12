import os
import hashlib
import shlex
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st


PLUGIN = Path(__file__).resolve().parents[1]


def _lua_shell_escape(value):
    """Python mirror of shellEscape in ProcessAgent.lua (line ~108).

    Lua source:
        local function shellEscape(value)
          if type(value) ~= "string" then return '""' end
          return '"' .. value:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('%$', '\\$')
            :gsub('`', '\\`'):gsub('\\n', '\\n') .. '"'
        end
    gsub order matters: backslash first so later escapes are not doubled.
    The newline replacement escapes LF to the two characters backslash+n
    inside the double quotes (a lossy transform; see the failing-input
    property below).
    """
    if not isinstance(value, str):
        return '""'
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("\n", "\\n")
    )
    return '"' + escaped + '"'



class PluginHardeningTests(unittest.TestCase):
    def test_shutdown_closes_previews(self):
        source = (PLUGIN / "Shutdown.lua").read_text(encoding="utf-8")
        self.assertIn("PreviewAgent.closeAll()", source)

    def _write_manifest(self, plugin: Path):
        entries = []
        for path in sorted(plugin.rglob("*")):
            if path.is_symlink():
                entries.append(f"link  {path.relative_to(plugin).as_posix()} -> {path.readlink()}\n")
            elif path.is_file() and path.name != "RELEASE-MANIFEST.sha256":
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                entries.append(f"{digest}  {path.relative_to(plugin).as_posix()}\n")
        (plugin / "RELEASE-MANIFEST.sha256").write_text("".join(entries), encoding="utf-8")

    def _fixture_plugin(self, root: Path, name="NegativeCutter-135.lrplugin"):
        plugin = root / name
        (plugin / "NegativeCutter").mkdir(parents=True)
        (plugin / "NegativeCutter" / "NegativeCutter").write_text(
            "#!/usr/bin/env sh\nif [ \"$1\" = \"--self-test\" ]; then\n"
            "  printf '{\"ok\":true,\"errorCode\":\"OK\",\"architecture\":\"%s\"}\\n' \"$(uname -m)\"\n"
            "  exit 0\nfi\nexit 0\n", encoding="utf-8"
        )
        (plugin / "NegativeCutter" / "NegativeCutter").chmod(0o755)
        (plugin / "Info.lua").write_text("return {}\n", encoding="utf-8")
        self._write_manifest(plugin)
        return plugin

    def _codesign_env(self, root: Path, exit_code=0):
        bin_dir = root / "bin"
        bin_dir.mkdir(exist_ok=True)
        codesign = bin_dir / "codesign"
        codesign.write_text(f"#!/usr/bin/env sh\nexit {exit_code}\n", encoding="utf-8")
        codesign.chmod(0o755)
        return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def test_release_contracts_require_allowlist_manifest_and_fixture_smoke_gates(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        for required in (
            "RELEASE-MANIFEST.sha256",
            "NEGATIVECUTTER_RELEASE_135_FIXTURE",
            "NEGATIVECUTTER_RELEASE_120_FIXTURE",
            "codesign --verify --deep --strict",
            "zipfile.ZipFile",
            "install.sh",
        ):
            self.assertIn(required, source)
        self.assertIn("exact release file set", source.lower())

    def test_installation_docs_describe_release_zip_installer_contract(self):
        required = (
            "release ZIP",
            "top-level `install.sh`",
            "validates the release and stages it before replacing the installed plugin",
            "rolls back if installation fails",
            "`NEGATIVECUTTER_MODULES_DIR`",
            "advanced/test override",
            "Restart Lightroom",
            "Plugin Manager",
        )
        for document in (PLUGIN / "INSTALL.md", PLUGIN / "README.md"):
            source = document.read_text(encoding="utf-8")
            for text in required:
                with self.subTest(document=document.name, text=text):
                    self.assertIn(text, source)

    def test_installation_docs_describe_verified_live_preview_and_progress(self):
        required = ("逐张预览", "整批统一", "不预览", "120 毫秒", "重置", "确认", "进度", "取消")
        for document in (PLUGIN / "INSTALL.md", PLUGIN / "README.md"):
            source = document.read_text(encoding="utf-8")
            for text in required:
                with self.subTest(document=document.name, text=text):
                    self.assertIn(text, source)

    def test_install_rejects_malformed_or_tampered_manifest_before_target_change(self):
        installer = PLUGIN / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._fixture_plugin(root / "release")
            modules = root / "modules"
            modules.mkdir()
            target = modules / source.name
            target.mkdir()
            (target / "old.txt").write_text("old bytes", encoding="utf-8")
            before = (target / "old.txt").read_bytes()
            (source / "RELEASE-MANIFEST.sha256").write_text(
                "not-a-checksum  ../../escape\n", encoding="utf-8"
            )
            proc = subprocess.run(
                [str(installer), str(source)], env={**self._codesign_env(root), "NEGATIVECUTTER_MODULES_DIR": str(modules), "NEGATIVECUTTER_TEST_SKIP_CODESIGN": "1"},
                check=False, capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((target / "old.txt").read_bytes(), before)

    def test_install_rejects_duplicate_extra_and_root_escaping_manifest_paths(self):
        installer = PLUGIN / "install.sh"
        cases = (
            "0" * 64 + "  Info.lua\n" + "0" * 64 + "  Info.lua\n",
            "0" * 64 + "  extra.txt\n",
            "0" * 64 + "  /absolute.txt\n",
            "0" * 64 + "  nested/../../escape.txt\n",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, manifest in enumerate(cases):
                with self.subTest(index=index):
                    source = self._fixture_plugin(root / str(index))
                    (source / "RELEASE-MANIFEST.sha256").write_text(manifest, encoding="utf-8")
                    modules = root / f"modules-{index}"; modules.mkdir()
                    target = modules / source.name; target.mkdir()
                    (target / "keep").write_bytes(b"unchanged")
                    proc = subprocess.run([str(installer), str(source)], env={**self._codesign_env(root), "NEGATIVECUTTER_MODULES_DIR": str(modules), "NEGATIVECUTTER_TEST_SKIP_CODESIGN": "1"}, check=False, capture_output=True, text=True)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertEqual((target / "keep").read_bytes(), b"unchanged")

    def test_install_accepts_safe_internal_symlink_and_rejects_unsafe_targets(self):
        installer = PLUGIN / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); modules = root / "modules"; modules.mkdir()
            for name, target, expected in (("safe", "Info.lua", 0), ("absolute", "/etc/passwd", 1), ("escape", "../escape", 1)):
                with self.subTest(name=name):
                    source = self._fixture_plugin(root / name)
                    (source / "link").symlink_to(target)
                    self._write_manifest(source)
                    env = {**self._codesign_env(root), "NEGATIVECUTTER_MODULES_DIR": str(modules), "NEGATIVECUTTER_TEST_SKIP_CODESIGN": "1"}
                    proc = subprocess.run([str(installer), str(source)], env=env, check=False, capture_output=True, text=True)
                    self.assertEqual(proc.returncode, expected, proc.stderr)

    def test_install_rejects_bad_signature_and_preserves_target(self):
        installer = PLUGIN / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._fixture_plugin(root / "release")
            modules = root / "modules"
            modules.mkdir()
            target = modules / source.name
            target.mkdir()
            (target / "old.txt").write_text("old bytes", encoding="utf-8")
            proc = subprocess.run(
                [str(installer), str(source)], env={**self._codesign_env(root, exit_code=1), "NEGATIVECUTTER_MODULES_DIR": str(modules)},
                check=False, capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((target / "old.txt").read_text(encoding="utf-8"), "old bytes")

    def test_install_copies_verified_plugin_and_rolls_back_on_second_rename_failure(self):
        installer = PLUGIN / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._fixture_plugin(root / "release")
            modules = root / "modules"
            modules.mkdir()
            target = modules / source.name
            target.mkdir()
            (target / "old.txt").write_text("old bytes", encoding="utf-8")
            env = {**self._codesign_env(root), "NEGATIVECUTTER_MODULES_DIR": str(modules), "NEGATIVECUTTER_TEST_SKIP_CODESIGN": "1"}
            success = subprocess.run([str(installer), str(source)], env=env, check=False, capture_output=True, text=True)
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertFalse((target / "old.txt").exists())
            self.assertTrue((target / "NegativeCutter" / "NegativeCutter").is_file())

            (target / "old.txt").write_text("preserve me", encoding="utf-8")
            failed = subprocess.run(
                [str(installer), str(source)],
                env={**env, "NEGATIVECUTTER_TEST_FAIL_SECOND_RENAME": "1"},
                check=False, capture_output=True, text=True,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((target / "old.txt").read_bytes(), b"preserve me")

    def test_install_restores_backup_after_post_swap_failure(self):
        installer = PLUGIN / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = self._fixture_plugin(root / "release")
            modules = root / "modules"; modules.mkdir(); target = modules / source.name; target.mkdir()
            (target / "old.bin").write_bytes(b"old target bytes\x00")
            env = {**self._codesign_env(root), "NEGATIVECUTTER_MODULES_DIR": str(modules), "NEGATIVECUTTER_TEST_SKIP_CODESIGN": "1", "NEGATIVECUTTER_TEST_FAIL_AFTER_SWAP": "1"}
            proc = subprocess.run([str(installer), str(source)], env=env, check=False, capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((target / "old.bin").read_bytes(), b"old target bytes\x00")

    def test_release_fixture_override_is_a_regular_file(self):
        fixture = os.environ.get("NEGATIVECUTTER_RELEASE_135_FIXTURE")
        if fixture:
            self.assertTrue(Path(fixture).is_file())

    def test_build_defaults_required_release_fixtures_and_json_smoke_contract(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        for required in ("52191.tif", "Untitled (3).tif", "--frames 6 --format 35mm --original", "--frames 4 --format 645 --original", "needsReview", "frameCount"):
            self.assertIn(required, source)

    def test_release_gates_both_fixture_smokes_before_archive_and_after_extract(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        staged_120 = 'smoke "$STAGE/$PLUGIN_DIR" "$FIXTURE_120" 4 645'
        archive = 'ditto -c -k --sequesterRsrc . "$OUTPUT_ZIP"'
        extracted_135 = 'smoke "$EXTRACTED/$PLUGIN_DIR" "$FIXTURE_135" 6 35mm'
        self.assertLess(source.index(staged_120), source.index(archive))
        self.assertLess(source.index(archive), source.index(extracted_135))
        self.assertGreaterEqual(source.count("codesign --verify --deep --strict"), 2)
        self.assertIn("SOURCE_ALLOWLIST", source)
        source_allowlist = source.split("SOURCE_ALLOWLIST=(", 1)[1].split(")", 1)[0]
        release_allowlist = source.split("\nALLOWLIST=(", 1)[1].split(")", 1)[0]
        for development_only in ("CLAUDE.md", "debug_visualize.py", "sponsor.jpg"):
            self.assertIn(development_only, source_allowlist)
            self.assertNotIn(development_only, release_allowlist)

    def test_release_includes_preview_runtime_and_gates_render_artifacts(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        for runtime_file in ("PreviewAgent.lua", "PreviewRuntime.lua", "RecognitionWorkflow.lua"):
            self.assertGreaterEqual(source.count(runtime_file), 2)
        for required in (
            "render_smoke",
            "Image.new",
            "--render-preview",
            '"frames"',
            "*.frames.json",
            "active.json",
            "preview-*.jpg",
            "*.partial",
            ".negativecutter-preview-owner",
            "NegativeCutterPreview",
        ):
            self.assertIn(required, source)
        archive = 'ditto -c -k --sequesterRsrc . "$OUTPUT_ZIP"'
        self.assertLess(source.index('render_smoke "$STAGE/$PLUGIN_DIR"'), source.index(archive))
        self.assertGreater(source.index('render_smoke "$EXTRACTED/$PLUGIN_DIR"'), source.index(archive))

    def test_installer_exit_trap_rolls_back_until_commit(self):
        source = (PLUGIN / "install.sh").read_text(encoding="utf-8")
        self.assertIn("trap finish EXIT", source)
        self.assertIn("trap 'exit 1' INT TERM", source)
        self.assertLess(source.index("committed=1"), source.index("trap - EXIT INT TERM"))

    def test_pkg_never_signs_pyinstaller_onedir_as_an_app_bundle(self):
        source = (PLUGIN.parent / "packaging" / "build_macos_pkg.sh").read_text(
            encoding="utf-8"
        )
        sign_tree = '"$ROOT/scripts/sign_macos_tree.sh" --root "$ENGINE_ROOT"'
        verify = '"$ROOT/scripts/verify_macos_artifact.sh" --root "$ENGINE_ROOT"'
        self.assertIn(sign_tree, source)
        self.assertIn(verify, source)
        self.assertLess(source.index(sign_tree), source.index(verify))
        directory_signatures = [
            line for line in source.splitlines()
            if "codesign" in line and "--sign" in line and '"$ENGINE_ROOT"' in line
        ]
        self.assertEqual(directory_signatures, [])

    def test_pkg_postinstall_rejects_invalid_payload_and_staged_signatures(self):
        source = (PLUGIN.parent / "packaging" / "pkg-scripts" / "postinstall").read_text(
            encoding="utf-8"
        )
        payload_verify = 'codesign --verify --deep --strict "$ENGINE"'
        staged_verify = (
            'codesign --verify --deep --strict '
            '"$STAGED/NegativeCutter/NegativeCutter"'
        )
        self.assertIn(payload_verify, source)
        self.assertIn(staged_verify, source)
        self.assertLess(source.index(payload_verify), source.index("--self-test"))
        self.assertLess(source.index('ditto "$PAYLOAD" "$STAGED"'), source.index(staged_verify))
        self.assertLess(source.index(staged_verify), source.index('mv "$STAGED" "$TARGET"'))
        self.assertIn("package engine signature is invalid", source)
        self.assertIn("staged engine signature is invalid", source)

    def test_build_signal_trap_cleans_up_and_fails(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn("trap 'cleanup_failure; exit 1' INT TERM", source)

    def test_build_requires_distribution_signing_before_staging(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        build = "python3 -m PyInstaller NegativeCutter.spec"
        sign = "sign_macos_tree.sh"
        stage = 'mkdir -p "$STAGE/$PLUGIN_DIR"'
        self.assertIn(sign, source)
        self.assertIn("Developer ID Application identity is required", source)
        self.assertNotIn("--sign - dist/NegativeCutter", source)
        self.assertLess(source.index(build), source.index(sign))
        self.assertLess(source.index(sign), source.index(stage))

    def test_build_cleans_stale_outputs_before_rejecting_unknown_source_entries(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        cleanup = "rm -rf build dist NegativeCutter"
        inventory = "SOURCE_ALLOWLIST="
        self.assertLess(source.index(cleanup), source.index(inventory))
        self.assertIn("ERROR: unclassified source entry", source)
        self.assertIn("rm -rf __pycache__", source)

    def test_build_uses_ditto_to_preserve_runtime_signature_when_staging(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn('ditto "$item" "$STAGE/$PLUGIN_DIR/$item"', source)
        self.assertNotIn("codesign --force --deep --sign - \"$STAGE", source)

    def test_build_uses_ditto_zip_roundtrip_for_signature_preservation(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn("ditto -c -k --sequesterRsrc", source)
        self.assertIn("ditto -x -k", source)

    def test_zip_inventory_allows_only_macos_metadata_outside_payload(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn("__MACOSX/", source)
        self.assertIn("AppleDouble", source)
        self.assertIn("unexpected ZIP top-level entry", source)

    def test_ditto_archive_explicitly_packages_only_two_release_roots(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn('( cd "$ARCHIVE_ROOT" && ditto -c -k --sequesterRsrc . "$OUTPUT_ZIP" )', source)
        self.assertIn("payload count", source)

    def test_build_prunes_bytecode_before_manifest_and_uses_extracted_manifest_as_authority(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn("-name '__pycache__'", source)
        self.assertIn("-name '*.pyc'", source)
        self.assertLess(source.index("-name '__pycache__'"), source.index("RELEASE-MANIFEST.sha256").__int__())

    def test_api_module_imports_without_fastapi(self):
        # The HTTP API server ships only with the standalone APP; the plugin
        # no longer bundles filmcrop/api.py. The graceful-degradation contract
        # (import succeeds and has_api() is False without fastapi) now guards
        # the APP copy.
        code = f"""
import importlib.abc
import importlib.util
import sys

class BlockOptionalApi(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'fastapi' or fullname.startswith('fastapi.') or fullname == 'pydantic':
            raise ModuleNotFoundError(fullname)
        return None

sys.meta_path.insert(0, BlockOptionalApi())
spec = importlib.util.spec_from_file_location('filmcrop_api_without_fastapi', {str(PLUGIN.parent / 'APP' / 'filmcrop' / 'api.py')!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module.has_api())
"""
        proc = subprocess.run(
            [sys.executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "False")

    def test_cli_does_not_write_log_without_opt_in(self):
        legacy_log = PLUGIN / "detect_debug.log"
        legacy_log.unlink(missing_ok=True)
        env = os.environ.copy()
        env.pop("NEGATIVECUTTER_DEBUG_LOG", None)

        subprocess.run(
            [sys.executable, str(PLUGIN / "detect_thumb.py"), "/missing/input.dng"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertFalse(legacy_log.exists())

    # ----- P1-4 path / escape / truthiness (0e49edb, 65987ec, 99317fe) -----

    _path_alphabet = st.sampled_from(
        list(string.ascii_letters + string.digits + " _-./$\"'`\\()[]{}!#%&,;:+=~")
        + list("临时拷贝中文路径空格")
    )

    @given(st.lists(_path_alphabet, max_size=40))
    @settings(max_examples=200, deadline=None)
    def test_shell_escape_mirror_round_trips_through_posix_sh(self, chars):
        # Single-token property, verified through a real /bin/sh (not
        # shlex, whose POSIX rules keep \$ literal inside double quotes
        # while a real shell expands it to $): a generated path (Chinese,
        # spaces, quotes, $, backticks, backslashes) must survive as
        # exactly one argv token equal to the original.  Newlines are
        # excluded here -- the Lua gsub('\n', '\\n') transform is lossy
        # and pinned separately below.
        value = "".join(chars)
        script = f'for arg in {_lua_shell_escape(value)}; do printf "%s" "$arg"; done'
        proc = subprocess.run(
            ["/bin/sh", "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, value)

    @given(
        st.text(
            alphabet=st.sampled_from(list("ab $\"'`\\\n\t") + ["\n"]),
            min_size=2,
            max_size=24,
        ).filter(lambda v: "\n" in v)
    )
    @settings(
        max_examples=100,
        deadline=None,
        suppress_health_check=[HealthCheck.filter_too_much],
    )
    def test_shell_escape_mirror_rejects_newline_round_trip(self, value):
        # Failing-input pin: the current Lua transform maps LF to the two
        # characters \ + n, so a value containing a newline cannot
        # round-trip through a real shell either.  (No path in the plugin
        # legitimately contains a newline; this documents the lossy edge
        # instead of hiding it.)
        script = f'for arg in {_lua_shell_escape(value)}; do printf "%s" "$arg"; done'
        proc = subprocess.run(
            ["/bin/sh", "-c", script], capture_output=True, text=True, check=False
        )
        self.assertNotEqual(proc.stdout, value)

    def test_shell_escape_mirror_non_string_inputs(self):
        self.assertEqual(_lua_shell_escape(None), '""')
        self.assertEqual(_lua_shell_escape(42), '""')
        self.assertEqual(_lua_shell_escape(""), '""')

    def test_work_dir_and_runtime_root_are_ascii_only(self):
        # 65987ec/0e49edb: the engine copy destination and the shell
        # commands built from it must never carry the plugin's Chinese
        # path.  WORK_DIR and the ASCII runtime root are built under
        # LrPathUtils.getStandardFilePath("temp") -- pin the composed
        # suffixes and the command templates as pure ASCII.
        source = (PLUGIN / "ProcessAgent.lua").read_text(encoding="utf-8")
        self.assertIn('LrPathUtils.getStandardFilePath("temp"), "negativecutter"', source)
        self.assertIn(
            'LrPathUtils.getStandardFilePath("temp"), "NegativeCutter_Runtime"', source
        )
        for fragment in (
            '"negativecutter"',
            '"NegativeCutter_Runtime"',
            '"NegativeCutter"',
            "'cp -RL %s %s'",
            "'rm -rf %s'",
            "'chmod +x %s'",
        ):
            self.assertTrue(all(ord(c) < 128 for c in fragment), fragment)

    def test_exists_truthiness_is_strict(self):
        # 99317fe truthiness contract: LrFileUtils.exists may return
        # nil/false/true; fileExists must treat only true (or a successful
        # io.open fallback) as present, never nil/false as truthy.
        # Lua: `if LrFileUtils.exists(path) then ...end` is already strict
        # (only nil/false are falsy), so the pinned property is that no
        # call site coerces the result through `~= false`, `== nil` checks
        # inverted, or string formatting that would resurrect nil.
        for name in ("ProcessAgent.lua", "PluginInfoProvider.lua"):
            source = (PLUGIN / name).read_text(encoding="utf-8")
            self.assertIn("pcall(io.open, path, \"rb\")", source, name)
            self.assertNotIn("~= false", source, name)
            self.assertIn("LrFileUtils.exists(path) then return true end", source, name)
        # The sponsor gate uses the strict `~= true` form by design.
        process = (PLUGIN / "ProcessAgent.lua").read_text(encoding="utf-8")
        self.assertIn("LrFileUtils.exists(sponsorPath) ~= true", process)

    def test_engine_runs_in_place_with_system_failure_fallback(self):
        source = (PLUGIN / "ProcessAgent.lua").read_text(encoding="utf-8")
        self.assertIn("local exePath = localExePath", source)
        self.assertIn(":gsub('%$', '\\\\$')", source)
        self.assertIn("isSystemFailure", source)
        self.assertIn("cp -RL", source)
        self.assertIn("commandFor(runtimeExePath)", source)
        self.assertNotIn("local retryCmd = cmd ..", source)

    def test_plugin_manager_does_not_run_blocking_engine_self_test(self):
        # LrTasks.execute 会等待任务；插件管理器的信息回调不在任务上下文中。
        center = (PLUGIN / "ErrorCenter.lua").read_text(encoding="utf-8")
        for required in ("--self-test", "errorCode", "ENGINE_NOT_STARTABLE"):
            self.assertIn(required, center)
        init = (PLUGIN / "Init.lua").read_text(encoding="utf-8")
        self.assertIn("LrTasks.startAsyncTask", init)
        self.assertIn("ErrorCenter.runEngineSelfTest", init)
        provider = (PLUGIN / "PluginInfoProvider.lua").read_text(encoding="utf-8")
        self.assertNotIn("runEngineSelfTest", provider)
        self.assertNotIn("LrTasks.execute", provider)
        self.assertIn("已找到打包引擎", provider)

    def test_distribution_workflows_fail_closed_and_use_independent_gates(self):
        root = PLUGIN.parent
        signer = (root / "scripts" / "sign_macos_tree.sh").read_text(encoding="utf-8")
        artifact_gate = (root / "scripts" / "verify_macos_artifact.sh").read_text(encoding="utf-8")
        pkg = (root / "packaging" / "build_macos_pkg.sh").read_text(encoding="utf-8")
        postinstall = (root / "packaging" / "pkg-scripts" / "postinstall").read_text(encoding="utf-8")
        self.assertIn("refusing ad-hoc signing", signer)
        self.assertIn("lipo -archs", artifact_gate)
        self.assertIn("vtool -show-build", artifact_gate)
        self.assertIn("notarytool submit", pkg)
        self.assertIn("engine self-test", postinstall)

    def test_cli_self_test_returns_structured_diagnostic(self):
        proc = subprocess.run(
            [sys.executable, str(PLUGIN / "detect_thumb.py"), "--self-test"],
            check=False,
            capture_output=True,
            text=True,
        )
        payload = __import__("json").loads(proc.stdout)
        self.assertIn("errorCode", payload)
        self.assertIn("architecture", payload)
        self.assertIn("dependencies", payload)

    def test_preview_render_cleanup_uses_lightroom_file_api(self):
        source = (PLUGIN / "ProcessAgent.lua").read_text(encoding="utf-8")
        self.assertNotIn("os.remove", source)
        self.assertIn("LrFileUtils.delete", source)

    def test_release_menu_does_not_reference_test_scripts(self):
        info = (PLUGIN / "Info.lua").read_text(encoding="utf-8")
        self.assertNotIn('file = "tests/', info)

    def test_build_removes_and_rejects_development_artifacts(self):
        source = (PLUGIN / "build.sh").read_text(encoding="utf-8")
        self.assertIn("ALLOWLIST", source)
        self.assertIn("missing or symlinked allowlist entry", source)

    def test_pyinstaller_spec_omits_removed_numpy_compatibility_modules(self):
        removed_modules = (
            "numpy.core._multiarray_tests",
            "numpy.core._operand_flag_tests",
            "numpy.core._rational_tests",
            "numpy.core._struct_ufunc_tests",
            "numpy.core._umath_tests",
            "numpy.core.memmap",
            "numpy.lib.polynomial",
            "numpy.lib.shape_base",
            "numpy.lib.twodim_base",
            "numpy.lib.type_check",
            "numpy.lib.ufunclike",
            "numpy.lib.utils",
        )
        specs = (PLUGIN / "NegativeCutter.spec", PLUGIN.parent / "APP" / "NegativeCutter.spec")
        for spec in specs:
            source = spec.read_text(encoding="utf-8")
            for module in removed_modules:
                self.assertNotIn(f"'{module}'", source, str(spec))


if __name__ == "__main__":
    unittest.main()
