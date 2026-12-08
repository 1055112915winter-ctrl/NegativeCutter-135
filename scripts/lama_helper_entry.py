"""Standalone LaMa helper entry for the optional NegativeCutter component.

Bundled by ``scripts/build_lama_component.sh``; ``big-lama.pt`` sits next to
the executable.  Reads a tasks JSON (patch/mask/out PNG paths) and fills each
masked line patch with LaMa.  ``--self-test`` runs one synthetic patch so the
build can reject a broken bundle before packaging.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _load():
    import torch

    model_path = _base_dir() / "big-lama.pt"
    if not model_path.is_file():
        raise SystemExit(f"缺少模型: {model_path}")
    net = torch.jit.load(str(model_path), map_location="cpu")
    net.eval()
    device = (torch.device("mps") if torch.backends.mps.is_available()
              else torch.device("cpu"))
    return net.to(device), device


def _fill(patch, mask, net, device):
    import torch
    try:
        from simple_lama_inpainting.utils import prepare_img_and_mask
    except ImportError:  # simple-lama-inpainting >= 0.1.2 layout
        from simple_lama_inpainting.utils.util import prepare_img_and_mask

    rgb = cv2.cvtColor(patch, cv2.COLOR_BGR2RGB)
    mask = np.where(mask > 0, 255, 0).astype(np.uint8)
    image, tensor_mask = prepare_img_and_mask(rgb, mask, device)
    with torch.inference_mode():
        out = net(image, tensor_mask)
    arr = out[0].permute(1, 2, 0).detach().cpu().numpy()
    arr = np.clip(arr * 255, 0, 255).astype(np.uint8)
    return cv2.cvtColor(
        arr[:patch.shape[0], :patch.shape[1]], cv2.COLOR_RGB2BGR)


def _self_test(net, device) -> int:
    patch = np.full((64, 64, 3), 120, np.uint8)
    mask = np.zeros((64, 64), np.uint8)
    mask[20:44, 30:34] = 255
    filled = _fill(patch, mask, net, device)
    if filled.shape != patch.shape:
        raise SystemExit("self-test: bad output shape")
    print(json.dumps({"ok": True, "device": device.type}))
    return 0


def main() -> int:
    net, device = _load()
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        return _self_test(net, device)
    if len(sys.argv) < 2:
        raise SystemExit("usage: lama_helper tasks.json | --self-test")
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    for task in payload["tasks"]:
        patch = cv2.imread(task["patch"], cv2.IMREAD_COLOR)
        mask = cv2.imread(task["mask"], cv2.IMREAD_GRAYSCALE)
        if patch is None or mask is None:
            raise SystemExit(f"缺少补丁/掩膜: {task}")
        filled = _fill(patch, mask, net, device)
        if not cv2.imwrite(task["out"], filled):
            raise SystemExit(f"无法写出: {task['out']}")
    print(json.dumps({"filled": len(payload["tasks"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
