"""
FilmCrop local HTTP API server (FastAPI).

Endpoints:
  POST /analyze   → detect frames
  POST /crop      → export cropped images
  GET  /health    → service status
"""

from pathlib import Path
import sys
from typing import Any, List, Optional

_SRC = Path(__file__).resolve().parents[2] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from negativecutter_core.formats import FILM_FORMATS, normalize_format_code

try:
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from pydantic import BaseModel
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False
    FastAPI = None  # type: ignore[misc,assignment]
    BaseModel = None  # type: ignore[misc,assignment]

# Module-level server state
_request_count: int = 0
_server_instance: Any = None

app = None
if HAS_FASTAPI:
    app = FastAPI(title="FilmCrop API", version="2.5.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost", "http://127.0.0.1"],
        allow_methods=["*"],
        allow_headers=["*"],
    )


if HAS_FASTAPI:

    class AnalyzeRequest(BaseModel):
        image_path: str
        expected_frames: int = 6
        cleanup_scale: float = 0.5
        original_path: Optional[str] = None
        aspect_ratio: Optional[float] = None
        format_hint: Optional[str] = None
        lr_width: Optional[int] = None
        lr_height: Optional[int] = None


    class CropRequest(BaseModel):
        image_path: str
        frames: list
        output_dir: str
        fmt: str = "tiff"
        quality: int = 95

else:
    AnalyzeRequest = None  # type: ignore[misc,assignment]
    CropRequest = None  # type: ignore[misc,assignment]


_FORMAT_RATIOS = {code: spec.aspect_ratio for code, spec in FILM_FORMATS.items()}


def _resolve_aspect_ratio(req: "AnalyzeRequest") -> Optional[float]:
    """Explicit aspect_ratio wins over format_hint. format_hint='auto' falls
    through to detector auto-detection (None). Default is 3/2 to keep legacy
    callers (no fields set) byte-for-byte identical."""
    if req.aspect_ratio is not None:
        return float(req.aspect_ratio)
    hint = (req.format_hint or "").strip().lower()
    if not hint:
        return 3 / 2
    if hint == "auto":
        return None
    if hint in _FORMAT_RATIOS:
        return _FORMAT_RATIOS[hint]
    return 3 / 2


def _resolve_format_code(req: "AnalyzeRequest") -> Optional[str]:
    hint = normalize_format_code(req.format_hint)
    return hint if hint in FILM_FORMATS else None


def _inc_request() -> None:
    global _request_count
    _request_count += 1


def health():
    _inc_request()
    return {"status": "ok", "service": "filmcrop"}


def analyze(req: AnalyzeRequest):
    from filmcrop.detector import analyze_image

    _inc_request()
    if not Path(req.image_path).exists():
        return {"error": f"file not found: {req.image_path}"}
    try:
        result = analyze_image(
            req.image_path,
            expected_frames=req.expected_frames,
            cleanup_scale=req.cleanup_scale,
            original_path=req.original_path,
            aspect_ratio=_resolve_aspect_ratio(req),
            lr_width=req.lr_width,
            lr_height=req.lr_height,
            film_format=_resolve_format_code(req),
        )
        return result
    except Exception as e:
        import traceback
        from negativecutter_core.errors import error_payload

        from filmcrop import diagnostics

        code = diagnostics.classify_exception(e)
        diagnostics.record_error(code, str(e), context="api:analyze")
        result = {"error": str(e), "traceback": traceback.format_exc()}
        result.update(error_payload(code))
        diagnostics_info = getattr(e, "diagnostics", None)
        if isinstance(diagnostics_info, dict):
            result.update(diagnostics_info)
        return result


def _crop_instant_frames(image_path: str, frames: list, output_dir: str,
                         fmt: str, quality: int) -> list:
    """Perspective-rectified export for instant (Instax/polaroid) frames.

    Frames carry ``corners`` (card quad) and optionally ``photoBox``; the
    per-frame ``cropTarget`` ("card" default, or "photo") selects which quad
    is warped. Mirrors crop_and_save naming: ``{stem}_frame_{NN}.{ext}``.
    """
    import numpy as np
    from PIL import Image

    from negativecutter_core.polaroid import (
        best_border_rotation,
        card_border_rotation,
        quad_output_size,
        rectify_card,
        rectify_points,
    )

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    base_name = Path(image_path).stem
    fmt_lower = fmt.lower()
    written: list = []

    with Image.open(image_path) as img:
        icc_profile = img.info.get("icc_profile")
        arr = np.array(img.convert("RGB") if img.mode not in ("RGB", "L") else img)

    for frame in frames:
        target = str(frame.get("cropTarget", "card")).strip().lower()
        quad = frame.get("photoBox") if target == "photo" else frame.get("corners")
        if not quad:
            if target == "photo":
                continue
            quad = frame.get("corners")
        if not quad:
            continue
        q = np.asarray(quad, dtype=np.float64)
        if q.shape != (4, 2):
            continue
        edges = np.linalg.norm(np.roll(q, -1, axis=0) - q, axis=1)
        w = int(round(max(edges[0], edges[2])))
        h = int(round(max(edges[1], edges[3])))
        if w < 2 or h < 2:
            continue
        crop_arr = rectify_card(arr, q, w, h)
        if frame.get("corners") and frame.get("photoBox"):
            card_quad = np.asarray(frame["corners"], dtype=np.float64)
            card_w, card_h = quad_output_size(card_quad)
            photo_in_card = rectify_points(
                frame["photoBox"], card_quad, card_w, card_h)
            if target == "card":
                probe_card = crop_arr
            else:
                probe_h = 480
                probe_w = max(2, int(round(probe_h * card_w / max(card_h, 1))))
                probe_card = rectify_card(arr, card_quad, probe_w, probe_h)
            rotation = best_border_rotation(probe_card, photo_in_card,
                                            card_h, card_w)
            if rotation:
                crop_arr = np.rot90(crop_arr, rotation)
        elif frame.get("corners"):
            rotation = card_border_rotation(crop_arr)
            if rotation:
                crop_arr = np.rot90(crop_arr, rotation)
        crop = Image.fromarray(crop_arr)
        idx = int(frame.get("index", 1))
        save_kwargs: dict = {"icc_profile": icc_profile} if icc_profile else {}
        if fmt_lower in ("jpeg", "jpg"):
            dest = out / f"{base_name}_frame_{idx:02d}.jpg"
            save_kwargs["quality"] = quality
            crop.save(dest, format="JPEG", **save_kwargs)
        elif fmt_lower == "png":
            dest = out / f"{base_name}_frame_{idx:02d}.png"
            crop.save(dest, format="PNG", **save_kwargs)
        else:
            dest = out / f"{base_name}_frame_{idx:02d}.tif"
            crop.save(dest, format="TIFF", **save_kwargs)
        written.append(str(dest))
    return written


def crop(req: CropRequest):
    from filmcrop.export import crop_and_save

    _inc_request()
    if not Path(req.image_path).exists():
        return {"error": f"file not found: {req.image_path}"}
    try:
        instant_frames = [f for f in req.frames if f.get("corners")]
        box_frames = [f for f in req.frames if not f.get("corners")]
        paths = []
        if box_frames:
            paths.extend(crop_and_save(
                req.image_path,
                box_frames,
                req.output_dir,
                fmt=req.fmt,
                quality=req.quality,
            ))
        if instant_frames:
            paths.extend(_crop_instant_frames(
                req.image_path,
                instant_frames,
                req.output_dir,
                fmt=req.fmt,
                quality=req.quality,
            ))
        return {"output_paths": paths, "count": len(paths)}
    except Exception as e:
        import traceback
        from negativecutter_core.errors import error_payload

        from filmcrop import diagnostics

        code = diagnostics.classify_exception(e)
        diagnostics.record_error(code, str(e), context="api:crop")
        result = {"error": str(e), "traceback": traceback.format_exc()}
        result.update(error_payload(code))
        return result


if app is not None:
    app.get("/health")(health)
    app.post("/analyze")(analyze)
    app.post("/crop")(crop)


def get_request_count() -> int:
    return _request_count


def get_api_address(host: str = "127.0.0.1", port: int = 8765) -> str:
    return f"http://{host}:{port}"


def has_api() -> bool:
    return HAS_FASTAPI


def run_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    global _server_instance
    if not HAS_FASTAPI:
        raise RuntimeError("FastAPI is not installed. Run: pip install fastapi uvicorn")
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    _server_instance = uvicorn.Server(config)
    _server_instance.run()


def stop_server() -> None:
    global _server_instance
    if _server_instance is not None:
        _server_instance.should_exit = True
        _server_instance = None


if __name__ == "__main__":
    run_server()
