#!/usr/bin/env python3
"""Build isolated, explicitly UNNOTARIZED previews; never bypass release scripts.

Run with the prepared .venv Python on macOS arm64. Existing installed bundles
are untouched. Every archive is extracted and verified before delivery.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHANNEL = "UNNOTARIZED-DEVELOPER-PREVIEW"
MANIFEST = "RELEASE-MANIFEST.sha256"
# Reviewed payload for the standalone dust Lightroom plugin.
DUST_PLUGIN_ALLOWLIST = (
    "Info.lua", "Init.lua", "PluginInfoProvider.lua", "DustAgent.lua", "DustWorkflow.lua",
    "json.lua", "LICENSE", "README.md", "NegativeCutter",
)
# Single source of truth for the unnotarized install/allow notice. Copied into
# every archive so the packaged instructions cannot drift from each other.
NOTICE = ROOT / "packaging/unnotarized/READ-ME-FIRST.txt"


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(root):
    entries = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == MANIFEST:
            continue
        if any(part.lower() in {"marketing", ".claude", ".codex", "tests", "handoff", "handoffs", "plan", "plans"}
               for part in path.relative_to(root).parts):
            raise ValueError(f"Forbidden payload: {rel}")
        if (re.search(r"(handoff|plan|agents?)\.md$", path.name, re.I)
                or path.name in {"findings.md", "progress.md"}):
            raise ValueError(f"Internal document: {rel}")
        if path.is_symlink():
            target = path.readlink()
            if target.is_absolute() or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"Unsafe symlink: {rel}")
            entries.append(f"link  {rel} -> {target}\n")
        elif path.is_file():
            entries.append(f"{digest(path)}  {rel}\n")
    return "".join(entries)


def verify_manifest(root):
    if (root / MANIFEST).read_text() != inventory(root):
        raise ValueError(f"Payload changed: {root}")


def archive(stage, output, temp):
    # Preserve symlinks/permissions without AppleDouble (__MACOSX / ._) noise.
    if output.exists():
        output.unlink()
    run("/usr/bin/zip", "-y", "-q", "-r", str(output), stage.name,
        "-x", "*.DS_Store", "*/._*", "._*", "__MACOSX/*",
        cwd=stage.parent, env=dict(os.environ, COPYFILE_DISABLE="1"))
    extracted = temp / (output.stem + "-extracted")
    run("ditto", "-x", "-k", output, extracted)
    return extracted / stage.name


def verify_macos(root):
    run(ROOT / "scripts/verify_macos_artifact.sh", "--root", root,
        "--arch", "arm64", "--min-macos", "14.0", "--allow-adhoc")
    target = root if root.suffix == ".app" else root / "NegativeCutter"
    run("codesign", "--verify", "--deep", "--strict", target)


def app_executable(app):
    """Resolve the bundle executable instead of assuming the product name."""
    info = app / "Contents/Info.plist"
    name = subprocess.run(
        ["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleExecutable", str(info)],
        capture_output=True, text=True,
    ).stdout.strip()
    return app / "Contents/MacOS" / (name or "NegativeCutter")


def smoke_app_launch(app):
    """A signature-valid APP must also survive real frozen-runtime startup."""
    executable = app_executable(app)
    with tempfile.TemporaryDirectory(prefix="negativecutter-app-home-") as home:
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=home)
        process = subprocess.Popen(
            [str(executable)], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            try:
                stdout, stderr = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                print(f"Packaged APP startup: PASS ({app})")
            else:
                raise ValueError(
                    f"Packaged APP exited during startup: {process.returncode}\n"
                    f"{stdout}\n{stderr}"
                )
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=5)


def smoke_engine(engine, version):
    report = json.loads(run(engine, "--self-test", capture_output=True, text=True).stdout)
    if report.get("ok") is not True or report.get("version") != version:
        raise ValueError(f"Engine self-test/version mismatch: {report}")
    for name, count, fmt in [("raw0014.dng", 6, "35mm"), ("Untitled (3).tif", 4, "645")]:
        path = ROOT / "test_files" / name
        result = json.loads(run(engine, path, "--frames", count, "--format", fmt,
                                "--original", path, capture_output=True, text=True).stdout)
        if result.get("error") or result.get("frameCount") != count or result.get("needsReview"):
            raise ValueError(f"Packaged recognition failed: {name}")
    failed = run_unchecked(engine, "/nonexistent/negativecutter-release-smoke.tif")
    result = json.loads(failed.stdout)
    if result.get("errorCode") != "FILE_NOT_FOUND" or not result.get("hint"):
        raise ValueError("Packaged error taxonomy missing")
    smoke_polaroid_and_repairs(engine)


def smoke_polaroid_and_repairs(engine):
    """Exercise the packaged polaroid, stripe, and dust paths with real IO."""
    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory(prefix="negativecutter-feature-smoke-") as directory:
        work = Path(directory)
        polaroid = work / "polaroid.png"
        image = Image.new("L", (900, 700), 25)
        draw = ImageDraw.Draw(image)
        draw.rectangle((315, 135, 584, 564), fill=240)
        draw.rectangle((337, 157, 562, 502), fill=70)
        image.save(polaroid)
        result = json.loads(run(
            engine, polaroid, "--frames", 0, "--format", "instax",
            "--original", polaroid, capture_output=True, text=True,
        ).stdout)
        frames = result.get("frames")
        if (result.get("error") or result.get("needsReview") is not False
                or result.get("frameCount") != 1 or not isinstance(frames, list)
                or len(frames) != 1):
            raise ValueError(f"Packaged polaroid detection failed: {result}")
        if len(frames[0].get("corners", [])) != 4 or len(frames[0].get("photoBox", [])) != 4:
            raise ValueError(f"Packaged polaroid metadata missing: {result}")

        dusted = work / "dusted.png"
        cleaned = work / "cleaned.png"
        image = Image.new("RGB", (400, 300), (120, 110, 130))
        draw = ImageDraw.Draw(image)
        draw.ellipse((197, 147, 203, 153), fill=(255, 255, 255))
        draw.ellipse((297, 197, 305, 205), fill=(0, 0, 0))
        draw.rectangle((99, 0, 100, 299), fill=(165, 155, 175))
        image.save(dusted)
        result = json.loads(run(
            engine, "--dust-remove", "--input", dusted, "--output", cleaned,
            "--stripes", capture_output=True, text=True,
        ).stdout)
        if (result.get("ok") is not True or result.get("spotCount", 0) < 2
                or result.get("stripeBands", 0) < 1 or not cleaned.is_file()):
            raise ValueError(f"Packaged dust/stripe repair failed: {result}")
        with Image.open(cleaned) as repaired:
            pixels = repaired.convert("RGB")
            if max(pixels.getpixel((200, 150))) > 200 or min(pixels.getpixel((300, 200))) < 40:
                raise ValueError("Packaged dust repair left source spots")
            if max(abs(a - b) for a, b in zip(
                    pixels.getpixel((100, 120)), pixels.getpixel((90, 120)))) > 10:
                raise ValueError("Packaged stripe repair left source stripe")


def run_unchecked(*args):
    return subprocess.run([str(a) for a in args], capture_output=True, text=True)


def main():
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("Only the validated macOS arm64 preview target is supported")
    version = re.search(r'__version__ = "([^"]+)"',
                        (ROOT / "APP/filmcrop/__init__.py").read_text())[1]
    c1version = re.search(r'__version__ = "([^"]+)"',
                          (ROOT / "NegativeCutter-CaptureOne/negativecutter_captureone/__init__.py").read_text())[1]
    output_dir = ROOT / "release" / f"v{version}-developer-preview"
    output_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               PYTHONDONTWRITEBYTECODE="1", MACOSX_DEPLOYMENT_TARGET="14.0", PYI_TARGET_ARCH="arm64")
    artifacts = []
    with tempfile.TemporaryDirectory(prefix="negativecutter-preview-") as work:
        temp = Path(work)
        plugin = ROOT / "NegativeCutter-135.lrplugin"
        for spec, product in [(plugin / "NegativeCutter.spec", "engine"),
                              (ROOT / "APP/NegativeCutter.spec", "app"),
                              (ROOT / "DustApp/NegativeCutterDust.spec", "dust")]:
            if product in ("app", "dust"):
                run(sys.executable, ROOT / "APP/generate_icns.py", env=env)
            run(sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
                "--distpath", temp / product / "dist", "--workpath", temp / product / "work",
                spec, env=dict(env, PYINSTALLER_CONFIG_DIR=str(temp / "pyi-cache")))
        engine = temp / "engine/dist/NegativeCutter"
        app = temp / "app/dist/NegativeCutter.app"
        verify_macos(engine)
        smoke_engine(engine / "NegativeCutter", version)
        verify_macos(app)
        smoke_app_launch(app)

        stage = temp / "NegativeCutter-Lightroom"
        payload = stage / plugin.name
        payload.mkdir(parents=True)
        # Consume the existing reviewed release allowlist; no broad source copy.
        helper = temp / "helper" / "NegativeCutterReview"
        run(ROOT / "scripts/build_review_helper.sh", helper)
        script = (plugin / "build.sh").read_text()
        allowlist = re.search(r"\nALLOWLIST=\(\s*(.*?)\n\)", script, re.S)[1].split()
        for name in allowlist:
            source = (engine if name == "NegativeCutter"
                      else helper if name == "NegativeCutterReview" else plugin / name)
            if source.is_dir():
                shutil.copytree(source, payload / name, symlinks=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
            else:
                shutil.copy2(source, payload / name)
        info = (payload / "Info.lua").read_text()
        for name in re.findall(r'''(?:file|Lr\w+Plugin|LrPluginInfoProvider)\s*=\s*["']([^"']+\.lua)["']''', info):
            if not (payload / name).is_file():
                raise ValueError(f"Missing Lightroom module: {name}")
        (payload / MANIFEST).write_text(inventory(payload))
        shutil.copy2(plugin / "install.sh", stage / "install.sh")
        shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
        zip_path = output_dir / f"NegativeCutter-Lightroom-v{version}-macos-arm64-{CHANNEL}.zip"
        extracted = archive(stage, zip_path, temp)
        verify_manifest(extracted / plugin.name)
        verify_macos(extracted / plugin.name / "NegativeCutter")
        smoke_engine(extracted / plugin.name / "NegativeCutter/NegativeCutter", version)
        # Exercise the actual installer against an isolated Modules directory.
        modules = temp / "Modules"
        modules.mkdir()
        run(extracted / "install.sh", env=dict(env, NEGATIVECUTTER_MODULES_DIR=str(modules)))
        verify_manifest(modules / plugin.name)
        artifacts.append(zip_path)

        stage = temp / "NegativeCutter-Standalone"
        stage.mkdir()
        run("ditto", app, stage / app.name)
        shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
        (stage / MANIFEST).write_text(inventory(stage))
        zip_path = output_dir / f"NegativeCutter-Standalone-v{version}-macos-arm64-{CHANNEL}.zip"
        extracted = archive(stage, zip_path, temp)
        verify_manifest(extracted)
        verify_macos(extracted / app.name)
        smoke_app_launch(extracted / app.name)
        artifacts.append(zip_path)

        dust_app = temp / "dust/dist/NegativeCutter Dust.app"
        verify_macos(dust_app)
        smoke_app_launch(dust_app)

        stage = temp / "NegativeCutter-Dust"
        stage.mkdir()
        run("ditto", dust_app, stage / dust_app.name)
        shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
        (stage / MANIFEST).write_text(inventory(stage))
        zip_path = output_dir / f"NegativeCutter-Dust-v{version}-macos-arm64-{CHANNEL}.zip"
        extracted = archive(stage, zip_path, temp)
        verify_manifest(extracted)
        verify_macos(extracted / dust_app.name)
        smoke_app_launch(extracted / dust_app.name)
        artifacts.append(zip_path)

        dust_plugin = ROOT / "NegativeCutter-Dust.lrplugin"
        dust_names = [name for name in DUST_PLUGIN_ALLOWLIST]
        stage = temp / "NegativeCutter-Dust-Lightroom"
        payload = stage / dust_plugin.name
        payload.mkdir(parents=True)
        for name in dust_names:
            source = engine if name == "NegativeCutter" else dust_plugin / name
            if not source.exists():
                raise ValueError(f"Missing dust plugin component: {name}")
            if source.is_dir():
                shutil.copytree(source, payload / name, symlinks=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
            else:
                shutil.copy2(source, payload / name)
        info = (payload / "Info.lua").read_text()
        for name in re.findall(r'''(?:file|Lr\w+Plugin|LrPluginInfoProvider)\s*=\s*["']([^"']+\.lua)["']''', info):
            if not (payload / name).is_file():
                raise ValueError(f"Missing dust Lightroom module: {name}")
        (payload / MANIFEST).write_text(inventory(payload))
        shutil.copy2(dust_plugin / "install.sh", stage / "install.sh")
        shutil.copy2(NOTICE, stage / "READ-ME-FIRST.txt")
        zip_path = output_dir / f"NegativeCutter-Dust-Lightroom-v{version}-macos-arm64-{CHANNEL}.zip"
        extracted = archive(stage, zip_path, temp)
        verify_manifest(extracted / dust_plugin.name)
        verify_macos(extracted / dust_plugin.name / "NegativeCutter")
        smoke_engine(extracted / dust_plugin.name / "NegativeCutter/NegativeCutter", version)
        modules = temp / "DustModules"
        modules.mkdir()
        run(extracted / "install.sh", env=dict(env, NEGATIVECUTTER_MODULES_DIR=str(modules)))
        verify_manifest(modules / dust_plugin.name)
        artifacts.append(zip_path)

        zip_path = output_dir / f"NegativeCutter-CaptureOne-v{c1version}-macos-arm64-{CHANNEL}.zip"
        run(ROOT / "NegativeCutter-CaptureOne/build_developer_preview.sh", env=dict(
            env, NEGATIVECUTTER_CAPTUREONE_ENGINE_SOURCE=str(engine),
            NEGATIVECUTTER_CAPTUREONE_OUTPUT_ZIP=str(zip_path)))
        artifacts.append(zip_path)
    (output_dir / "SHA256SUMS.txt").write_text("".join(f"{digest(p)}  {p.name}\n" for p in artifacts))
    print(f"Developer previews verified: {output_dir}")
    print("Developer ID / notarization / independent target Mac: NOT VERIFIED")


if __name__ == "__main__":
    main()
