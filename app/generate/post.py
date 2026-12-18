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

def _anchor(alpha: np.ndarray, center_y: bool = False) -> tuple[float, float] | None:
    """Điểm neo bền: nhân vật lấy trọng tâm ngang của 60% trên (đầu, thân: ít đung đưa hơn gấu váy) và đáy chân;
    vật phẩm (center_y=True) lấy trọng tâm cả ngang lẫn dọc để khi xoay/phát sáng không bị dời tâm."""
    ys, xs = np.nonzero(alpha >= 128)
    if len(xs) < 20:
        return None
    if center_y:
        return float(xs.mean()), float(ys.mean())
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


def write_result(d: Path, frames: list[str], imgs: list[Image.Image], gif_scale: int = 1) -> tuple[int, int]:
    """Ghi lại fNN.png, sheet.png (một hàng), sheet.json, preview.gif từ danh sách ảnh cùng cỡ."""
    for f, im in zip(frames, imgs):
        im.save(d / f)
    w, h = imgs[0].size
    sheet = Image.new("RGBA", (w * len(imgs), h), (0, 0, 0, 0))
    for i, im in enumerate(imgs):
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
    write_gif(d / "preview.gif", imgs, dur, gif_scale)
    return w, h


def stabilize_frames(imgs: list[Image.Image], loop: bool, *,
                     center_y: bool = False) -> tuple[list[Image.Image], list[tuple[int, int]]]:
    anchors = [_anchor(np.asarray(im)[..., 3], center_y=center_y) for im in imgs]
    offs = drift_offsets(anchors, loop)
    pad = max(max(abs(x), abs(y)) for x, y in offs)
    if pad == 0:
        return imgs, offs
    return [_shift(im, dx, dy, pad) for im, (dx, dy) in zip(imgs, offs)], offs


def stabilize_result(d: Path, frames: list[str], loop: bool, gif_scale: int = 1, *,
                     center_y: bool = False) -> dict | None:
    """Căn lại các frame trong thư mục kết quả, ghi đè fNN.png, sheet.png, sheet.json, preview.gif.
    Trả về {'w','h','offsets'} hoặc None nếu không cần."""
    if len(frames) < 3:
        return None
    imgs = [Image.open(d / f).convert("RGBA") for f in frames]
    if len({im.size for im in imgs}) != 1:
        return None
    out, offs = stabilize_frames(imgs, loop, center_y=center_y)
    if out is imgs:
        return {"w": imgs[0].width, "h": imgs[0].height, "offsets": offs}
    w, h = write_result(d, frames, out, gif_scale)
    return {"w": w, "h": h, "offsets": offs}


def finish_hd(d: Path, frames: list[str], raws: list[str], loop: bool, long_side: int, margin: int = 8, *,
              center_y: bool = False) -> dict:
    """Bản HD: lấy lại chi tiết bị mặt nạ bỏ sót từng khung (trang sức, vải mỏng) từ ảnh thô còn nền,
    chống trôi, rồi cắt khung chung và thu về long_side. Các frame vào chưa cắt khung, cùng cỡ với ảnh thô."""
    imgs = [Image.open(d / f).convert("RGBA") for f in frames]
    if raws and len(raws) == len(frames):
        fixed = []
        for im, r in zip(imgs, raws):
            raw = np.asarray(Image.open(d / r).convert("RGB"))
            cut = np.asarray(im).copy()
            if raw.shape[:2] == cut.shape[:2]:
                recover(cut, raw, reach=25)
            fixed.append(Image.fromarray(cut, "RGBA"))
        imgs = fixed
    if len(imgs) >= 3:
        imgs, _ = stabilize_frames(imgs, loop, center_y=center_y)
    # một khung cắt chung cho cả animation (giữ vị trí tương đối giữa các frame)
    box = None
    for im in imgs:
        b = im.getchannel("A").point(lambda v: 255 if v >= 8 else 0).getbbox()
        if b:
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    if box:
        W, H = imgs[0].size
        box = (max(0, box[0] - margin), max(0, box[1] - margin), min(W, box[2] + margin), min(H, box[3] + margin))
        imgs = [im.crop(box) for im in imgs]
    scale = long_side / max(imgs[0].size) if long_side else 1
    if scale < 1:
        size = (max(1, round(imgs[0].width * scale)), max(1, round(imgs[0].height * scale)))
        imgs = [im.resize(size, Image.LANCZOS) for im in imgs]
    w, h = write_result(d, frames, imgs, 1)
    return {"w": w, "h": h}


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


def _components(mask: np.ndarray):
    """Các vùng liền nhau (4 hướng) của mask: trả về (ys, xs, chạm viền ảnh?) cho từng vùng."""
    from collections import deque
    h, w = mask.shape
    seen = np.zeros_like(mask, bool)
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        ys, xs, edge, dq = [], [], False, deque([(y0, x0)])
        seen[y0, x0] = True
        while dq:
            y, x = dq.popleft()
            ys.append(y)
            xs.append(x)
            if y in (0, h - 1) or x in (0, w - 1):
                edge = True
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < h and 0 <= xx < w and mask[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    dq.append((yy, xx))
        yield np.array(ys), np.array(xs), edge


def _dilate(mask: np.ndarray, r: int) -> np.ndarray:
    out = mask.copy()
    for _ in range(r):
        m = out.copy()
        m[1:] |= out[:-1]
        m[:-1] |= out[1:]
        m[:, 1:] |= out[:, :-1]
        m[:, :-1] |= out[:, 1:]
        out = m
    return out


def recover(cut: np.ndarray, raw: np.ndarray, tol: float = 0.12, reach: int = 1) -> int:
    """Sửa tại chỗ ảnh RGBA `cut`: lấy lại từ ảnh thô `raw` (còn nền một màu) các vùng khác hẳn màu nền,
    không thông ra viền ảnh và nằm trong `reach` điểm ảnh quanh nhân vật (reach > 1: cả chi tiết rời như
    trang sức lủng lẳng). Trả về số điểm ảnh lấy lại."""
    border = np.concatenate([raw[0], raw[-1], raw[:, 0], raw[:, -1]])
    bg = np.median(border, axis=0)
    lab, bgl = _oklab(raw), _oklab(bg)
    far = np.sqrt(((lab - bgl) ** 2).sum(-1)) > tol
    # bóng đổ dưới chân: cùng sắc màu với nền nhưng tối hơn, không lấy lại
    bc = np.hypot(bgl[1], bgl[2])
    if bc > 0.03:
        cos = (lab[..., 1] * bgl[1] + lab[..., 2] * bgl[2]) / (np.hypot(lab[..., 1], lab[..., 2]) * bc + 1e-6)
        far &= ~((cos > 0.9) & (lab[..., 0] < bgl[0] - 0.03))
    fg = cut[..., 3] >= 128
    if not fg.any():
        return 0
    near_fg = _dilate(fg, max(1, reach))
    added = np.zeros_like(fg)
    for ys, xs, edge in _components(far & ~fg):
        if edge or len(ys) < 3 or not near_fg[ys, xs].any():
            continue
        cut[ys, xs, :3] = raw[ys, xs]
        cut[ys, xs, 3] = 255
        added[ys, xs] = True
    if added.any() and bg[1] > max(bg[0], bg[2]) + 40:
        # nền xanh lá: bỏ ám xanh ở mép phần vừa lấy lại
        rim = added & _dilate(cut[..., 3] < 128, 2)
        rgb = cut[..., :3].astype(np.int16)
        g = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))
        cut[..., 1] = np.where(rim, g, rgb[..., 1]).astype(np.uint8)
    return int(added.sum())


def merge_pose(cut_path: Path, raw_path: Path, tol: float = 0.12) -> int:
    """Lấy lại phần nhân vật mà mặt nạ BiRefNet bỏ sót (váy trắng, vải mỏng...) cho ảnh tư thế."""
    cut = np.asarray(Image.open(cut_path).convert("RGBA")).copy()
    raw = np.asarray(Image.open(raw_path).convert("RGB"))
    if raw.shape[:2] != cut.shape[:2]:
        return 0
    added = recover(cut, raw, tol, reach=6)
    if added:
        Image.fromarray(cut, "RGBA").save(cut_path)
    return added


def trim_resize(path: Path, long_side: int = 768, margin: int = 8) -> None:
    im = Image.open(path).convert("RGBA")
    box = im.getchannel("A").point(lambda v: 255 if v >= 8 else 0).getbbox()
    if not box:
        return
    l, t, r, b = box
    im = im.crop((max(0, l - margin), max(0, t - margin), min(im.width, r + margin), min(im.height, b + margin)))
    scale = long_side / max(im.size)
    if scale < 1:
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    im.save(path)


def fill_small_holes(path: Path, max_frac: float = 0.004) -> int:
    """Lấp các lỗ nhỏ bị khoét trong lòng nhân vật (vd. tròng trắng mắt) của ảnh tĩnh.
    Chỉ lấp vùng trong suốt không thông ra viền ảnh và nhỏ hơn max_frac diện tích nhân vật,
    nên khe hở thật (giữa tay và thân) vẫn giữ. Trả về số điểm ảnh đã lấp."""
    a = np.asarray(Image.open(path).convert("RGBA")).copy()
    clear = a[..., 3] < 128
    area = int((~clear).sum())
    if area == 0:
        return 0
    limit = max(4, int(area * max_frac))
    filled = 0
    for ys, xs, edge in _components(clear):
        if not edge and len(ys) <= limit:
            a[ys, xs, 3] = 255
            filled += len(ys)
    if filled:
        Image.fromarray(a, "RGBA").save(path)
    return filled


def set_fps(d: Path, frames: list[str], fps: float, gif_scale: int = 1) -> None:
    """Đặt lại thời lượng mỗi frame trong sheet.json và preview.gif."""
    dur = int(round(1000 / fps))
    meta_p = d / "sheet.json"
    if meta_p.is_file():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        for fr in meta.get("frames", {}).values():
            fr["duration"] = dur
        meta_p.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    imgs = [Image.open(d / f).convert("RGBA") for f in frames]
    if imgs:
        write_gif(d / "preview.gif", imgs, dur, gif_scale)


def rebuild_result(d: Path, imgs: list[Image.Image], fps: float, gif_scale: int = 1) -> tuple[list[str], int, int]:
    """Ghi lại toàn bộ fNN.png, sheet.png, sheet.json và preview.gif từ danh sách ảnh mới và FPS mới."""
    if not imgs:
        raise ValueError("Animation phải còn ít nhất 1 frame")
    import re
    for f in list(d.iterdir()):
        if f.is_file() and re.fullmatch(r"f\d{2,3}\.png", f.name):
            f.unlink()
    names: list[str] = []
    for i, im in enumerate(imgs):
        name = f"f{i:02d}.png"
        im.save(d / name)
        names.append(name)
    w, h = imgs[0].size
    sheet = Image.new("RGBA", (w * len(imgs), h), (0, 0, 0, 0))
    for i, im in enumerate(imgs):
        sheet.paste(im, (i * w, 0))
    sheet.save(d / "sheet.png")
    dur = max(10, int(round(1000 / fps)))
    meta = {
        "frames": {
            f"frame_{i:02d}.png": {
                "frame": {"x": i * w, "y": 0, "w": w, "h": h},
                "rotated": False,
                "trimmed": False,
                "spriteSourceSize": {"x": 0, "y": 0, "w": w, "h": h},
                "sourceSize": {"w": w, "h": h},
                "duration": dur,
            }
            for i in range(len(imgs))
        },
        "meta": {
            "app": "Sprite Studio",
            "image": "sheet.png",
            "format": "RGBA8888",
            "size": {"w": sheet.width, "h": sheet.height},
            "scale": "1",
        },
    }
    (d / "sheet.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    write_gif(d / "preview.gif", imgs, dur, gif_scale)
    return names, w, h

