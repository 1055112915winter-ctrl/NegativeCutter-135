"""Capture One 适配器侧的错误归类、错误日志与反馈包导出。

``TAXONOMY`` 是仓库 ``src/negativecutter_core/errors.py`` 中 registry 的镜像：
适配器安装后独立运行、不依赖仓库源码，因此在此自维护一份小表；
``tests/test_diagnostics.py`` 的契约测试保证两边一致。
"""

from __future__ import annotations

import json
import platform
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__


CATEGORY_LABELS = {
    "system": "系统不兼容",
    "software": "软件或安装不兼容",
    "security": "权限与安全策略",
    "file": "文件与照片问题",
    "host": "宿主应用问题",
    "detection": "检测未匹配",
    "unexpected": "未知异常",
}


# code -> (category, hint)，镜像 src/negativecutter_core/errors.py 的 _REGISTRY。
TAXONOMY: Dict[str, Tuple[str, str]] = {
    "UNSUPPORTED_PLATFORM": (
        "system", "当前仅支持 macOS 与 Windows x64，请在受支持的系统上运行。",
    ),
    "UNSUPPORTED_ARCHITECTURE": (
        "system", "引擎与这台 Mac 的 CPU 架构不匹配，请安装对应芯片（Intel / Apple 芯片）版本的插件。",
    ),
    "UNSUPPORTED_MACOS_VERSION": (
        "system", "macOS 版本低于引擎最低要求，请升级系统。",
    ),
    "DEPENDENCY_LOAD_FAILED": (
        "software", "引擎依赖库加载失败，请重新安装插件。",
    ),
    "ENGINE_LOAD_FAILED": (
        "software", "检测引擎启动失败，请重新安装插件；若仍失败请生成反馈包联系作者。",
    ),
    "ENGINE_NOT_STARTABLE": (
        "software", "检测引擎进程未能启动，请重新安装插件；若仍失败请生成反馈包联系作者。",
    ),
    "ENGINE_MISSING": (
        "software", "未找到检测引擎文件，插件安装不完整，请重新安装插件。",
    ),
    "ENGINE_NO_OUTPUT": (
        "software", "检测引擎没有返回结果，请重试；若反复出现请生成反馈包联系作者。",
    ),
    "INVALID_ENGINE_OUTPUT": (
        "software", "检测引擎返回了无法解析的结果，请生成反馈包联系作者。",
    ),
    "SIGNATURE_OR_GATEKEEPER_BLOCKED": (
        "security", "macOS 安全策略阻止了引擎启动。请按包内 READ-ME-FIRST.txt 解除引擎的隔离属性后重启宿主应用；仍失败请重新安装。",
    ),
    "EXECUTION_PERMISSION_DENIED": (
        "security", "检测引擎没有执行权限，请重新安装插件。",
    ),
    "QUARANTINE_BLOCKED": (
        "security", "文件带有隔离属性被系统拦截。请按包内 READ-ME-FIRST.txt 对插件目录执行一次 xattr -dr com.apple.quarantine，然后重启宿主应用；不要对整台 Mac 执行。",
    ),
    "IMAGE_DECODE_FAILED": (
        "file", "照片文件无法解码，请确认文件未损坏且为受支持的格式（DNG / TIFF / JPEG）。",
    ),
    "FILE_NOT_FOUND": (
        "file", "找不到照片文件，请确认文件未被移动或删除。",
    ),
    "THUMBNAIL_UNAVAILABLE": (
        "file", "Lightroom 无法生成该照片的预览，请在图库中重建预览后重试。",
    ),
    "CATALOG_WRITE_FAILED": (
        "host", "Lightroom 目录写入失败，请确认目录未被锁定且有写入权限。",
    ),
    "HOST_SCRIPT_REJECTED": (
        "host", "宿主应用拒绝了脚本操作，请检查宿主应用版本与 系统设置 > 隐私与安全性 中的自动化权限。",
    ),
    "PREVIEW_RUNTIME_UNAVAILABLE": (
        "host", "预览运行时不可用，请重启宿主应用后重试。",
    ),
    "NO_FRAMES_DETECTED": (
        "detection", "未检测到帧：请确认扫描件包含完整胶片条带，或调整预期帧数 / 胶片格式后重试。",
    ),
    "DETECTION_FAILED": (
        "detection", "检测未能给出安全的分帧结果。请确认扫描件包含完整胶片条带，或手动指定胶片格式和帧数后重试。",
    ),
    "LOW_CONFIDENCE": (
        "detection", "检测结果置信度低，请逐张预览确认后再应用裁剪。",
    ),
    "UNEXPECTED": (
        "unexpected", "未预期的错误，请生成反馈包并联系作者。",
    ),
}

_MAX_RECORDS = 200


def classify(code: Optional[str]) -> Tuple[str, str, str]:
    """Map an error code to (category, category_label, hint).

    未知或空码一律回退到 UNEXPECTED。
    """
    key = str(code).strip().upper() if code else "UNEXPECTED"
    category, hint = TAXONOMY.get(key, TAXONOMY["UNEXPECTED"])
    return category, CATEGORY_LABELS[category], hint


def category_label(category: Optional[str]) -> str:
    return CATEGORY_LABELS.get(category or "", CATEGORY_LABELS["unexpected"])


def _store_path() -> Path:
    """错误日志位置；测试可替换到临时目录。"""
    return (
        Path.home()
        / "Library"
        / "Logs"
        / "NegativeCutter"
        / "captureone-errors.jsonl"
    )


def record_error(
    code: Optional[str],
    message: str,
    context: Optional[Dict[str, Any]] = None,
) -> None:
    """追加一条错误记录到 JSONL 日志；任何 IO 失败都静默忽略。"""
    try:
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        category, label, hint = classify(code)
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "source": "captureone",
            "code": str(code).strip().upper() if code else "UNEXPECTED",
            "category": category,
            "categoryLabel": label,
            "hint": hint,
            "message": str(message),
            "context": context,
        }
        lines: List[str] = []
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()
        lines.append(json.dumps(record, ensure_ascii=False))
        kept = lines[-_MAX_RECORDS:]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    except Exception:
        pass  # 诊断记录绝不能影响主流程


def recent_errors(n: int = 20) -> List[Dict[str, Any]]:
    """读取最近 n 条错误记录；文件缺失或损坏时返回空列表。"""
    try:
        path = _store_path()
        if not path.is_file():
            return []
        records: List[Dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                records.append(value)
        return records[-n:]
    except Exception:
        return []


def summarize_errors(records: Sequence[Dict[str, Any]]) -> List[str]:
    """按类别聚合为 ``<label> ×<n> — 建议：<首条 hint>`` 形式的摘要行。"""
    order: List[str] = []
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        label = str(record.get("categoryLabel") or CATEGORY_LABELS["unexpected"])
        if label not in grouped:
            grouped[label] = []
            order.append(label)
        grouped[label].append(record)
    lines = []
    for label in order:
        items = grouped[label]
        hint = str(items[0].get("hint") or TAXONOMY["UNEXPECTED"][1])
        lines.append("%s ×%d — 建议：%s" % (label, len(items), hint))
    return lines


def _self_test_report() -> str:
    """运行引擎自检并返回 JSON 文本；失败时记录异常文本。"""
    try:
        from . import engine

        payload = engine.self_test()
        return json.dumps({"ok": True, "result": payload}, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps(
            {"ok": False, "error": "%s: %s" % (exc.__class__.__name__, exc)},
            ensure_ascii=False,
            indent=2,
        )


def _diagnostic_text(records: Sequence[Dict[str, Any]]) -> str:
    summary = summarize_errors(records)
    lines = [
        "NegativeCutter Capture One 适配器 · 诊断信息",
        "生成时间: %s" % datetime.now().isoformat(timespec="seconds"),
        "",
        "【问题描述】",
        "（请在此补充：执行了什么操作、照片的格式与帧数、问题何时开始出现）",
        "",
        "【环境】",
        "适配器版本: %s" % __version__,
        "Python: %s" % sys.version.split()[0],
        "platform: %s" % platform.platform(),
        "macOS 版本: %s" % (platform.mac_ver()[0] or "未知"),
        "设备架构: %s" % platform.machine(),
        "",
        "【错误归类】",
    ]
    if summary:
        lines.extend(summary)
    else:
        lines.append("（暂无错误记录）")
    lines.extend(
        [
            "",
            "【联系方式】",
            "小红书：李冬天 SimplyWinter",
            "",
        ]
    )
    return "\n".join(lines)


def build_feedback_bundle(dest_dir: Optional[Path] = None) -> Path:
    """在桌面（或指定目录）生成反馈 zip，返回 zip 路径。"""
    dest = Path(dest_dir).expanduser() if dest_dir is not None else Path.home() / "Desktop"
    dest.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle = dest / ("NegativeCutter_C1_反馈_%s.zip" % timestamp)

    records = recent_errors(50)
    try:
        store = _store_path()
        errors_text = store.read_text(encoding="utf-8") if store.is_file() else ""
    except Exception:
        errors_text = ""

    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostic.txt", _diagnostic_text(records))
        zf.writestr("errors.jsonl", errors_text)
        zf.writestr("engine-self-test.json", _self_test_report())
    return bundle
