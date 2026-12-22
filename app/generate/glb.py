"""Đọc/ghi file .glb (glTF nhị phân) và chỉnh màu texture cho sát ảnh gốc.

Texture do TRELLIS.2/Pixal3D nướng từ voxel thường nhạt và kém tương phản hơn ảnh vẽ. Ở đây so phân bố
độ sáng và độ đậm màu (YCbCr) của texture với phần nhân vật trong ảnh gốc rồi kéo texture về cho khớp.
"""
from __future__ import annotations

import io
import json
import struct

import numpy as np
from PIL import Image

MAGIC, JSON_CHUNK, BIN_CHUNK = 0x46546C67, 0x4E4F534A, 0x004E4942


def read(data: bytes) -> tuple[dict, bytes]:
    magic, version, total = struct.unpack_from("<III", data, 0)
    if magic != MAGIC or version != 2:
        raise ValueError("Không phải file .glb (glTF 2.0)")
    off, gltf, binary = 12, None, b""
    while off < min(total, len(data)):
        length, kind = struct.unpack_from("<II", data, off)
        chunk = data[off + 8: off + 8 + length]
        if kind == JSON_CHUNK:
            gltf = json.loads(chunk.decode("utf-8"))
        elif kind == BIN_CHUNK:
            binary = bytes(chunk)
        off += 8 + length
    if gltf is None:
        raise ValueError("File .glb thiếu phần JSON")
    return gltf, binary


def write(gltf: dict, binary: bytes) -> bytes:
    js = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    js += b" " * (-len(js) % 4)
    binary += b"\x00" * (-len(binary) % 4)
    out = io.BytesIO()
    total = 12 + 8 + len(js) + (8 + len(binary) if binary else 0)
    out.write(struct.pack("<III", MAGIC, 2, total))
    out.write(struct.pack("<II", len(js), JSON_CHUNK) + js)
    if binary:
        out.write(struct.pack("<II", len(binary), BIN_CHUNK) + binary)
    return out.getvalue()


def _view_bytes(gltf: dict, binary: bytes, view: int) -> bytes:
    bv = gltf["bufferViews"][view]
    start = bv.get("byteOffset", 0)
    return binary[start: start + bv["byteLength"]]


def replace_views(gltf: dict, binary: bytes, new: dict[int, bytes]) -> bytes:
    """Thay nội dung một số bufferView (độ dài có thể khác) rồi xếp lại buffer 0 cho liền mạch."""
    parts, pos = [], 0
    for i, bv in enumerate(gltf["bufferViews"]):
        if bv.get("buffer", 0) != 0:
            continue
        chunk = new.get(i, _view_bytes(gltf, binary, i))
        pad = -pos % 4
        parts.append(b"\x00" * pad)
        pos += pad
        bv["byteOffset"] = pos
        bv["byteLength"] = len(chunk)
        parts.append(chunk)
        pos += len(chunk)
    out = b"".join(parts)
    gltf["buffers"][0]["byteLength"] = len(out)
    return out


def base_color_images(gltf: dict) -> list[int]:
    """Chỉ số image dùng làm màu nền (baseColorTexture) của các vật liệu."""
    out = []
    for m in gltf.get("materials", []):
        t = (m.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
        if t is None:
            continue
        src = gltf["textures"][t["index"]].get("source")
        if src is not None and src not in out:
            out.append(src)
    return out


def _quantile_map(src: np.ndarray, ref: np.ndarray, n: int = 256) -> np.ndarray:
    """Hàm ánh xạ giá trị của src sao cho phân bố khớp ref (so khớp histogram theo phân vị)."""
    qs = np.linspace(0, 100, n)
    a = np.percentile(src, qs)
    b = np.percentile(ref, qs)
    a = np.maximum.accumulate(a + np.arange(n) * 1e-6)        # tăng dần chặt để nội suy được
    return np.interp(np.arange(256), a, b)


def match_colors(tex: Image.Image, ref: Image.Image, strength: float = 0.85) -> Image.Image:
    """Kéo độ sáng, tương phản và độ đậm màu của texture về giống phần nhìn thấy của ảnh gốc."""
    ref = ref.convert("RGBA")
    a = np.asarray(ref.getchannel("A"))
    rgb = ref.convert("RGB")
    if a.min() < 250:
        keep = a > 200
    else:   # ảnh không trong suốt: bỏ màu nền (màu ở bốn góc)
        arr = np.asarray(rgb).astype(np.int16)
        corners = np.array([arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]])
        bg = np.median(corners, axis=0)
        keep = np.abs(arr - bg).sum(-1) > 40
    ref_y = np.asarray(rgb.convert("YCbCr"))[keep]
    if len(ref_y) < 100:
        return tex
    mode = tex.mode
    alpha = tex.getchannel("A") if mode == "RGBA" else None
    t = np.asarray(tex.convert("RGB").convert("YCbCr")).copy()
    flat = t.reshape(-1, 3)
    used = flat[(flat.astype(np.int16).sum(-1) > 12)]           # bỏ vùng đen ngoài UV
    if len(used) < 100:
        return tex
    out = t.astype(np.float32)
    for ch in range(3):
        lut = _quantile_map(used[:, ch], ref_y[:, ch])
        out[..., ch] = (1 - strength) * out[..., ch] + strength * lut[t[..., ch]]
    res = Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8), "YCbCr").convert("RGB")
    if alpha is not None:
        res.putalpha(alpha)
    return res


def recolor(data: bytes, ref_png: bytes, strength: float = 0.85) -> bytes:
    """Trả về .glb mới với texture màu nền đã chỉnh theo ảnh gốc (không đổi lưới, UV, vật liệu)."""
    gltf, binary = read(data)
    ref = Image.open(io.BytesIO(ref_png))
    new = {}
    for idx in base_color_images(gltf):
        img = gltf["images"][idx]
        view = img.get("bufferView")
        if view is None:
            continue
        tex = Image.open(io.BytesIO(_view_bytes(gltf, binary, view)))
        tex.load()
        fixed = match_colors(tex.convert("RGBA") if tex.mode in ("RGBA", "LA", "P") else tex.convert("RGB"),
                             ref, strength)
        buf = io.BytesIO()
        fixed.save(buf, "PNG")
        new[view] = buf.getvalue()
        img["mimeType"] = "image/png"
    if not new:
        return data
    binary = replace_views(gltf, binary, new)
    return write(gltf, binary)


_COMPONENTS = {5126: (np.float32, 4)}
_SIZES = {"VEC3": 3, "VEC4": 4}


def _accessor_array(gltf: dict, binary: bytes, idx: int) -> tuple[np.ndarray, int, int]:
    """(mảng float32 N x k, bufferView, byteOffset trong view) của một accessor float VEC3/VEC4."""
    acc = gltf["accessors"][idx]
    if acc.get("componentType") != 5126 or acc.get("type") not in _SIZES or acc.get("sparse"):
        raise ValueError("Accessor không phải float VEC3/VEC4")
    k = _SIZES[acc["type"]]
    bv = gltf["bufferViews"][acc["bufferView"]]
    stride = bv.get("byteStride") or 4 * k
    if stride != 4 * k:
        raise ValueError("Dữ liệu đỉnh xen kẽ (stride) chưa hỗ trợ")
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    arr = np.frombuffer(binary, np.float32, acc["count"] * k, start).reshape(-1, k).copy()
    return arr, acc["bufferView"], acc.get("byteOffset", 0)


def lean_angles(v: np.ndarray) -> tuple[float, float]:
    """Độ ngả (độ) của nhân vật đứng theo trục Y: (ngả trước/sau quanh X, ngả trái/phải quanh Z).
    Lấy đường nối tâm bàn chân (8% thấp nhất) với tâm đầu (25% cao nhất)."""
    y = v[:, 1]
    lo, hi = y.min(), y.max()
    h = hi - lo
    feet = v[y < lo + 0.08 * h].mean(0)
    head = v[y > hi - 0.25 * h].mean(0)
    d = head - feet
    return float(np.degrees(np.arctan2(d[2], d[1]))), float(np.degrees(np.arctan2(d[0], d[1])))


def upright(data: bytes, min_deg: float = 2.0, max_deg: float = 35.0) -> tuple[bytes, float, float]:
    """Dựng thẳng nhân vật bị ngả người (Pixal3D dựng theo góc camera của ảnh): xoay mọi đỉnh, pháp tuyến,
    tiếp tuyến quanh tâm bàn chân. Trả về (glb mới, độ ngả trước/sau, độ ngả trái/phải) trước khi sửa."""
    gltf, binary = read(data)
    prims = [p for m in gltf.get("meshes", []) for p in m.get("primitives", [])]
    pos_ids = sorted({p["attributes"]["POSITION"] for p in prims if "POSITION" in p.get("attributes", {})})
    if not pos_ids:
        return data, 0.0, 0.0
    allv = np.concatenate([_accessor_array(gltf, binary, i)[0] for i in pos_ids])
    fwd, side = lean_angles(allv)
    if max(abs(fwd), abs(side)) < min_deg or max(abs(fwd), abs(side)) > max_deg:
        return data, fwd, side
    ax, az = np.radians(-fwd), np.radians(side)
    rx = np.array([[1, 0, 0], [0, np.cos(ax), -np.sin(ax)], [0, np.sin(ax), np.cos(ax)]])
    rz = np.array([[np.cos(az), -np.sin(az), 0], [np.sin(az), np.cos(az), 0], [0, 0, 1]])
    rot = (rz @ rx).astype(np.float32)
    y = allv[:, 1]
    pivot = allv[y < y.min() + 0.08 * (y.max() - y.min())].mean(0)
    buf = bytearray(binary)
    done = set()
    for p in prims:
        for key in ("POSITION", "NORMAL", "TANGENT"):
            idx = p.get("attributes", {}).get(key)
            if idx is None or idx in done:
                continue
            done.add(idx)
            arr, view, off = _accessor_array(gltf, binary, idx)
            xyz = arr[:, :3]
            arr[:, :3] = (xyz - pivot) @ rot.T + pivot if key == "POSITION" else xyz @ rot.T
            start = gltf["bufferViews"][view].get("byteOffset", 0) + off
            buf[start: start + arr.nbytes] = arr.astype(np.float32).tobytes()
            if key == "POSITION":
                acc = gltf["accessors"][idx]
                acc["min"] = arr[:, :3].min(0).tolist()
                acc["max"] = arr[:, :3].max(0).tolist()
    return write(gltf, bytes(buf)), fwd, side



def _depth_scales(v: np.ndarray, n: int = 48, max_front: float = 2.0):
    """Hệ số co giãn trước/sau (Z) cho từng lát cắt ngang dưới cổ.
    Pixal3D đoán bề dày từ ảnh mặt trước nên váy/thân hay thành hình nêm: mặt trước phẳng đứng,
    mặt sau chìa xa ra sau, nhìn ngang như người đứng xiên. Trục = tâm trước/sau của cổ (lát mỏng nhất
    trong 40–80% chiều cao); mỗi lát được co/giãn để phần trước và phần sau trục dài bằng nhau.
    Không dời lát nào nên bàn chân vẫn nằm dưới đầu. Trả về (tâm lát, hệ số sau, hệ số trước, trục)."""
    y = v[:, 1]
    lo, hi = float(y.min()), float(y.max())
    h = max(hi - lo, 1e-9)
    centers = lo + (np.arange(n) + 0.5) * h / n
    k = np.clip(((y - lo) / h * n).astype(int), 0, n - 1)
    zmin = np.full(n, np.nan)
    zmax = np.full(n, np.nan)
    for i in range(n):
        z = v[k == i, 2]
        if len(z):
            zmin[i], zmax[i] = z.min(), z.max()
    ok = ~np.isnan(zmin)
    if ok.sum() < 4:
        return centers, np.ones(n), np.ones(n), 0.0
    zmin = np.interp(centers, centers[ok], zmin[ok])
    zmax = np.interp(centers, centers[ok], zmax[ok])
    r = (centers - lo) / h
    band = np.where((r > 0.4) & (r < 0.8))[0]
    neck = int(band[np.argmin((zmax - zmin)[band])])
    axis = float((zmin[neck] + zmax[neck]) / 2)
    front = np.maximum(zmax - axis, 1e-4)
    back = np.maximum(axis - zmin, 1e-4)
    half = (front + back) / 2
    g = np.exp(-0.5 * (np.arange(-5, 6) / 2.0) ** 2)
    g /= g.sum()

    def smooth(a):
        a[neck:] = 1.0
        a = np.convolve(np.pad(a, 5, mode="edge"), g, "valid")
        a[neck:] = 1.0
        return a

    return centers, smooth(np.minimum(1.0, half / back)), smooth(np.clip(half / front, 1.0, max_front)), axis


def straighten(data: bytes, min_change: float = 0.05) -> tuple[bytes, float]:
    """Nắn thân hình nêm dưới cổ cho cân trước/sau quanh trục cổ (xem _depth_scales). Đầu giữ nguyên,
    nhìn thẳng không đổi. Trả về (glb, mức co/giãn lớn nhất, 0 = không đổi)."""
    gltf, binary = read(data)
    prims = [p for m in gltf.get("meshes", []) for p in m.get("primitives", [])]
    pos_ids = sorted({p["attributes"]["POSITION"] for p in prims if "POSITION" in p.get("attributes", {})})
    if not pos_ids:
        return data, 0.0
    allv = np.concatenate([_accessor_array(gltf, binary, i)[0][:, :3] for i in pos_ids])
    centers, sb, sf, axis = _depth_scales(allv)
    change = float(max(1 - sb.min(), sf.max() - 1))
    if change < min_change:
        return data, change
    buf = bytearray(binary)

    def put(idx, arr):
        _, view, o = _accessor_array(gltf, binary, idx)
        start = gltf["bufferViews"][view].get("byteOffset", 0) + o
        buf[start: start + arr.nbytes] = arr.astype(np.float32).tobytes()

    done = set()
    for p in prims:
        attrs = p.get("attributes", {})
        if "POSITION" not in attrs or attrs["POSITION"] in done:
            continue
        done.add(attrs["POSITION"])
        pos = _accessor_array(gltf, binary, attrs["POSITION"])[0]
        behind = pos[:, 2] < axis
        scale = np.where(behind, np.interp(pos[:, 1], centers, sb), np.interp(pos[:, 1], centers, sf))
        pos[:, 2] = axis + (pos[:, 2] - axis) * scale
        put(attrs["POSITION"], pos)
        acc = gltf["accessors"][attrs["POSITION"]]
        acc["min"] = pos[:, :3].min(0).tolist()
        acc["max"] = pos[:, :3].max(0).tolist()
        if "NORMAL" in attrs:   # co giãn theo Z: pháp tuyến nhân nghịch đảo rồi chuẩn hoá lại
            nrm = _accessor_array(gltf, binary, attrs["NORMAL"])[0]
            if len(nrm) == len(scale):
                nrm[:, 2] /= scale
                nrm[:, :3] /= np.maximum(np.linalg.norm(nrm[:, :3], axis=1, keepdims=True), 1e-8)
                put(attrs["NORMAL"], nrm)
    return write(gltf, bytes(buf)), change


_CTYPES = {5126: np.float32, 5125: np.uint32, 5123: np.uint16, 5121: np.uint8}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def _read_accessor(gltf: dict, binary: bytes, idx: int) -> np.ndarray:
    """Đọc một accessor bất kỳ (float/uint, SCALAR..VEC4, có byteStride) thành mảng (count, n)."""
    acc = gltf["accessors"][idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    dt = np.dtype(_CTYPES[acc["componentType"]])
    n = _NCOMP[acc["type"]]
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride") or dt.itemsize * n
    raw = np.frombuffer(binary, np.uint8, count=(acc["count"] - 1) * stride + dt.itemsize * n, offset=start)
    rows = np.lib.stride_tricks.as_strided(raw, (acc["count"], dt.itemsize * n), (stride, 1))
    return np.ascontiguousarray(rows).view(dt).reshape(acc["count"], n)


def _raster(tri2d: np.ndarray, w: int, h: int):
    """Duyệt điểm ảnh (tâm pixel) nằm trong từng tam giác 2D. Sinh (chỉ số tam giác, px, py, toạ độ trọng tâm)."""
    for t, (a, b, c) in enumerate(tri2d):
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c)).astype(int)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w - 1), min(y1, h - 1)
        if x1 < x0 or y1 < y0:
            continue
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-12:
            continue
        xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        l0 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / d
        l1 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / d
        l2 = 1 - l0 - l1
        m = (l0 >= -1e-4) & (l1 >= -1e-4) & (l2 >= -1e-4)
        if m.any():
            yield t, xs[m].astype(int), ys[m].astype(int), np.stack([l0[m], l1[m], l2[m]], 1)


def project_front(data: bytes, ref_png: bytes, strength: float = 1.0, size: int = 512) -> tuple[bytes, float]:
    """Chiếu lại ảnh gốc (nhìn thẳng) lên phần texture quay mặt về phía trước: lấy lại nét mắt, miệng, hoa văn
    mà bước nướng texture từ voxel làm nhoè. Căn ảnh theo khung bao bóng model nhìn từ trước, dò thêm lệch/tỉ lệ
    nhỏ cho khớp bóng. Chỉ texel thấy được từ trước (z-buffer) và mặt hướng ra trước mới được tô; phần nghiêng
    pha dần. Trả về (glb, độ khớp bóng IoU); khớp kém (< 0.75) thì giữ nguyên."""
    gltf, binary = read(data)
    ref = Image.open(io.BytesIO(ref_png)).convert("RGBA")
    abox = ref.getchannel("A").point(lambda a: 255 if a > 128 else 0).getbbox()
    if not abox:
        return data, 0.0
    ref = ref.crop(abox)
    rw, rh = ref.size
    k = size / max(rw, rh)
    W, H = max(1, round(rw * k)), max(1, round(rh * k))
    ref_s = np.asarray(ref.resize((W, H), Image.LANCZOS)).astype(np.float32)
    ref_mask = ref_s[..., 3] > 128
    new = {}
    best_iou = 0.0
    for prim in [p for m in gltf.get("meshes", []) for p in m.get("primitives", [])]:
        attrs = prim.get("attributes", {})
        mat = gltf["materials"][prim.get("material", 0)] if gltf.get("materials") else {}
        bct = (mat.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
        if "TEXCOORD_0" not in attrs or "indices" not in prim or bct is None:
            continue
        img = gltf["images"][gltf["textures"][bct["index"]]["source"]]
        if img.get("bufferView") is None or img["bufferView"] in new:
            continue
        pos = _read_accessor(gltf, binary, attrs["POSITION"])[:, :3].astype(np.float64)
        uv = _read_accessor(gltf, binary, attrs["TEXCOORD_0"]).astype(np.float64)
        faces = _read_accessor(gltf, binary, prim["indices"]).reshape(-1, 3).astype(np.int64)
        # khung bao bóng nhìn từ trước (+Z) -> toạ độ ảnh gốc đã thu nhỏ
        lo, hi = pos[:, :2].min(0), pos[:, :2].max(0)

        k3 = min(W / max(hi[0] - lo[0], 1e-9), H / max(hi[1] - lo[1], 1e-9))   # cùng tỉ lệ hai chiều
        mid = (lo + hi) / 2

        def to_img(p, dx=0.0, dy=0.0, s=1.0):
            cx, cy = W / 2 + dx * W, H / 2 + dy * H
            return np.stack([cx + (p[:, 0] - mid[0]) * k3 * s, cy - (p[:, 1] - mid[1]) * k3 * s], 1)

        def zbuffer(xy):
            zb = np.full((H, W), -np.inf)
            fid = np.full((H, W), -1)
            zv = pos[:, 2]
            for t, px, py, bc in _raster(xy[faces], W, H):
                z = bc @ zv[faces[t]]
                closer = z > zb[py, px]
                zb[py[closer], px[closer]] = z[closer]
                fid[py[closer], px[closer]] = t
            return zb, fid

        # dò lệch/tỉ lệ nhỏ cho bóng model khớp bóng ảnh (đo trên lưới thô cho nhanh)
        best = (0.0, 0.0, 0.0, 1.0)
        base_xy = to_img(pos)
        _, fid0 = zbuffer(base_xy)
        sil = fid0 >= 0
        ys, xs = np.nonzero(sil)
        for s in (0.97, 0.985, 1.0, 1.015, 1.03):
            for dx in np.linspace(-0.03, 0.03, 7):
                for dy in np.linspace(-0.03, 0.03, 7):
                    mx = np.round(W / 2 + dx * W + (xs + 0.5 - W / 2) * s - 0.5).astype(int)
                    my = np.round(H / 2 + dy * H + (ys + 0.5 - H / 2) * s - 0.5).astype(int)
                    ok = (mx >= 0) & (mx < W) & (my >= 0) & (my < H)
                    m = np.zeros((H, W), bool)
                    m[my[ok], mx[ok]] = True
                    iou = (m & ref_mask).sum() / max((m | ref_mask).sum(), 1)
                    if iou > best[0]:
                        best = (iou, dx, dy, s)
        best_iou = max(best_iou, float(best[0]))
        if best[0] < 0.75:
            continue
        xy = to_img(pos, *best[1:])
        zb, _ = zbuffer(xy)
        depth = float(np.ptp(pos[:, 2])) or 1.0
        # pháp tuyến mặt (hướng +Z = quay ra trước)
        fn = np.cross(pos[faces[:, 1]] - pos[faces[:, 0]], pos[faces[:, 2]] - pos[faces[:, 0]])
        fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
        tex = Image.open(io.BytesIO(_view_bytes(gltf, binary, img["bufferView"])))
        tex.load()
        mode = "RGBA" if tex.mode in ("RGBA", "LA", "P") else "RGB"
        t_arr = np.asarray(tex.convert(mode)).astype(np.float32).copy()
        th, tw = t_arr.shape[:2]
        uv_px = np.stack([uv[:, 0] * tw - 0.5, uv[:, 1] * th - 0.5], 1)   # glTF: v=0 là hàng trên của ảnh
        acc = np.zeros((th, tw, 3))
        wsum = np.zeros((th, tw))
        for t, px, py, bc in _raster(uv_px[faces] + 0.5, tw, th):
            nz = fn[t, 2]
            if nz < 0.25:
                continue
            p3 = bc @ pos[faces[t]]
            q = bc @ xy[faces[t]]
            ix = np.clip(q[:, 0].astype(int), 0, W - 1)
            iy = np.clip(q[:, 1].astype(int), 0, H - 1)
            vis = p3[:, 2] >= zb[iy, ix] - 0.01 * depth
            a = ref_s[iy, ix, 3] / 255.0
            w = vis * a * np.clip((nz - 0.25) / 0.35, 0, 1)
            if not w.any():
                continue
            acc[py, px] += ref_s[iy, ix, :3] * w[:, None]
            wsum[py, px] += w
        m = wsum > 0
        wt = np.clip(wsum, 0, 1)[..., None] * strength
        col = np.where(m[..., None], acc / np.maximum(wsum, 1e-9)[..., None], 0)
        t_arr[..., :3] = t_arr[..., :3] * (1 - wt) + col * wt
        out = Image.fromarray(np.clip(t_arr, 0, 255).astype(np.uint8), mode)
        buf = io.BytesIO()
        out.save(buf, "PNG")
        new[img["bufferView"]] = buf.getvalue()
        img["mimeType"] = "image/png"
    if not new:
        return data, best_iou
    return write(gltf, replace_views(gltf, binary, new)), best_iou


def base_texture(data: bytes) -> bytes | None:
    """PNG texture màu nền đầu tiên của model (để tô sửa tay)."""
    gltf, binary = read(data)
    for idx in base_color_images(gltf):
        view = gltf["images"][idx].get("bufferView")
        if view is not None:
            return bytes(_view_bytes(gltf, binary, view))
    return None


def set_base_texture(data: bytes, png: bytes) -> bytes:
    """Thay texture màu nền đầu tiên bằng ảnh PNG mới (cùng kích thước với ảnh cũ)."""
    gltf, binary = read(data)
    for idx in base_color_images(gltf):
        img = gltf["images"][idx]
        view = img.get("bufferView")
        if view is None:
            continue
        old = Image.open(io.BytesIO(_view_bytes(gltf, binary, view)))
        new = Image.open(io.BytesIO(png))
        new.load()
        if new.size != old.size:
            raise ValueError(f"Texture phải đúng cỡ {old.size[0]}×{old.size[1]}")
        buf = io.BytesIO()
        new.convert("RGBA" if new.mode in ("RGBA", "LA", "P") else "RGB").save(buf, "PNG")
        img["mimeType"] = "image/png"
        return write(gltf, replace_views(gltf, binary, {view: buf.getvalue()}))
    raise ValueError("Model không có texture màu để tô")
