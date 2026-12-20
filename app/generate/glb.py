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
