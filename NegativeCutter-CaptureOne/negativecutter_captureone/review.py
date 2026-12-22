"""Run the shared native drag-review window for Capture One scans."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .engine import EngineError, resolve_engine_command


def resolve_review_helper(
    package_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    explicit_helper: Optional[Path] = None,
) -> List[str]:
    env = os.environ if environ is None else environ
    requested = explicit_helper or (
        Path(env["NEGATIVECUTTER_CAPTUREONE_REVIEW_HELPER"]).expanduser()
        if env.get("NEGATIVECUTTER_CAPTUREONE_REVIEW_HELPER")
        else None
    )
    candidates = []
    if requested is not None:
        candidates.append(Path(requested))
    else:
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).resolve().parent / "NegativeCutterReview")
        root = Path(package_root) if package_root is not None else Path(__file__).resolve().parents[1]
        candidates.append(root / "bin" / "NegativeCutterReview")
    for candidate in candidates:
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return [str(candidate)]
    raise EngineError(
        "拖拽复核组件不存在：请重新运行 install.sh",
        code="REVIEW_HELPER_MISSING",
    )


def _make_review_thumbnail(
    image_path: Path,
    dest_dir: Path,
    explicit_engine: Optional[Path] = None,
) -> Path:
    thumb = dest_dir / "review-thumb.jpg"
    command = resolve_engine_command(explicit_engine=explicit_engine) + [
        "--export-preview", "--input", str(image_path), "--output", str(thumb),
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EngineError("无法生成拖拽复核预览图：%s" % exc, code="REVIEW_PREVIEW_FAILED") from exc
    if completed.returncode != 0 or not thumb.is_file():
        detail = (completed.stderr or completed.stdout or "engine export-preview failed").strip()
        raise EngineError("无法生成拖拽复核预览图：%s" % detail, code="REVIEW_PREVIEW_FAILED")
    return thumb


def run_drag_review(
    image_path: Path,
    source_width: int,
    source_height: int,
    frames: Sequence[Mapping[str, Any]],
    title: str = "框位拖拽复核",
    explicit_helper: Optional[Path] = None,
    explicit_engine: Optional[Path] = None,
    allow_edit_frames: bool = False,
    allow_invert: bool = False,
    redetect: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    if not frames:
        raise EngineError("拖拽复核没有可调整的帧", code="REVIEW_EMPTY_FRAMES")
    helper = resolve_review_helper(explicit_helper=explicit_helper)
    with tempfile.TemporaryDirectory(prefix="nc-c1-review-") as tmp:
        tmp_path = Path(tmp)
        thumb = _make_review_thumbnail(Path(image_path), tmp_path, explicit_engine)
        request_path = tmp_path / "request.json"
        output_path = tmp_path / "result.json"
        payload = {
            "imagePath": str(thumb),
            "sourceWidth": int(source_width),
            "sourceHeight": int(source_height),
            "title": title,
            "frames": [dict(frame) for frame in frames],
            "allowEditFrames": bool(allow_edit_frames),
            "allowInvert": bool(allow_invert),
        }
        if redetect is not None:
            payload["redetect"] = dict(redetect)
        request_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        command = helper + ["--request", str(request_path), "--output", str(output_path)]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=3600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EngineError("拖拽复核程序异常退出：%s" % exc, code="REVIEW_RUN_FAILED") from exc
        if completed.returncode != 0 or not output_path.is_file():
            detail = (completed.stderr or completed.stdout or "no result").strip()
            raise EngineError("拖拽复核程序异常退出：%s" % detail, code="REVIEW_RUN_FAILED")
        try:
            result = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EngineError("拖拽复核返回了无效结果", code="REVIEW_INVALID_RESULT") from exc
    status = result.get("status")
    if status == "canceled":
        return {"status": "canceled", "frames": []}
    reviewed = result.get("frames")
    if status == "confirmed" and isinstance(reviewed, list) and reviewed:
        return {"status": "confirmed", "frames": reviewed}
    raise EngineError("拖拽复核结果缺少帧数据", code="REVIEW_INVALID_RESULT")
