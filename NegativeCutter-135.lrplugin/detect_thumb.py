#!/usr/bin/env python3
"""
FilmCrop 缩略图分析 - 兼容 CLI 入口
版本: v2.5.0 - 核心算法已提取到 filmcrop 包

向后兼容原有命令行接口：
    python3 detect_thumb.py <thumb_path> [--frames N] [--cleanup-scale X.X] [--original <path>]
"""

import json
import os
import platform
import subprocess
import sys
import time
import traceback
from pathlib import Path

# Prevent Python from writing bytecode caches that can mask source changes
sys.dont_write_bytecode = True

# File diagnostics are opt-in. Normal Lightroom runs already return structured
# diagnostics on stdout and must not write source paths beside the plugin.
_LOG_ENV = os.environ.get("NEGATIVECUTTER_DEBUG_LOG")
_LOG_PATH = Path(_LOG_ENV).expanduser() if _LOG_ENV else None
_MAX_LOG_BYTES = 512 * 1024

def _log(msg):
    if _LOG_PATH is None:
        return
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _MAX_LOG_BYTES:
            with open(_LOG_PATH, "rb") as existing:
                existing.seek(-(_MAX_LOG_BYTES // 2), 2)
                tail = existing.read()
            _LOG_PATH.write_bytes(tail)
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass

_log("detect_thumb.py started")

MINIMUM_MACOS_VERSION = os.environ.get("NEGATIVECUTTER_MIN_MACOS_VERSION", "14.0")
SUPPORTED_ARCHITECTURES = {"arm64", "x86_64"}

# Force local filmcrop package to take precedence over any system installation
_script_dir = str(Path(__file__).parent)
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)
elif sys.path[0] != _script_dir:
    sys.path.remove(_script_dir)
    sys.path.insert(0, _script_dir)

# Development checkout layout: the canonical core (including the error
# taxonomy) lives in <repo>/src. The packaged engine embeds it instead.
_src_dir = str(Path(__file__).resolve().parent.parent / "src")
if Path(_src_dir).is_dir() and _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

def _load_detector():
    """Delay detector loading so preview rendering remains a lightweight path."""
    try:
        from filmcrop.detector import analyze_image
        import filmcrop.detector as detector_mod
    except ImportError:
        _log("ImportError from filmcrop, trying fallback paths")
        if _script_dir not in sys.path:
            sys.path.insert(0, _script_dir)
        from filmcrop.detector import analyze_image
        import filmcrop.detector as detector_mod
    detector_path = getattr(detector_mod, "__file__", "unknown")
    try:
        detector_mtime = int(Path(detector_path).stat().st_mtime)
    except (OSError, ValueError):
        detector_mtime = 0
    _log("import analyze_image OK")
    return analyze_image, detector_path, detector_mtime


def _version_tuple(value):
    try:
        return tuple(int(part) for part in value.split(".")[:3])
    except (AttributeError, TypeError, ValueError):
        return (0,)


def _taxonomy_payload(code):
    """Attach category/hint from the canonical registry when importable.

    The Lightroom ErrorCenter keeps its own mirror of this taxonomy, so a
    missing core module only degrades the payload to a bare errorCode.
    """
    try:
        from negativecutter_core.errors import error_payload
        return error_payload(code)
    except Exception:
        return {"errorCode": code}


def _error_code(message):
    text = str(message).lower()
    if "bad cpu type" in text or "exec format" in text or "architecture" in text:
        return "UNSUPPORTED_ARCHITECTURE"
    if "dyld" in text or "library not loaded" in text or "no module named" in text:
        return "DEPENDENCY_LOAD_FAILED"
    if "operation not permitted" in text or "code signature" in text or "codesign" in text:
        return "SIGNATURE_OR_GATEKEEPER_BLOCKED"
    if "permission denied" in text or "cannot execute" in text:
        return "EXECUTION_PERMISSION_DENIED"
    if (
        "decode" in text
        or "无法解码" in text
        or "cannot identify image" in text
        or "unidentifiedimageerror" in text
        or "damaged" in text
        or "truncated" in text
        or "exif" in text
    ):
        return "IMAGE_DECODE_FAILED"
    return "ENGINE_LOAD_FAILED"


def _quarantine_state(path):
    if sys.platform != "darwin":
        return "not-applicable"
    try:
        result = subprocess.run(
            ["xattr", "-p", "com.apple.quarantine", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        return "present" if result.returncode == 0 else "absent-or-unreadable"
    except OSError:
        return "unavailable"


def _self_test():
    """Run a photo-free runtime probe and return a structured diagnostic."""
    from filmcrop import __version__
    architecture = platform.machine()
    macos_version = platform.mac_ver()[0] if sys.platform == "darwin" else ""
    result = {
        "ok": True,
        "version": __version__,
        "errorCode": "OK",
        "executablePath": sys.executable,
        "architecture": architecture,
        "pythonVersion": sys.version.split()[0],
        "macOSVersion": macos_version or "unknown",
        "minimumMacOSVersion": MINIMUM_MACOS_VERSION,
        "quarantine": _quarantine_state(sys.executable),
        "dependencies": {},
        "signatureCheck": ("run codesign/spctl outside the engine"
                           if sys.platform == "darwin"
                           else "unsigned preview; SmartScreen may prompt"),
    }
    if sys.platform not in ("darwin", "win32"):
        result.update(ok=False, errorCode="UNSUPPORTED_PLATFORM",
                      error=f"unsupported platform: {sys.platform}")
    elif sys.platform == "win32" and architecture.upper() not in ("AMD64", "X86_64"):
        result.update(
            ok=False,
            errorCode="UNSUPPORTED_ARCHITECTURE",
            error=f"unsupported Windows architecture: {architecture}",
        )
    elif sys.platform == "darwin" and architecture not in SUPPORTED_ARCHITECTURES:
        result.update(
            ok=False,
            errorCode="UNSUPPORTED_ARCHITECTURE",
            error=f"unsupported architecture: {architecture}",
        )
    elif sys.platform == "darwin" and macos_version and _version_tuple(macos_version) < _version_tuple(MINIMUM_MACOS_VERSION):
        result.update(
            ok=False,
            errorCode="UNSUPPORTED_MACOS_VERSION",
            error=f"macOS {macos_version} is below minimum {MINIMUM_MACOS_VERSION}",
        )

    try:
        import numpy
        result["dependencies"]["numpy"] = getattr(numpy, "__version__", "installed")
        from PIL import Image
        result["dependencies"]["Pillow"] = getattr(Image, "__version__", "installed")
        _load_detector()
        result["dependencies"]["detector"] = "loaded"
    except Exception as exc:
        result.update(ok=False, errorCode=_error_code(exc), error=str(exc))

    if not result["ok"]:
        result.update(_taxonomy_payload(result["errorCode"]))
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["ok"] else 1


def _preview_error(message):
    print(json.dumps({"error": str(message)}, separators=(",", ":")))
    print(str(message), file=sys.stderr)
    return 2


def _dust_error(message, code="ENGINE_LOAD_FAILED"):
    payload = {"error": str(message)}
    payload.update(_taxonomy_payload(code))
    print(json.dumps(payload, separators=(",", ":")))
    print(str(message), file=sys.stderr)
    return 2


def _dust_remove_cli(args):
    """--dust-remove: repair optional stripes and dust; JSON on stdout."""
    from negativecutter_core import dust as dust_mod

    missing = [name for name in ("input", "output") if getattr(args, name) is None]
    if missing:
        return _dust_error("missing required dust arguments: " + ", ".join(missing))
    if not Path(args.input).exists():
        return _dust_error(f"文件不存在: {args.input}", "FILE_NOT_FOUND")
    t0 = time.time()
    try:
        img = dust_mod.imread_any(args.input)
        repaired = img
        stripe_bands = 0
        stripe_pixels = 0
        if args.stripes:
            stripes = dust_mod.detect_stripes(
                img, sensitivity=args.sensitivity,
                min_len=args.stripe_min_len, max_width=args.stripe_max_width,
            )
            if stripes.bands:
                repaired = dust_mod.repair_stripes(repaired, stripes.mask)
            stripe_bands = len(stripes.bands)
            stripe_pixels = int(stripes.mask.sum())
            del stripes
        tilted_bands = 0
        tilted_pixels = 0
        lama_chunks = 0
        lama_used = False
        if getattr(args, "lama_lines", False):
            from negativecutter_core import lama_component

            repaired, stats = lama_component.repair_all_lines(
                repaired, chunk=args.lama_chunk)
            tilted_bands = stats["classicalTracks"] + (
                1 if stats["lamaChunks"] else 0)
            tilted_pixels = stats["maskedPixels"]
            lama_chunks = stats["lamaChunks"]
            lama_used = lama_chunks > 0
        if getattr(args, "tilted_stripes", False) and not lama_used:
            from negativecutter_core import tilted_stripes as tilted_mod
            tracks = tilted_mod.detect_tilted_stripes(
                repaired,
                min_dev=args.tilted_min_dev,
                min_span_ratio=args.tilted_min_span_ratio,
                max_width=args.tilted_max_width,
                max_step=args.tilted_max_step,
                min_strength=args.tilted_min_strength,
                step_level=args.tilted_step_level,
                max_step_bad_ratio=args.tilted_max_step_bad_ratio,
            )
            if tracks:
                repaired, tilted_mask = tilted_mod.repair_tilted_stripes(
                    repaired, tracks, return_mask=True)
                tilted_bands = len(tracks)
                tilted_pixels = int(tilted_mask.sum())
                del tilted_mask
        hair_count = 0
        hair_pixels = 0
        if getattr(args, "hairs", False):
            from negativecutter_core import hairs as hairs_mod
            hair_result = hairs_mod.detect_hairs(
                repaired, sensitivity=args.sensitivity)
            if hair_result.mask.any():
                hairs_mod.repair_hairs(repaired, hair_result)
                hair_count = hair_result.count
                hair_pixels = int(hair_result.mask.sum())
        spot_count = 0
        masked_pixels = 0
        if not getattr(args, "no_dust", False):
            result = dust_mod.detect_spots(
                repaired, sensitivity=args.sensitivity,
                min_area=args.min_area, max_bbox=args.max_size, dilate=args.dilate,
                protect_ring_std=args.protect_ring_std,
                dark_boost=args.dark_boost,
                dark_threshold_scale=args.dark_threshold_scale,
            )
            if result.spots:
                repaired = dust_mod.repair_image(repaired, result.mask, radius=args.radius)
            spot_count = len(result.spots)
            masked_pixels = int(result.mask.sum())
            # Free the full-image mask before encoding the output; imencode
            # needs its own large buffer on top of the image.
            del result
        dust_mod.write_image(args.output, repaired)
    except dust_mod.DustCancelledError as exc:  # not cancellable from CLI, defensive
        return _dust_error(exc, "ENGINE_LOAD_FAILED")
    except Exception as exc:
        _log(f"dust remove FAILED: {exc}\n{traceback.format_exc()}")
        return _dust_error(exc, _error_code(exc))
    print(json.dumps({
        "ok": True,
        "outputPath": str(args.output),
        "spotCount": spot_count,
        "maskedPixels": masked_pixels,
        "stripeBands": stripe_bands,
        "stripePixels": stripe_pixels,
        "tiltedStripeBands": tilted_bands,
        "tiltedStripePixels": tilted_pixels,
        "lamaChunks": lama_chunks,
        "lamaUsed": lama_used,
        "hairCount": hair_count,
        "hairPixels": hair_pixels,
        "elapsedSec": round(time.time() - t0, 2),
    }, separators=(",", ":")))
    return 0


def _render_preview_cli(args):
    from filmcrop.preview import adjust_frames, render_preview

    required = ("input", "frames_json", "source_width", "source_height", "output")
    missing = [name for name in required if getattr(args, name) is None]
    if missing:
        return _preview_error("missing required preview arguments: " + ", ".join(missing))
    try:
        payload = json.loads(Path(args.frames_json).read_text(encoding="utf-8"))
        frames = payload.get("frames") if isinstance(payload, dict) else payload
        if not isinstance(frames, list):
            raise ValueError("frames JSON must be a list or an object with a frames list")
        adjusted = adjust_frames(frames, args.source_width, args.source_height, {
            "top": args.top_px, "bottom": args.bottom_px,
            "left": args.left_px, "right": args.right_px,
        })
        output = render_preview(args.input, adjusted, args.output)
    except Exception as exc:
        _log(f"render preview FAILED: {exc}\n{traceback.format_exc()}")
        return _preview_error(exc)
    print(json.dumps({"previewPath": str(output), "frameCount": len(adjusted), "frames": adjusted}, separators=(",", ":")))
    return 0


def _export_preview_cli(args):
    from PIL import Image

    if not args.input or not args.output:
        return _preview_error("missing --input or --output")
    try:
        import numpy as np
        from negativecutter_core.detector import load_dng_preview_array

        path = Path(args.input)
        if path.suffix.lower() == ".dng":
            arr, _, _ = load_dng_preview_array(str(path))
            if arr.ndim == 2:
                img = Image.fromarray(arr.astype("uint8") if arr.max() <= 255 else (arr / 257.0).clip(0, 255).astype("uint8"), mode="L").convert("RGB")
            else:
                arr = arr[:, :, :3]
                img = Image.fromarray(arr.astype("uint8") if arr.max() <= 255 else (arr / 257.0).clip(0, 255).astype("uint8"), mode="RGB")
        else:
            img = Image.open(path).convert("RGB")
        max_edge = max(64, int(args.max_edge or 2400))
        img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, format="JPEG", quality=90)
        print(json.dumps({"previewPath": str(out), "width": img.width, "height": img.height}, separators=(",", ":")))
        return 0
    except Exception as exc:
        _log(f"export preview FAILED: {exc}\n{traceback.format_exc()}")
        return _preview_error(exc)


def main():
    if "--self-test" in sys.argv[1:]:
        return _self_test()
    if "--export-preview" in sys.argv[1:]:
        import argparse
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--export-preview", action="store_true")
        parser.add_argument("--input")
        parser.add_argument("--output")
        parser.add_argument("--max-edge", dest="max_edge", type=int, default=2400)
        try:
            args = parser.parse_args(sys.argv[1:])
        except SystemExit:
            return _preview_error("invalid export-preview arguments")
        return _export_preview_cli(args)
    if "--dust-remove" in sys.argv[1:]:
        import argparse
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--dust-remove", action="store_true")
        parser.add_argument("--input")
        parser.add_argument("--output")
        parser.add_argument("--sensitivity", type=int, default=30)
        parser.add_argument("--min-area", dest="min_area", type=int, default=3)
        parser.add_argument("--max-size", dest="max_size", type=int, default=96)
        parser.add_argument("--dilate", type=int, default=1)
        parser.add_argument("--radius", type=int, default=3)
        parser.add_argument("--stripes", action="store_true",
                            help="also detect and repair vertical scanner stripes")
        parser.add_argument("--no-dust", dest="no_dust", action="store_true",
                            help="skip dust detection when only stripe repair is requested")
        parser.add_argument("--stripe-min-len", dest="stripe_min_len", type=int, default=250)
        parser.add_argument("--stripe-max-width", dest="stripe_max_width", type=int, default=8)
        parser.add_argument("--tilted-stripes", dest="tilted_stripes", action="store_true",
                            help="also detect and repair tilted/coloured scanner stripes")
        parser.add_argument("--lama-lines", dest="lama_lines", action="store_true",
                            help="repair content-crossing lines with the optional LaMa component")
        parser.add_argument("--lama-chunk", dest="lama_chunk", type=int, default=1024)
        parser.add_argument("--tilted-min-dev", dest="tilted_min_dev", type=float, default=4.5)
        parser.add_argument("--tilted-min-span-ratio", dest="tilted_min_span_ratio",
                            type=float, default=0.15)
        parser.add_argument("--tilted-max-width", dest="tilted_max_width",
                            type=int, default=40)
        parser.add_argument("--tilted-max-step", dest="tilted_max_step",
                            type=float, default=25.0)
        parser.add_argument("--tilted-min-strength", dest="tilted_min_strength",
                            type=float, default=7.5)
        parser.add_argument("--tilted-step-level", dest="tilted_step_level",
                            type=float, default=12.0)
        parser.add_argument("--tilted-max-step-bad-ratio",
                            dest="tilted_max_step_bad_ratio",
                            type=float, default=0.4)
        parser.add_argument("--protect-ring-std", dest="protect_ring_std",
                            type=float, default=6.0,
                            help="skip spots whose surrounding ring is more textured (8-bit std)")
        parser.add_argument("--no-dark-boost", dest="dark_boost",
                            action="store_false",
                            help="disable the low-threshold pass on dark flat areas")
        parser.add_argument("--dark-threshold-scale", dest="dark_threshold_scale",
                            type=float, default=0.45,
                            help="threshold scale for dark flat areas")
        parser.add_argument("--hairs", action="store_true",
                            help="also detect and repair soft dust hairs/scratches")
        try:
            args = parser.parse_args(sys.argv[1:])
        except SystemExit:
            return _dust_error("invalid dust arguments")
        return _dust_remove_cli(args)
    if "--render-preview" in sys.argv[1:]:
        import argparse
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--render-preview", action="store_true")
        parser.add_argument("--input")
        parser.add_argument("--frames-json", dest="frames_json")
        parser.add_argument("--source-width", dest="source_width", type=int)
        parser.add_argument("--source-height", dest="source_height", type=int)
        parser.add_argument("--top-px", dest="top_px", type=float, default=0)
        parser.add_argument("--bottom-px", dest="bottom_px", type=float, default=0)
        parser.add_argument("--left-px", dest="left_px", type=float, default=0)
        parser.add_argument("--right-px", dest="right_px", type=float, default=0)
        parser.add_argument("--output")
        try:
            args = parser.parse_args(sys.argv[1:])
        except SystemExit:
            return _preview_error("invalid preview arguments")
        return _render_preview_cli(args)

    if len(sys.argv) < 2:
        result = {
            "error": "用法: python3 detect_thumb.py <thumb_path> [--frames N] [--cleanup-scale X.X] [--original <path>]"
        }
        print(json.dumps(result, separators=(",", ":")))
        sys.exit(1)

    thumb_path = sys.argv[1]
    expected_frames = 6
    cleanup_scale = 0.5
    original_path = None
    format_hint = None
    lr_width = None
    lr_height = None

    i = 2
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg == "--frames" and i + 1 < len(sys.argv):
            expected_frames = int(sys.argv[i + 1])
            i += 2
        elif arg == "--cleanup-scale" and i + 1 < len(sys.argv):
            cleanup_scale = float(sys.argv[i + 1])
            i += 2
        elif arg == "--original" and i + 1 < len(sys.argv):
            original_path = sys.argv[i + 1]
            i += 2
        elif arg == "--format" and i + 1 < len(sys.argv):
            format_hint = sys.argv[i + 1]
            i += 2
        elif arg == "--lr-width" and i + 1 < len(sys.argv):
            lr_width = int(sys.argv[i + 1])
            i += 2
        elif arg == "--lr-height" and i + 1 < len(sys.argv):
            lr_height = int(sys.argv[i + 1])
            i += 2
        else:
            i += 1

    if not Path(thumb_path).exists():
        result = {"error": f"文件不存在: {thumb_path}"}
        result.update(_taxonomy_payload("FILE_NOT_FOUND"))
        print(json.dumps(result, separators=(",", ":")))
        sys.exit(1)

    try:
        analyze_image, detector_path, detector_mtime = _load_detector()
        from negativecutter_core.formats import FILM_FORMATS

        format_ratio = (
            FILM_FORMATS[format_hint].aspect_ratio if format_hint else None
        )
        _log(f"analyze_image start: thumb={thumb_path}, frames={expected_frames}, original={original_path}")
        result = analyze_image(
            thumb_path,
            expected_frames,
            cleanup_scale,
            original_path,
            aspect_ratio=format_ratio,
            lr_width=lr_width,
            lr_height=lr_height,
            film_format=format_hint,
        )
        _log(f"analyze_image OK: frameCount={result.get('frameCount')}")
        # Inject diagnostic info so Lightroom (or CLI) can verify which code ran
        result["_diag"] = {
            "pythonExecutable": sys.executable,
            "pythonVersion": sys.version.split()[0],
            "detectorPath": detector_path,
            "detectorMtime": detector_mtime,
            "scriptDir": _script_dir,
        }
        output = json.dumps(result, separators=(",", ":"))
        print(output)
        _log(f"output length: {len(output)}")
        _log(f"output JSON: {output[:2000]}")
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        _log(f"analyze_image FAILED: {e}\n{tb}")
        result = {"error": str(e), "traceback": tb}
        result.update(_taxonomy_payload(_error_code(e)))
        diagnostics = getattr(e, "diagnostics", None)
        if isinstance(diagnostics, dict):
            result.update(diagnostics)
        print(json.dumps(result, separators=(",", ":")))
        sys.exit(1)


if __name__ == "__main__":
    try:
        status = main()
        if status:
            sys.exit(status)
    except SystemExit:
        raise
    except Exception as _e:
        tb = traceback.format_exc()
        _log(f"main FAILED: {_e}\n{tb}")
        result = {"error": f"未预期的错误: {_e}", "traceback": tb}
        result.update(_taxonomy_payload("UNEXPECTED"))
        print(json.dumps(result, separators=(",", ":")))
        sys.exit(1)
