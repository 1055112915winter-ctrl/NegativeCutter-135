"""Canonical error taxonomy for user-visible failures.

Every failure surfaced to a user carries a stable ``errorCode``. Each code
maps to a category (system / software / security / file / host / detection /
unexpected) plus a Chinese hint naming the most effective next action, so a
report can point at the cause instead of a raw traceback.

The Lightroom plugin (ErrorCenter.lua) and the Capture One adapter
(negativecutter_captureone/diagnostics.py) keep small mirror tables of this
registry; contract tests keep all three in sync.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    category: str
    hint: str


CATEGORY_LABELS = {
    "system": "系统不兼容",
    "software": "软件或安装不兼容",
    "security": "权限与安全策略",
    "file": "文件与照片问题",
    "host": "宿主应用问题",
    "detection": "检测未匹配",
    "unexpected": "未知异常",
}


_REGISTRY = {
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

ERROR_REGISTRY = {
    code: ErrorInfo(code, category, hint)
    for code, (category, hint) in _REGISTRY.items()
}

UNEXPECTED_ERROR = ERROR_REGISTRY["UNEXPECTED"]


def classify(code: str | None) -> ErrorInfo:
    """Map an error code to its registry entry; unknown codes are unexpected."""
    if not code:
        return UNEXPECTED_ERROR
    return ERROR_REGISTRY.get(str(code).strip().upper(), UNEXPECTED_ERROR)


def category_label(category: str | None) -> str:
    return CATEGORY_LABELS.get(category or "", CATEGORY_LABELS["unexpected"])


def error_payload(code: str, message: str | None = None) -> dict:
    """Build the JSON fields adapters forward to users."""
    info = classify(code)
    payload = {
        "errorCode": info.code,
        "category": info.category,
        "categoryLabel": category_label(info.category),
        "hint": info.hint,
    }
    if message is not None:
        payload["error"] = message
    return payload
