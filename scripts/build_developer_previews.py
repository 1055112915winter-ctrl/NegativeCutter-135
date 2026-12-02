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
    # Preserve bundle symlinks and executable permissions.
    run("ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", stage, output)
    extracted = temp / (output.stem + "-extracted")
    run("ditto", "-x", "-k", output, extracted)
    return extracted / stage.name


def verify_macos(root):
    run(ROOT / "scripts/verify_macos_artifact.sh", "--root", root,
        "--arch", "arm64", "--min-macos", "14.0", "--allow-adhoc")
    target = root if root.suffix == ".app" else root / "NegativeCutter"
    run("codesign", "--verify", "--deep", "--strict", target)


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
                              (ROOT / "APP/NegativeCutter.spec", "app")]:
            if product == "app":
                run(sys.executable, ROOT / "APP/generate_icns.py", env=env)
            run(sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
                "--distpath", temp / product / "dist", "--workpath", temp / product / "work",
                spec, env=dict(env, PYINSTALLER_CONFIG_DIR=str(temp / "pyi-cache")))
        engine = temp / "engine/dist/NegativeCutter"
        app = temp / "app/dist/NegativeCutter.app"
        verify_macos(engine)
        smoke_engine(engine / "NegativeCutter", version)
        verify_macos(app)

        stage = temp / "NegativeCutter-Lightroom"
        payload = stage / plugin.name
        payload.mkdir(parents=True)
        # Consume the existing reviewed release allowlist; no broad source copy.
        script = (plugin / "build.sh").read_text()
        allowlist = re.search(r"\nALLOWLIST=\(\s*(.*?)\n\)", script, re.S)[1].split()
        for name in allowlist:
            source = engine if name == "NegativeCutter" else plugin / name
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
        warning = ("未公证开发预览，仅供测试。macOS 可能阻止运行；此包没有 Apple 公证或 Developer ID 信任。\n"
                   "请保留现有版本。不要通过批量移除 quarantine 绕过系统检查。\n")
        (stage / "READ-ME-FIRST.txt").write_text(warning + "安装：在终端运行 ./install.sh，然后重启 Lightroom。\n")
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
        (stage / "READ-ME-FIRST.txt").write_text(warning + "将 NegativeCutter.app 复制到独立测试目录后打开。\n")
        (stage / MANIFEST).write_text(inventory(stage))
        zip_path = output_dir / f"NegativeCutter-Standalone-v{version}-macos-arm64-{CHANNEL}.zip"
        extracted = archive(stage, zip_path, temp)
        verify_manifest(extracted)
        verify_macos(extracted / app.name)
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
