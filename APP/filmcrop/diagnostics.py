"""
NegativeCutter 独立 APP 诊断模块：异常归类、错误记录与反馈包导出。

- classify_exception: 把 Python 异常映射到规范 errorCode（见 src/negativecutter_core/errors.py）
- record_error / recent_errors: 本地 JSONL 错误记录（~/.negativecutter/errors.jsonl）
- collect_environment / summarize_errors: 环境与错误聚合
- export_feedback_zip: 生成发给作者的诊断包（默认桌面）

所有磁盘 IO 均为尽力而为：任何失败静默吞掉，绝不让诊断模块本身成为新的崩溃来源。
"""

from __future__ import annotations

import json
import platform
import sys
import zipfile
from datetime import datetime
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from negativecutter_core.errors import classify, category_label

_MAX_RECORDS = 200

# 消息特征 → 图像解码失败（大小写不敏感）
_DECODE_MARKERS = ("cannot identify image", "decode", "truncated", "damaged")


def _store_dir() -> Path:
    return Path.home() / ".negativecutter"


def _store_path() -> Path:
    return _store_dir() / "errors.jsonl"


def classify_exception(exc: BaseException) -> str:
    """Map a Python exception to a canonical errorCode from the registry."""
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "DEPENDENCY_LOAD_FAILED"
    if isinstance(exc, PermissionError):
        return "EXECUTION_PERMISSION_DENIED"
    if isinstance(exc, FileNotFoundError):
        return "FILE_NOT_FOUND"
    if isinstance(exc, MemoryError):
        return "UNEXPECTED"
    message = str(exc).lower()
    if any(marker in message for marker in _DECODE_MARKERS):
        return "IMAGE_DECODE_FAILED"
    return "UNEXPECTED"


def _truncate(path: Path, keep: int = _MAX_RECORDS) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > keep:
            path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def record_error(code: str, message: str, context: str | None = None) -> None:
    """Append one classified error record to the local JSONL store."""
    try:
        info = classify(code)
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "source": "app",
            "code": info.code,
            "category": info.category,
            "categoryLabel": category_label(info.category),
            "hint": info.hint,
            "message": str(message),
            "context": context,
        }
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        _truncate(path)
    except Exception:
        pass


def recent_errors(n: int = 20) -> list[dict]:
    """Read the JSONL store, newest record first."""
    try:
        path = _store_path()
        if not path.is_file():
            return []
        records = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records[::-1][:n]
    except Exception:
        return []


def _app_version() -> str | None:
    try:
        from filmcrop import __version__

        return __version__
    except Exception:
        return None


def _package_version(dist: str) -> str | None:
    try:
        from importlib.metadata import version

        return version(dist)
    except Exception:
        return None


def collect_environment() -> dict:
    return {
        "appVersion": _app_version(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "numpy": _package_version("numpy"),
        "Pillow": _package_version("Pillow"),
    }


def summarize_errors(records: list[dict]) -> list[str]:
    """Aggregate records by categoryLabel: '<label> ×<n> — 建议：<首条 hint>'."""
    summary: dict[str, dict] = {}
    order: list[str] = []
    for rec in records:
        label = rec.get("categoryLabel") or category_label(rec.get("category"))
        if label not in summary:
            summary[label] = {"n": 0, "hint": rec.get("hint") or classify(rec.get("code")).hint}
            order.append(label)
        summary[label]["n"] += 1
    return [f"{label} ×{summary[label]['n']} — 建议：{summary[label]['hint']}" for label in order]


def _build_diagnostic_text(env: dict, records: list[dict]) -> str:
    lines = [
        "【问题描述】",
        "（请在此补充你遇到的问题，可附上截图）",
        "",
        "---------- 以下信息由 APP 自动收集 ----------",
        "",
        f"应用版本: {env.get('appVersion') or '未知'}",
        f"Python: {env.get('python') or '未知'}",
        f"操作系统: {env.get('platform') or '未知'}",
        f"CPU 架构: {env.get('machine') or '未知'}",
        f"numpy: {env.get('numpy') or '未知'}",
        f"Pillow: {env.get('Pillow') or '未知'}",
        f"反馈时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "【错误归类】",
    ]
    if records:
        for line in summarize_errors(records):
            lines.append("• " + line)
        lines.append("")
        for rec in records:
            lines.append(
                f"{rec.get('ts', '-')}  [{rec.get('categoryLabel', '-')}] "
                f"{rec.get('code', '-')}"
            )
            lines.append(f"  消息: {rec.get('message', '-')}")
            if rec.get("context"):
                lines.append(f"  场景: {rec['context']}")
            lines.append(f"  建议: {rec.get('hint', '-')}")
    else:
        lines.append("（暂无错误记录）")
    lines += [
        "",
        "【附件说明】",
        "本反馈包附带 errors.jsonl（近期错误记录）与 environment.json（环境信息），",
        "是排查问题的核心依据。",
        "",
        "【联系方式】",
        "小红书：李冬天 SimplyWinter",
        "",
    ]
    return "\n".join(lines)


def export_feedback_zip(dest_dir: str | Path | None = None) -> Path:
    """Bundle diagnostic text + error records + environment into a zip."""
    if dest_dir is None:
        desktop = Path.home() / "Desktop"
        dest_dir = desktop if desktop.is_dir() else Path.home()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = dest_dir / f"NegativeCutter_APP_反馈_{timestamp}.zip"

    env = collect_environment()
    records = recent_errors(20)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostic.txt", _build_diagnostic_text(env, records))
        store = _store_path()
        if store.is_file():
            zf.write(store, "errors.jsonl")
        zf.writestr(
            "environment.json",
            json.dumps(env, ensure_ascii=False, indent=2),
        )
    return zip_path
