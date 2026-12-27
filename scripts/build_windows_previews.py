#!/usr/bin/env python3
"""Build and verify unsigned Windows x64 developer preview archives.

Run on the Windows build machine with the project venv Python (Python 3.12).
Each ZIP is extracted and verified (manifest, engine smoke, installer, app
startup smoke) before delivery. No Authenticode signing is claimed.
"""
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_developer_previews import (  # noqa: E402
    digest,
    inventory,
    smoke_engine,
    verify_manifest,
)

CHANNEL = "UNSIGNED-PREVIEW"
MANIFEST = "RELEASE-MANIFEST.sha256"
NOTICE = ROOT / "packaging/unnotarized/READ-ME-FIRST-WINDOWS.txt"

LR_ALLOWLIST = (
    "ApplierAgent.lua", "BatchProcess.lua", "CropCleaner.lua", "DetectFrames.lua",
    "DragReview.lua", "ErrorCenter.lua", "Feedback.lua", "FeedbackPack.lua",
    "Info.lua", "Init.lua", "PluginInfoProvider.lua", "PreviewAgent.lua",
    "PreviewRuntime.lua", "ProcessAgent.lua", "RecognitionWorkflow.lua",
    "Shutdown.lua", "Sponsor.lua", "ThumbnailAgent.lua", "json.lua",
    "LICENSE", "README.md", "INSTALL.md", "THIRD-PARTY-LICENSES.md",
    "detect_thumb.py", "filmcrop", "NegativeCutter",
)
DUST_LR_ALLOWLIST = (
    "Info.lua", "Init.lua", "PluginInfoProvider.lua", "DustAgent.lua", "DustWorkflow.lua",
    "json.lua", "LICENSE", "README.md", "NegativeCutter",
)


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def make_zip(stage, output):
    if output.exists():
        output.unlink()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(stage.rglob("*")):
            arcname = path.relative_to(stage.parent).as_posix()
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink in Windows payload: {path}")
            if path.is_file():
                info = zipfile.ZipInfo.from_file(path, arcname)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
    return output


def smoke_windows_app_launch(exe):
    import time

    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    with tempfile.TemporaryDirectory(prefix="nc-win-app-home-") as home:
        env["USERPROFILE"] = home
        env["HOME"] = home
        proc = subprocess.Popen([str(exe)], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                code = proc.poll()
                if code is not None:
                    out, err = proc.communicate(timeout=5)
                    raise ValueError(f"Packaged Windows APP exited early ({code}): {exe}\n{out}\n{err}")
                time.sleep(0.25)
            print(f"Windows packaged APP startup smoke PASS: {exe}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate(timeout=5)


def make_icon(work):
    from PIL import Image

    ico = work / "NegativeCutter.ico"
    with Image.open(ROOT / "APP/NegativeCutter.icns") as image:
        image.save(ico, format="ICO",
                   sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ico


def smoke_dust_16bit(engine_exe):
    import json

    import cv2
    import numpy as np

    with tempfile.TemporaryDirectory(prefix="nc-win-dust16-") as tmp:
        work = Path(tmp)
        rng = np.random.default_rng(42)
        base = rng.normal(42000, 600, size=(240, 320, 3)).clip(30000, 50000).astype(np.uint16)
        base[120:123, 120:123] = 65000
        src = work / "scan16.tif"
        dst = work / "scan16_fixed.tif"
        if not cv2.imwrite(str(src), base[..., ::-1]):
            raise ValueError("Failed to write 16-bit test TIFF")
        result = json.loads(run(engine_exe, "--dust-remove", "--input", src,
                                "--output", dst, capture_output=True, text=True).stdout)
        if result.get("ok") is not True or not dst.is_file():
            raise ValueError(f"Windows 16-bit dust repair failed: {result}")
        arr = cv2.imread(str(dst), cv2.IMREAD_UNCHANGED)
        if arr is None or arr.dtype != np.uint16 or arr.shape != base.shape:
            raise ValueError(f"Windows 16-bit dtype/size changed: {getattr(arr, 'dtype', None)} {getattr(arr, 'shape', None)}")
        print("Windows 16-bit dust repair smoke PASS")


def copy_allowlist(plugin_dir, names, payload, engine):
    for name in names:
        source = engine if name == "NegativeCutter" else plugin_dir / name
        if not source.exists():
            raise ValueError(f"Missing plugin component: {name}")
        dest = payload / name
        if source.is_dir():
            shutil.copytree(source, dest, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "*.pyo"))
        else:
            shutil.copy2(source, dest)


def verify_info_modules(payload):
    info = (payload / "Info.lua").read_text(encoding="utf-8")
    for name in re.findall(r'''(?:file|Lr\w+Plugin|LrPluginInfoProvider)\s*=\s*["']([^"']+\.lua)["']''', info):
        if not (payload / name).is_file():
            raise ValueError(f"Missing Lightroom module: {name}")


def main():
    if sys.platform != "win32" or platform.machine().upper() not in ("AMD64", "X86_64"):
        raise SystemExit("This script must run on Windows x64")

    version = re.search(r'__version__ = "([^"]+)"',
                        (ROOT / "APP/filmcrop/__init__.py").read_text(encoding="utf-8"))[1]
    output_dir = ROOT / "release" / f"v{version}-windows-preview"
    output_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(output_dir.glob("*.zip")) + [output_dir / "SHA256SUMS.txt"]:
        if stale.exists():
            stale.unlink()

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               PYINSTALLER_CONFIG_DIR=str(ROOT / "release" / f"v{version}-windows-preview" / ".pyi-cache"))
    # Keep PyInstaller cache outside the deliverable tree.
    with tempfile.TemporaryDirectory(prefix="nc-win-pyi-cache-") as cache_dir:
        env["PYINSTALLER_CONFIG_DIR"] = cache_dir
        artifacts = []
        with tempfile.TemporaryDirectory(prefix="nc-win-preview-") as work:
            temp = Path(work)
            icon = make_icon(temp)
            env["NEGATIVECUTTER_ICON_ICO"] = str(icon)
            py = sys.executable
            plugin = ROOT / "NegativeCutter-135.lrplugin"
            dust_plugin = ROOT / "NegativeCutter-Dust.lrplugin"

            for spec, product in [
                (plugin / "NegativeCutter.spec", "engine"),
                (ROOT / "APP/NegativeCutter.spec", "app"),
                (dust_plugin.parent / "DustApp/NegativeCutterDust.spec", "dust"),
            ]:
                run(py, "-m", "PyInstaller", "--clean", "--noconfirm",
                    "--distpath", temp / product / "dist",
                    "--workpath", temp / product / "work",
                    spec, env=env)

            engine = temp / "engine/dist/NegativeCutter"
            smoke_engine(engine / "NegativeCutter.exe", version)
            smoke_dust_16bit(engine / "NegativeCutter.exe")
            app_dir = temp / "app/dist/NegativeCutter"
            dust_dir = temp / "dust/dist/NegativeCutterDust"
            smoke_windows_app_launch(app_dir / "NegativeCutter.exe")
            smoke_windows_app_launch(dust_dir / "NegativeCutterDust.exe")

            # 1. Lightroom crop plugin
            stage = temp / "NegativeCutter-Lightroom"
            payload = stage / plugin.name
            payload.mkdir(parents=True)
            copy_allowlist(plugin, LR_ALLOWLIST, payload, engine)
            verify_info_modules(payload)
            (payload / MANIFEST).write_text(inventory(payload), encoding="utf-8")
            shutil.copy2(ROOT / "packaging/windows/install.ps1", stage / "install.ps1")
            shutil.copy2(ROOT / "packaging/windows/install.cmd", stage / "install.cmd")
            shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
            zip_path = output_dir / f"NegativeCutter-Lightroom-v{version}-windows-x64-{CHANNEL}.zip"
            make_zip(stage, zip_path)

            extracted = temp / "extracted-lr"
            extracted.mkdir()
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extracted)
            ex_root = extracted / stage.name
            verify_manifest(ex_root / plugin.name)
            smoke_engine(ex_root / plugin.name / "NegativeCutter/NegativeCutter.exe", version)
            modules = temp / "ModulesLR"
            run("cmd.exe", "/c", ex_root / "install.cmd",
                env=dict(env, NEGATIVECUTTER_MODULES_DIR=str(modules)))
            verify_manifest(modules / plugin.name)
            run(modules / plugin.name / "NegativeCutter/NegativeCutter.exe", "--self-test",
                capture_output=True, text=True)
            artifacts.append(zip_path)

            # 2. Standalone crop app
            stage = temp / "NegativeCutter-Standalone"
            shutil.copytree(app_dir, stage)
            shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
            (stage / MANIFEST).write_text(inventory(stage), encoding="utf-8")
            zip_path = output_dir / f"NegativeCutter-Standalone-v{version}-windows-x64-{CHANNEL}.zip"
            make_zip(stage, zip_path)
            extracted = temp / "extracted-standalone"
            extracted.mkdir()
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extracted)
            verify_manifest(extracted / stage.name)
            smoke_windows_app_launch(extracted / stage.name / "NegativeCutter.exe")
            artifacts.append(zip_path)

            # 3. Standalone dust app
            stage = temp / "NegativeCutter-Dust"
            shutil.copytree(dust_dir, stage)
            shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
            (stage / MANIFEST).write_text(inventory(stage), encoding="utf-8")
            zip_path = output_dir / f"NegativeCutter-Dust-v{version}-windows-x64-{CHANNEL}.zip"
            make_zip(stage, zip_path)
            extracted = temp / "extracted-dust"
            extracted.mkdir()
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extracted)
            verify_manifest(extracted / stage.name)
            smoke_windows_app_launch(extracted / stage.name / "NegativeCutterDust.exe")
            artifacts.append(zip_path)

            # 4. Lightroom dust plugin
            stage = temp / "NegativeCutter-Dust-Lightroom"
            payload = stage / dust_plugin.name
            payload.mkdir(parents=True)
            copy_allowlist(dust_plugin, DUST_LR_ALLOWLIST, payload, engine)
            verify_info_modules(payload)
            (payload / MANIFEST).write_text(inventory(payload), encoding="utf-8")
            shutil.copy2(ROOT / "packaging/windows/install.ps1", stage / "install.ps1")
            shutil.copy2(ROOT / "packaging/windows/install.cmd", stage / "install.cmd")
            shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
            zip_path = output_dir / f"NegativeCutter-Dust-Lightroom-v{version}-windows-x64-{CHANNEL}.zip"
            make_zip(stage, zip_path)
            extracted = temp / "extracted-dust-lr"
            extracted.mkdir()
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extracted)
            verify_manifest(extracted / stage.name / dust_plugin.name)
            smoke_engine(extracted / stage.name / dust_plugin.name / "NegativeCutter/NegativeCutter.exe", version)
            modules = temp / "ModulesDustLR"
            run("cmd.exe", "/c", extracted / stage.name / "install.cmd",
                env=dict(env, NEGATIVECUTTER_MODULES_DIR=str(modules)))
            verify_manifest(modules / dust_plugin.name)
            artifacts.append(zip_path)

    (output_dir / "SHA256SUMS.txt").write_text(
        "".join(f"{digest(p)}  {p.name}\n" for p in artifacts), encoding="ascii")
    print(f"Windows previews verified: {output_dir}")
    print("Authenticode signature: NOT PRESENT (unsigned preview)")
    print("Windows Lightroom host acceptance: NOT PERFORMED (Lightroom not installed on build machine)")


if __name__ == "__main__":
    main()
