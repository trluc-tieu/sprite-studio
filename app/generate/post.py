"""Xử lý sau khi ComfyUI tạo xong: chọn màu nền tách nhân vật, và chống rung khung hình.

- pick_backdrop: chọn màu nền (xám / xanh lá / trắng) khác xa màu nhân vật nhất, để bước xoá nền không ăn nhầm
  vào trang phục (vd. váy trắng, vải mỏng có bóng xám).
- stabilize_result: căn các frame theo xu hướng trôi chậm của cả clip thay vì căn từng frame theo gấu váy/chân.
  Căn từng frame làm nhân vật giật qua lại khi tà áo, tay áo đung đưa.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

# màu nền SpriteKiln hỗ trợ ở mọi node (SK_ToCanvas, SK_HDCanvas, SK_AnimationPreset)
BACKDROPS = {"gray": (128, 128, 128), "green": (0, 177, 64), "white": (255, 255, 255)}


def _oklab(rgb: np.ndarray) -> np.ndarray:
    c = np.asarray(rgb, np.float32) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    l = 0.4122214708 * c[..., 0] + 0.5363325363 * c[..., 1] + 0.0514459929 * c[..., 2]
    m = 0.2119034982 * c[..., 0] + 0.6806995451 * c[..., 1] + 0.1073969566 * c[..., 2]
    s = 0.0883024619 * c[..., 0] + 0.2817188376 * c[..., 1] + 0.6299787005 * c[..., 2]
    l, m, s = np.cbrt(l), np.cbrt(m), np.cbrt(s)
    return np.stack([0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
                     1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
                     0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s], -1)


def _foreground_pixels(path: Path) -> np.ndarray:
    im = Image.open(path).convert("RGBA")
    im.thumbnail((256, 256))
    a = np.asarray(im)
    rgb, alpha = a[..., :3], a[..., 3]
    if (alpha < 128).mean() > 0.02:          # ảnh đã tách nền
        return rgb[alpha >= 128]
    # ảnh còn nền: bỏ các điểm giống màu viền ảnh
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    bg = np.median(border, axis=0)
    d = np.sqrt(((_oklab(rgb) - _oklab(bg)) ** 2).sum(-1))
    return rgb[d > 0.1]


def pick_backdrop(path: Path, near: float = 0.12) -> str:
    """Trả về tên màu nền ít trùng màu nhân vật nhất. Ưu tiên xám (mặc định của SpriteKiln) nếu ít trùng."""
    px = _foreground_pixels(path)
    if len(px) < 50:
        return "gray"
    lab = _oklab(px)
    share = {}
    for name, col in BACKDROPS.items():
        d = np.sqrt(((lab - _oklab(np.array(col))) ** 2).sum(-1))
        share[name] = float((d <= near).mean())
    if share["gray"] <= 0.01:
        return "gray"
    return min(("green", "gray", "white"), key=lambda k: share[k])


# ---------------------------------------------------------------- chống rung

def _anchor(alpha: np.ndarray) -> tuple[float, float] | None:
    """Điểm neo bền: trọng tâm theo chiều ngang của 60% trên của hình (đầu, thân: ít đung đưa hơn gấu váy),
    và đáy hình (chân) theo chiều dọc."""
    ys, xs = np.nonzero(alpha >= 128)
    if len(xs) < 20:
        return None
    top, bottom = ys.min(), ys.max()
    upper = ys <= top + 0.6 * (bottom - top)
    return float(xs[upper].mean()), float(np.percentile(ys, 99.5))


def drift_offsets(anchors: list[tuple[float, float] | None], loop: bool) -> list[tuple[int, int]]:
    """Độ dời cho từng frame để bỏ phần trôi chậm (camera của mô hình video), giữ nguyên chuyển động thật.
    Lấy xu hướng là đường thẳng nối đầu và cuối clip (trung vị vài frame), nên không thêm rung từng frame."""
    n = len(anchors)
    pts = [p for p in anchors if p is not None]
    if n < 3 or len(pts) < 3:
        return [(0, 0)] * n
    arr = np.array([p if p is not None else (np.nan, np.nan) for p in anchors], np.float64)
    k = max(1, min(3, n // 4))
    start = np.nanmedian(arr[:k], axis=0)
    end = np.nanmedian(arr[-k:], axis=0)
    slope = (end - start) / (n - 1)
    if not loop:
        slope[1] = 0.0          # hành động một lần (nhảy, ngồi, gục...): chỉ bỏ trôi ngang, giữ độ cao thật
    out = []
    for i in range(n):
        trend = start + slope * i
        dx = int(round(start[0] - trend[0]))
        dy = int(round(start[1] - trend[1]))
        out.append((dx, dy))
    return out


def _shift(img: Image.Image, dx: int, dy: int, pad: int) -> Image.Image:
    w, h = img.size
    canvas = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    canvas.paste(img, (pad + dx, pad + dy))
    return canvas


def stabilize_result(d: Path, frames: list[str], loop: bool, gif_scale: int = 1) -> dict | None:
    """Căn lại các frame trong thư mục kết quả, ghi đè fNN.png, sheet.png, sheet.json, preview.gif.
    Trả về {'w','h','offsets'} hoặc None nếu không cần."""
    if len(frames) < 3:
        return None
    imgs = [Image.open(d / f).convert("RGBA") for f in frames]
    if len({im.size for im in imgs}) != 1:
        return None
    anchors = [_anchor(np.asarray(im)[..., 3]) for im in imgs]
    offs = drift_offsets(anchors, loop)
    pad = max(max(abs(x), abs(y)) for x, y in offs)
    if pad == 0:
        return {"w": imgs[0].width, "h": imgs[0].height, "offsets": offs}
    out = [_shift(im, dx, dy, pad) for im, (dx, dy) in zip(imgs, offs)]
    for f, im in zip(frames, out):
        im.save(d / f)
    w, h = out[0].size
    sheet = Image.new("RGBA", (w * len(out), h), (0, 0, 0, 0))
    for i, im in enumerate(out):
        sheet.paste(im, (i * w, 0))
    sheet.save(d / "sheet.png")
    meta_p = d / "sheet.json"
    dur = 100
    if meta_p.is_file():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        for i, fr in enumerate(meta.get("frames", {}).values()):
            fr["frame"] = {"x": i * w, "y": 0, "w": w, "h": h}
            if "spriteSourceSize" in fr:
                fr["spriteSourceSize"] = {"x": 0, "y": 0, "w": w, "h": h}
            if "sourceSize" in fr:
                fr["sourceSize"] = {"w": w, "h": h}
            dur = fr.get("duration", dur)
        meta.setdefault("meta", {})["size"] = {"w": sheet.width, "h": sheet.height}
        meta_p.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    write_gif(d / "preview.gif", out, dur, gif_scale)
    return {"w": w, "h": h, "offsets": offs}


def write_gif(path: Path, frames: list[Image.Image], duration: int, scale: int = 1) -> None:
    pal_frames = []
    for im in frames:
        if scale > 1:
            im = im.resize((im.width * scale, im.height * scale), Image.NEAREST)
        a = np.asarray(im)
        rgb = Image.fromarray(a[..., :3]).quantize(255, method=Image.Quantize.MEDIANCUT)
        p = np.asarray(rgb).copy()
        p[a[..., 3] < 128] = 255
        q = Image.fromarray(p, "P")
        pal = rgb.getpalette()[:765] + [0, 0, 0]
        q.putpalette(pal)
        pal_frames.append(q)
    pal_frames[0].save(path, save_all=True, append_images=pal_frames[1:], duration=duration, loop=0,
                       transparency=255, disposal=2)


def fill_small_holes(path: Path, max_frac: float = 0.004) -> int:
    """Lấp các lỗ nhỏ bị khoét trong lòng nhân vật (vd. tròng trắng mắt) của ảnh tĩnh.
    Chỉ lấp vùng trong suốt không thông ra viền ảnh và nhỏ hơn max_frac diện tích nhân vật,
    nên khe hở thật (giữa tay và thân) vẫn giữ. Trả về số điểm ảnh đã lấp."""
    from collections import deque
    im = Image.open(path).convert("RGBA")
    a = np.asarray(im).copy()
    clear = a[..., 3] < 128
    h, w = clear.shape
    area = int((~clear).sum())
    if area == 0:
        return 0
    limit = max(4, int(area * max_frac))
    seen = np.zeros_like(clear)
    filled = 0
    for y0, x0 in zip(*np.nonzero(clear)):
        if seen[y0, x0]:
            continue
        comp, edge, dq = [], False, deque([(y0, x0)])
        seen[y0, x0] = True
        while dq:
            y, x = dq.popleft()
            comp.append((y, x))
            if y in (0, h - 1) or x in (0, w - 1):
                edge = True
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < h and 0 <= xx < w and clear[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    dq.append((yy, xx))
        if not edge and len(comp) <= limit:
            ys, xs = zip(*comp)
            a[list(ys), list(xs), 3] = 255
            filled += len(comp)
    if filled:
        Image.fromarray(a, "RGBA").save(path)
    return filled
