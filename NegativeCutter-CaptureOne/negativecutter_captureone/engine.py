"""Invoke the existing NegativeCutter JSON detector without duplicating it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence


class EngineError(RuntimeError):
    """Raised when the bundled/shared detector cannot produce a safe result."""


def _command_for_path(path: Path) -> List[str]:
    if path.suffix.lower() == ".py":
        return [sys.executable, str(path)]
    return [str(path)]


def resolve_engine_command(
    package_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    explicit_engine: Optional[Path] = None,
) -> List[str]:
    """Resolve a source checkout engine or the installer-copied runtime."""

    if package_root is None:
        package_root = Path(__file__).resolve().parents[1]
    env = os.environ if environ is None else environ

    requested = explicit_engine or (
        Path(env["NEGATIVECUTTER_CAPTUREONE_ENGINE"]).expanduser()
        if env.get("NEGATIVECUTTER_CAPTUREONE_ENGINE")
        else None
    )
    if requested is not None:
        if not requested.is_file():
            raise EngineError("configured detector does not exist: %s" % requested)
        return _command_for_path(requested)

    # Development checkout: run current source so adapter tests cannot silently
    # exercise an older tracked PyInstaller runtime.
    source_entry = package_root.parent / "NegativeCutter-135.lrplugin" / "detect_thumb.py"
    if source_entry.is_file():
        return _command_for_path(source_entry)

    # Installed layout produced by install.sh.
    bundled_entry = package_root / "engine" / "NegativeCutter"
    if bundled_entry.is_file():
        return [str(bundled_entry)]

    raise EngineError(
        "NegativeCutter detector not found; run install.sh or set "
        "NEGATIVECUTTER_CAPTUREONE_ENGINE"
    )


def _decode_json_output(output: str) -> Dict[str, Any]:
    first_brace = output.find("{")
    if first_brace < 0:
        raise EngineError("detector returned no JSON payload")
    try:
        value, _ = json.JSONDecoder().raw_decode(output[first_brace:])
    except json.JSONDecodeError as exc:
        raise EngineError("detector returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise EngineError("detector returned a non-object JSON payload")
    return value


def _run(
    command: Sequence[str],
    timeout: int,
) -> Dict[str, Any]:
    try:
        completed = subprocess.run(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EngineError("unable to run detector: %s" % exc) from exc
    try:
        payload = _decode_json_output(completed.stdout)
    except EngineError:
        detail = (completed.stderr or completed.stdout or "no output").strip()
        raise EngineError("detector failed: %s" % detail)
    if completed.returncode != 0 or payload.get("error"):
        code = payload.get("errorCode") or "DETECTION_FAILED"
        message = payload.get("error") or completed.stderr.strip() or "unknown detector error"
        raise EngineError("%s: %s" % (code, message))
    return payload


def self_test(
    package_root: Optional[Path] = None,
    explicit_engine: Optional[Path] = None,
) -> Dict[str, Any]:
    command = resolve_engine_command(package_root, explicit_engine=explicit_engine)
    return _run(command + ["--self-test"], timeout=120)


def detect(
    image_path: Path,
    capture_one_width: int,
    capture_one_height: int,
    expected_frames: int = 0,
    cleanup_scale: float = 0.5,
    film_format: str = "auto",
    package_root: Optional[Path] = None,
    explicit_engine: Optional[Path] = None,
) -> Dict[str, Any]:
    image_path = Path(image_path).expanduser().resolve()
    if not image_path.is_file():
        raise EngineError("source image does not exist: %s" % image_path)
    if expected_frames < 0:
        raise EngineError("expected frame count must be zero or greater")
    if not 0.0 <= float(cleanup_scale) <= 2.0:
        raise EngineError("cleanup scale must be between 0 and 2")

    command = resolve_engine_command(package_root, explicit_engine=explicit_engine)
    command.extend(
        [
            str(image_path),
            "--frames",
            str(expected_frames),
            "--cleanup-scale",
            str(cleanup_scale),
            "--lr-width",
            str(capture_one_width),
            "--lr-height",
            str(capture_one_height),
        ]
    )
    if film_format and film_format != "auto":
        command.extend(["--format", film_format])
    return _run(command, timeout=900)
