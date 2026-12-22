"""Command-line bridge between Capture One AppleScript and NegativeCutter."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__, diagnostics
from .engine import EngineError, detect, self_test
from .geometry import GeometryError, build_plan
from .metadata import read_orientation
from .protocol import render_canceled, render_error, render_tsv
from .review import run_drag_review


FILM_FORMATS = ("auto", "35mm", "645", "6x6", "6x7", "6x8", "6x9")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="negativecutter-captureone")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("self-test", help="verify the detector runtime")
    check.add_argument("--engine", type=Path)

    feedback = subparsers.add_parser(
        "feedback", help="build a diagnostic feedback bundle on the Desktop"
    )
    feedback.add_argument("--dest", type=Path)

    run = subparsers.add_parser("detect", help="create a Capture One crop plan")
    run.add_argument("--image", required=True, type=Path)
    run.add_argument("--c1-width", required=True, type=int)
    run.add_argument("--c1-height", required=True, type=int)
    run.add_argument("--frames", type=int, default=0)
    run.add_argument("--cleanup-scale", type=float, default=0.5)
    run.add_argument("--format", choices=FILM_FORMATS, default="auto")
    run.add_argument("--engine", type=Path)
    run.add_argument("--protocol", choices=("tsv", "json"), default="tsv")
    run.add_argument("--review", action="store_true")
    run.add_argument("--review-helper", type=Path)
    return parser


def _json_dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "self-test":
            payload = self_test(explicit_engine=args.engine)
            print(_json_dump({"ok": True, "bridgeVersion": __version__, "engine": payload}))
            return 0

        if args.command == "feedback":
            bundle = diagnostics.build_feedback_bundle(args.dest)
            print("反馈包已生成: %s" % bundle)
            print("请将该文件发给作者。小红书：李冬天 SimplyWinter")
            return 0

        detection = detect(
            args.image,
            args.c1_width,
            args.c1_height,
            expected_frames=args.frames,
            cleanup_scale=args.cleanup_scale,
            film_format=args.format,
            explicit_engine=args.engine,
        )
        allow_review = False
        if args.review:
            review_result = run_drag_review(
                args.image,
                int(detection.get("sourceWidth") or 0),
                int(detection.get("sourceHeight") or 0),
                detection.get("frames") or [],
                title="框位拖拽复核 · %s" % args.image.name,
                explicit_helper=args.review_helper,
                explicit_engine=args.engine,
            )
            if review_result["status"] == "canceled":
                if args.protocol == "json":
                    print(_json_dump({"ok": True, "status": "canceled"}))
                else:
                    print(render_canceled())
                return 0
            detection = dict(detection, frames=review_result["frames"])
            allow_review = True
        plan = build_plan(
            detection,
            args.c1_width,
            args.c1_height,
            read_orientation(args.image),
            allow_review=allow_review,
        )
        if args.protocol == "json":
            print(_json_dump({"ok": True, **plan.as_dict()}))
        else:
            print(render_tsv(plan))
        return 0
    except (EngineError, GeometryError, OSError, ValueError) as exc:
        error_type = exc.__class__.__name__
        if getattr(args, "protocol", "json") == "tsv":
            print(render_error(error_type, exc))
        else:
            print(_json_dump({"ok": False, "errorType": error_type, "error": str(exc)}))
        print(str(exc), file=sys.stderr)
        if isinstance(exc, EngineError):
            # 面向用户的错因归类走 stderr，stdout 的 TSV/JSON 协议保持不变。
            print(
                "错因: %s [%s]" % (diagnostics.category_label(exc.category), exc.code),
                file=sys.stderr,
            )
            if exc.hint:
                print("建议: %s" % exc.hint, file=sys.stderr)
            print("可运行 negativecutter-captureone feedback 生成反馈包发给作者。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
