#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""instant_dust_remover.py — 扫描件尘点一键清除（开发工具）

注意: 产品路径已迁入核心模块 src/negativecutter_core/dust.py（APP 尘点预览 +
导出修补、打包引擎 detect_thumb.py --dust-remove 共用，仅 TELEA）。
本脚本保留用于 LaMa 修补对比实验和灵敏度调参；检出/TELEA 语义与核心一致。

用法:
    python instant_dust_remover.py 银快扫描图.tif 输出.tif --sensitivity 15 --mask-out 尘点图.png

原理:
    分块(默认 2048px)做形态学顶帽/底帽运算, 找比周围更亮/更暗的小孤立斑点,
    按连通域尺寸筛选(太小的噪点、太大的真实内容都丢掉), 再用 inpaint 修补。
    支持 8bit/16bit、彩色/灰度, 逐块写出, 可控内存。

参数:
    --sensitivity  1-100, 越大去得越狠(阈值越低), 默认 20; 15 比较保守
    --mask-out     输出尘点掩膜预览图(白点=被判定为灰尘的位置)
    --lama         装了 simple-lama-inpainting 时用 LaMa 修补(更自然但很慢)
    --no-inpaint   只出 mask, 不改图
    --max-size     单个尘点最大边长(px), 用来挡掉真实内容和长条划痕
"""

import argparse
import math
import os
import sys
import time

import cv2
import numpy as np

cv2.setNumThreads(max(1, (os.cpu_count() or 4)))


# ---------------------------------------------------------------- io helpers
def imread_any(path):
    data = np.fromfile(path, dtype=np.uint8)
    if data.size == 0:
        sys.exit(f"读不到文件: {path}")
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        sys.exit(f"无法解码图片: {path}")
    return img


def to_bgr8(img):
    """统一成 8bit BGR 用于检测, 返回 (bgr8, was_gray)"""
    if img.dtype == np.uint8:
        a = img
    elif img.dtype == np.uint16:
        a = (img >> 8).astype(np.uint8)
    else:
        a = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)

    if a.ndim == 2:
        return cv2.cvtColor(a, cv2.COLOR_GRAY2BGR), True
    if a.shape[2] == 4:
        return cv2.cvtColor(a, cv2.COLOR_BGRA2BGR), False
    return a, False


def write_image(path, arr):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".tif", ".tiff"):
        import tifffile

        if arr.ndim == 3 and arr.shape[2] == 1:
            arr = arr[:, :, 0]
        if arr.ndim == 3 and arr.shape[2] == 3:
            # 内存里是 OpenCV 的 BGR, TIFF 的 photometric=rgb 要求 RGB
            arr = np.ascontiguousarray(arr[:, :, ::-1])
        tifffile.imwrite(
            path,
            arr,
            photometric="rgb" if arr.ndim == 3 and arr.shape[2] == 3 else "minisblack",
            compression="zlib",
            bigtiff=arr.nbytes > 3_500_000_000,
        )
        return
    ok, buf = cv2.imencode(ext or ".png", arr)
    if not ok:
        sys.exit(f"无法写出: {path}")
    buf.tofile(path)


# ------------------------------------------------------------------ detection
def sensitivity_to_threshold(sens):
    sens = float(min(100, max(1, sens)))
    return max(4.0, 6.0 + (100.0 - sens) * 0.25)


def detect_mask(bgr8, thr):
    """返回 0/1 uint8 掩膜; 多尺度顶帽+底帽, 兼顾灰度和彩色尘点"""
    gray = cv2.cvtColor(bgr8, cv2.COLOR_BGR2GRAY)
    mask = np.zeros(gray.shape, np.uint8)

    for k, t in ((5, thr * 1.5), (9, thr), (17, thr * 0.8)):
        ker = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
        top = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, ker)
        bot = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, ker)
        hot = (top > t).astype(np.uint8) | (bot > t).astype(np.uint8)
        mask |= hot

    # 偏色尘点: 单通道响应取最大, 阈值统一
    ker = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    peak = np.zeros(gray.shape, np.uint16)
    for c in range(3):
        ch = bgr8[:, :, c]
        np.maximum(
            peak,
            cv2.max(
                cv2.morphologyEx(ch, cv2.MORPH_TOPHAT, ker),
                cv2.morphologyEx(ch, cv2.MORPH_BLACKHAT, ker),
            ),
            out=peak,
        )
    mask |= (peak > thr).astype(np.uint8)
    return mask


def filter_mask(mask, min_area, max_bbox):
    """按连通域面积与包围盒剔除噪点和真实内容"""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return None
    keep = np.zeros(n, bool)
    for i in range(1, n):
        w, h, area = stats[i, 2], stats[i, 3], stats[i, 4]
        if area < min_area or w > max_bbox or h > max_bbox:
            continue
        keep[i] = True
    if not keep.any():
        return None
    return keep[lab]


def load_lama():
    """加载 simple-lama-inpainting 的 TorchScript 模型, 优先 MPS"""
    import torch
    from simple_lama_inpainting.models.model import LAMA_MODEL_URL
    from simple_lama_inpainting.utils import download_model

    path = download_model(LAMA_MODEL_URL)
    net = torch.jit.load(path, map_location="cpu")
    net.eval()
    dev = torch.device("mps") if torch.backends.mps.is_available() else torch.device("cpu")
    print(f"LaMa 已加载, 设备 {dev.type}", flush=True)
    return {"net": net.to(dev), "dev": dev}


def lama_fill(img_bgr, mask_u8, lama):
    """对一张局部图做 LaMa 修补, 返回 BGR; MPS 不可用时自动回退 CPU"""
    import torch
    from simple_lama_inpainting.utils import prepare_img_and_mask

    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    mask = np.where(mask_u8 > 0, 255, 0).astype(np.uint8)
    for attempt in (0, 1):
        try:
            image, m = prepare_img_and_mask(rgb, mask, lama["dev"])
            with torch.inference_mode():
                out = lama["net"](image, m)
            arr = out[0].permute(1, 2, 0).detach().cpu().numpy()
            arr = np.clip(arr * 255, 0, 255).astype(np.uint8)
            return cv2.cvtColor(arr[: img_bgr.shape[0], : img_bgr.shape[1]], cv2.COLOR_RGB2BGR)
        except Exception as e:
            if attempt or lama["dev"].type == "cpu":
                raise
            print(f"MPS 推理失败, 回退 CPU: {str(e)[:120]}", flush=True)
            lama["net"] = lama["net"].to("cpu")
            lama["dev"] = torch.device("cpu")


def solidify_mask(mask, close_px):
    """把碎成纤维状的大块掩膜闭运算 + 填洞, 让 LaMa 有整块可填的区域"""
    m = (mask > 0).astype(np.uint8)
    if close_px > 0:
        k = 2 * close_px + 1
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    # 外侧补一圈 0, 保证填充的种子一定落在背景上(掩膜碰到画幅边界时也不会翻车)
    pad = cv2.copyMakeBorder(m, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    ff = pad.copy()
    holes = np.zeros((pad.shape[0] + 2, pad.shape[1] + 2), np.uint8)
    cv2.floodFill(ff, holes, (0, 0), 1)
    filled = ((pad | (ff == 0)) * 255).astype(np.uint8)
    return filled[1:-1, 1:-1]


def lama_repair_clusters(img, mask, args, model):
    """把大块掩膜聚簇, 逐簇裁局部块交给 LaMa, 羽化贴回"""
    mask = solidify_mask(mask, args.lama_close)
    m = (mask > 0).astype(np.uint8)
    if not m.any():
        return img
    gap = max(8, args.lama_gap)
    grp = cv2.dilate(m, np.ones((2 * gap + 1,) * 2, np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(grp, 8)
    H, W = img.shape[:2]
    out = img.copy()
    for i in range(1, n):
        x, y, w, h = stats[i, :4]
        pad = max(args.lama_pad, int(max(w, h) * 0.25))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
        sub = out[y0:y1, x0:x1]
        subm = mask[y0:y1, x0:x1]
        if not subm.any():
            continue
        filled = lama_fill(sub, subm, model)
        alpha = cv2.GaussianBlur((subm > 0).astype(np.float32), (0, 0), 1.5)[:, :, None]
        out[y0:y1, x0:x1] = np.clip(filled * alpha + sub * (1.0 - alpha), 0, 255).astype(np.uint8)
    return out


def split_mask(mask_u8, args):
    """把掩膜拆成 (TELEA 用的小点, 交给 LaMa 的大块/密集簇)"""
    n, lab, stats, cent = cv2.connectedComponentsWithStats(mask_u8, 8)
    if n <= 1:
        return None, None

    big = np.zeros(n, bool)
    for i in range(1, n):
        if max(stats[i, 2], stats[i, 3]) > args.lama_min_bbox:
            big[i] = True

    # 密集小簇: 邻近的一堆小连通域合起来够大, 也交给 LaMa, 否则絮状灰尘永远清不干净
    if args.lama_cluster:
        gap = max(8, args.lama_gap)
        grp = cv2.dilate((mask_u8 > 0).astype(np.uint8), np.ones((2 * gap + 1,) * 2, np.uint8))
        ncl, clab, cst, _ = cv2.connectedComponentsWithStats(grp, 8)
        members = {}
        h, w = grp.shape[:2]
        for i in range(1, n):
            cx = int(np.clip(round(cent[i][0]), 0, w - 1))
            cy = int(np.clip(round(cent[i][1]), 0, h - 1))
            cid = int(clab[cy, cx])
            if cid > 0:
                members.setdefault(cid, []).append(i)
        for cid, ids in members.items():
            if (max(cst[cid, 2], cst[cid, 3]) >= args.lama_cluster_bbox
                    and len(ids) >= args.lama_cluster_min):
                big[ids] = True

    if not big.any():
        return mask_u8, None
    sel = big[lab]
    telea = np.where(sel, 0, mask_u8).astype(np.uint8)
    lama_mask = np.where(sel, mask_u8, 0).astype(np.uint8)
    return (telea if telea.any() else None), lama_mask


def repair_patch(patch_bgr, mask_u8, args, model):
    """零星小点走 TELEA, 大块与密集簇走 LaMa"""
    if model is None:
        return cv2.inpaint(patch_bgr, mask_u8, args.radius, cv2.INPAINT_TELEA)

    telea_mask, lama_mask = split_mask(mask_u8, args)
    out = patch_bgr
    if telea_mask is not None:
        out = cv2.inpaint(out, telea_mask, args.radius, cv2.INPAINT_TELEA)
    if lama_mask is not None:
        out = lama_repair_clusters(out, lama_mask, args, model)
    return out


# ---------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="扫描件尘点快速清除")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("-s", "--sensitivity", type=int, default=20,
                    help="1-100, 越大去得越狠, 默认 20")
    ap.add_argument("--mask-out", default=None, help="尘点掩膜预览图路径")
    ap.add_argument("--mask-file", default=None,
                    help="用户自绘掩膜(白=要修补), 给了就跳过自动检测, 直接按掩膜用 LaMa 填")
    ap.add_argument("--min-area", type=int, default=3, help="最小尘点面积(px), 默认 3")
    ap.add_argument("--max-size", type=int, default=40,
                    help="单个尘点最大边长(px), 默认 40")
    ap.add_argument("--dilate", type=int, default=1, help="掩膜外扩像素, 默认 1")
    ap.add_argument("--radius", type=int, default=3, help="inpaint 半径, 默认 3")
    ap.add_argument("--tile", type=int, default=2048, help="分块边长, 默认 2048")
    ap.add_argument("--lama", action="store_true", help="大块灰尘用 LaMa 修补(需安装 simple-lama-inpainting)")
    ap.add_argument("--lama-min-bbox", type=int, default=30,
                    help="包围盒超过该边长(px)的连通域交给 LaMa, 其余走 TELEA, 默认 30")
    ap.add_argument("--lama-gap", type=int, default=24, help="LaMa 聚簇间距, 默认 24")
    ap.add_argument("--lama-pad", type=int, default=96, help="LaMa 局部块外扩像素, 默认 96")
    ap.add_argument("--lama-close", type=int, default=12,
                    help="大块掩膜闭运算半径(px), 用来把絮状灰尘连成整块, 默认 12")
    ap.add_argument("--lama-cluster", type=int, default=1,
                    help="1=把密集小尘点聚簇后也交给 LaMa(治絮状灰尘), 0=关闭")
    ap.add_argument("--lama-cluster-bbox", type=int, default=80,
                    help="聚簇后包围盒达到该边长才交给 LaMa, 默认 80")
    ap.add_argument("--lama-cluster-min", type=int, default=6,
                    help="聚簇内至少多少个连通域才算密集簇, 默认 6")
    ap.add_argument("--stripes", action="store_true",
                        help="先走核心模块的竖条纹检测+水平插值修补(爱普生灰尘竖线), 再做尘点流程")
    ap.add_argument("--no-inpaint", action="store_true", help="只生成掩膜, 不改图")
    ap.add_argument("--preview", default=None, help="另存一张缩小后的成片预览")
    args = ap.parse_args()

    t_start = time.time()
    img = imread_any(args.input)

    if args.stripes:
        # 竖条纹会污染尘点检测的邻域统计, 必须先修掉; 检出/修补复用核心模块
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
        from negativecutter_core import dust as core_dust

        sres = core_dust.detect_stripes(img, sensitivity=args.sensitivity)
        if sres.bands:
            core_dust.repair_stripes(img, sres.mask)
        print(f"竖条纹: {len(sres.bands)} 条, {int(sres.mask.sum())} px 已修补", flush=True)

    bgr8, was_gray = to_bgr8(img)
    H, W = bgr8.shape[:2]
    thr = sensitivity_to_threshold(args.sensitivity)
    print(f"图像 {W}x{H} ({img.dtype}, {img.shape[2] if img.ndim == 3 else 1}ch), "
          f"sensitivity={args.sensitivity} -> 阈值 {thr:.1f}", flush=True)

    lama = None
    if args.lama:
        lama = load_lama()

    user_mask = None
    if args.mask_file:
        user_mask = cv2.imdecode(np.fromfile(args.mask_file, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if user_mask is None:
            sys.exit(f"读不到掩膜: {args.mask_file}")
        if user_mask.shape[:2] != (H, W):
            user_mask = cv2.resize(user_mask, (W, H), interpolation=cv2.INTER_NEAREST)
        user_mask = (user_mask > 127).astype(np.uint8)
        print(f"使用自绘掩膜: {int(user_mask.sum())} px", flush=True)

    ts = max(256, args.tile)
    margin = 64
    # 输出用 memmap, 逐块落盘, 峰值内存只跟块大小有关
    out = None
    tmp_path = None
    if not args.no_inpaint:
        tmp_path = args.output + ".tmp"
        out = np.memmap(tmp_path, dtype=img.dtype, mode="w+", shape=img.shape)

    scale = max(1, math.ceil(max(H, W) / 2400))
    mask_small = np.zeros((math.ceil(H / scale), math.ceil(W / scale)), np.uint8)

    spots = 0
    masked_px = 0
    tiles = 0
    t_report = time.time()

    for y0 in range(0, H, ts):
        y1 = min(H, y0 + ts)
        for x0 in range(0, W, ts):
            x1 = min(W, x0 + ts)
            py0, py1 = max(0, y0 - margin), min(H, y1 + margin)
            px0, px1 = max(0, x0 - margin), min(W, x1 + margin)

            patch8 = bgr8[py0:py1, px0:px1]
            if user_mask is not None:
                pmask = user_mask[py0:py1, px0:px1].copy()
                if not pmask.any():
                    pmask = None
            else:
                pmask = detect_mask(patch8, thr)
                pmask = filter_mask(pmask, args.min_area, args.max_size)

            inner_slice = (slice(y0 - py0, y1 - py0), slice(x0 - px0, x1 - px0))
            if pmask is None:
                if out is not None:
                    out[y0:y1, x0:x1] = img[y0:y1, x0:x1]
                tiles += 1
                continue

            if args.dilate > 0:
                pmask = cv2.dilate(pmask.astype(np.uint8),
                                   np.ones((2 * args.dilate + 1,) * 2, np.uint8))

            n_spots = cv2.connectedComponentsWithStats(
                pmask[inner_slice], 8)[0] - 1
            spots += max(0, n_spots)
            masked_px += int(pmask[inner_slice].sum())

            # mask 预览(缩小)
            m_in = pmask[inner_slice]
            sy0, sx0 = y0 // scale, x0 // scale
            sy1 = max(sy0 + 1, math.ceil(y1 / scale))
            sx1 = max(sx0 + 1, math.ceil(x1 / scale))
            small = cv2.resize(m_in, (sx1 - sx0, sy1 - sy0), interpolation=cv2.INTER_AREA)
            mask_small[sy0:sy1, sx0:sx1] |= (small > 0.05).astype(np.uint8) * 255

            if out is not None:
                src_patch = img[py0:py1, px0:px1]
                if img.dtype != np.uint8 or (img.ndim == 3 and img.shape[2] == 4):
                    src8 = to_bgr8(src_patch)[0]
                else:
                    src8 = src_patch if src_patch.ndim == 3 else cv2.cvtColor(src_patch, cv2.COLOR_GRAY2BGR)

                fixed8 = repair_patch(src8, pmask, args, lama)

                if img.dtype == np.uint8:
                    fixed = cv2.cvtColor(fixed8, cv2.COLOR_BGR2GRAY) if was_gray else fixed8
                    if img.ndim == 3 and img.shape[2] == 4:
                        fixed = cv2.cvtColor(fixed8, cv2.COLOR_BGR2BGRA)
                        fixed[:, :, 3] = src_patch[:, :, 3]
                    out[y0:y1, x0:x1] = fixed[inner_slice]
                else:  # 16bit 等: 只把 inpaint 的增量加回去, 保住位深
                    delta = fixed8.astype(np.int16) - src8.astype(np.int16)
                    if src_patch.ndim == 2:
                        delta = delta[:, :, 0]
                    repaired = src_patch.astype(np.int32) + delta.astype(np.int32) * (65535 // 255 if img.dtype == np.uint16 else 1)
                    fixed = np.clip(repaired, 0, np.iinfo(img.dtype).max).astype(img.dtype)
                    if img.ndim == 3 and img.shape[2] == 4:
                        fixed[:, :, 3] = src_patch[:, :, 3]
                    out[y0:y1, x0:x1] = fixed[inner_slice]

            tiles += 1
            if time.time() - t_report > 5:
                done = (y0 / H) * 100
                el = time.time() - t_start
                eta = el / max(done, 1e-6) * (100 - done) if done > 0 else 0
                print(f"  {done:5.1f}%  已处理 {tiles} 块  尘点 {spots}  "
                      f"耗时 {el:.0f}s  预计剩余 {eta:.0f}s", flush=True)
                t_report = time.time()

    if args.mask_out:
        write_image(args.mask_out, mask_small)
        print(f"掩膜: {args.mask_out} ({mask_small.shape[1]}x{mask_small.shape[0]}, 1/{scale})",
              flush=True)

    if out is not None:
        out.flush()
        del out
        t = time.time()
        print("写出图像 ...", flush=True)
        arr = np.memmap(tmp_path, dtype=img.dtype, mode="r", shape=img.shape)
        write_image(args.output, arr)
        del arr
        os.remove(tmp_path)
        print(f"输出: {args.output}  (写出 {time.time() - t:.1f}s)", flush=True)

        if args.preview:
            full = imread_any(args.output)
            p8 = to_bgr8(full)[0]
            ph = 1600
            p8 = cv2.resize(p8, (max(1, int(p8.shape[1] * ph / p8.shape[0])), ph),
                            interpolation=cv2.INTER_AREA)
            write_image(args.preview, p8)

    area_ratio = masked_px / float(H * W) * 100
    print(f"完成: 尘点 {spots} 个, 掩膜覆盖 {area_ratio:.3f}% 像素, "
          f"总耗时 {time.time() - t_start:.1f}s", flush=True)


if __name__ == "__main__":
    main()
