"""Invoke the existing NegativeCutter JSON detector without duplicating it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import diagnostics


class EngineError(RuntimeError):
    """Raised when the bundled/shared detector cannot produce a safe result.

    ``str(err)`` 保持历史格式（"CODE: message" 或裸 message）；code / category /
    hint 仅作为结构化属性供 CLI 输出归类信息。
    """

    def __init__(
        self,
        message: str,
        code: Optional[str] = None,
        category: Optional[str] = None,
        hint: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code or "UNEXPECTED"
        self.category = category
        self.hint = hint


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
        if getattr(sys, "frozen", False):
            # Frozen bridge lives at <package>/bin/negativecutter-captureone.
            package_root = Path(sys.executable).resolve().parents[1]
        else:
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

    category, _, hint = diagnostics.classify("ENGINE_MISSING")
    diagnostics.record_error("ENGINE_MISSING", "NegativeCutter detector not found")
    raise EngineError(
        "NegativeCutter detector not found; run install.sh or set "
        "NEGATIVECUTTER_CAPTUREONE_ENGINE",
        code="ENGINE_MISSING",
        category=category,
        hint=hint,
    )


def _classification(code: str, payload: Optional[Mapping[str, Any]] = None):
    """Resolve (category, label, hint); trust the engine payload when present."""
    if payload:
        category = payload.get("category")
        hint = payload.get("hint")
        if isinstance(category, str) and isinstance(hint, str):
            return category, diagnostics.category_label(category), hint
    return diagnostics.classify(code)


def _decode_json_output(output: str) -> Dict[str, Any]:
    first_brace = output.find("{")
    if first_brace < 0:
        raise EngineError("detector returned no JSON payload", code="ENGINE_NO_OUTPUT")
    try:
        value, _ = json.JSONDecoder().raw_decode(output[first_brace:])
    except json.JSONDecodeError as exc:
        raise EngineError(
            "detector returned invalid JSON", code="INVALID_ENGINE_OUTPUT"
        ) from exc
    if not isinstance(value, dict):
        raise EngineError(
            "detector returned a non-object JSON payload", code="INVALID_ENGINE_OUTPUT"
        )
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
        code = (
            "EXECUTION_PERMISSION_DENIED"
            if isinstance(exc, PermissionError)
            else "ENGINE_LOAD_FAILED"
        )
        category, _, hint = diagnostics.classify(code)
        diagnostics.record_error(code, "unable to run detector: %s" % exc)
        raise EngineError(
            "unable to run detector: %s" % exc, code=code, category=category, hint=hint
        ) from exc
    try:
        payload = _decode_json_output(completed.stdout)
    except EngineError as decode_error:
        detail = (completed.stderr or completed.stdout or "no output").strip()
        category, _, hint = diagnostics.classify(decode_error.code)
        diagnostics.record_error(decode_error.code, "detector failed: %s" % detail)
        raise EngineError(
            "detector failed: %s" % detail,
            code=decode_error.code,
            category=category,
            hint=hint,
        ) from decode_error
    if completed.returncode != 0 or payload.get("error"):
        code = payload.get("errorCode") or "DETECTION_FAILED"
        message = payload.get("error") or completed.stderr.strip() or "unknown detector error"
        category, _, hint = _classification(code, payload)
        diagnostics.record_error(
            code, message, context={"returncode": completed.returncode}
        )
        raise EngineError(
            "%s: %s" % (code, message), code=code, category=category, hint=hint
        )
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
