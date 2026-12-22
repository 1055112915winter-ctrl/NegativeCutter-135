"""Stable line protocol consumed by the Capture One AppleScript menu entry."""

from __future__ import annotations

from .geometry import CaptureOnePlan


PROTOCOL_VERSION = 1


def _clean(value: object) -> str:
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def render_tsv(plan: CaptureOnePlan) -> str:
    lines = ["NEGATIVECUTTER\t%d" % PROTOCOL_VERSION]
    lines.append(
        "SUMMARY\t%d\t%s\t%s\t%s"
        % (
            len(plan.crops),
            _clean(plan.rotation),
            _clean(plan.metadata_orientation or 0),
            _clean(plan.applied_orientation),
        )
    )
    for crop in plan.crops:
        lines.append(
            "FRAME\t%d\t%d\t%d\t%d\t%d"
            % (
                crop.index,
                crop.center_x,
                crop.center_y,
                crop.width,
                crop.height,
            )
        )
    lines.append("END")
    return "\n".join(lines)


def render_canceled() -> str:
    return "CANCELED"


def render_error(error_type: str, message: object) -> str:
    return "ERROR\t%s\t%s" % (_clean(error_type), _clean(message))
