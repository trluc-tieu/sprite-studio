"""Xuất kết quả: gói Godot (SpriteFrames .tres + sprite sheet) và gói chung cho mọi công cụ."""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from .jobs import GenJob, slugify


def anim_name(action: str) -> str:
    return slugify(action)


def _regions(result_dir: Path, j: GenJob) -> list[tuple[int, int, int, int]]:
    meta_f = result_dir / "sheet.json"
    if meta_f.is_file():
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        frames = list(meta.get("frames", {}).values())
        if frames:
            return [(f["frame"]["x"], f["frame"]["y"], f["frame"]["w"], f["frame"]["h"]) for f in frames]
    o = j.outputs
    return [(i * o["w"], 0, o["w"], o["h"]) for i in range(o["count"])]


def godot_tres(anims: list[dict], res_dir: str) -> str:
    """anims: [{name, sheet (tên file), regions, fps, loop}] -> nội dung SpriteFrames .tres (Godot 4)."""
    res_dir = res_dir.rstrip("/")
    lines_ext, lines_sub, anim_blocks = [], [], []
    sub_id = 0
    for i, a in enumerate(anims, start=1):
        lines_ext.append(f'[ext_resource type="Texture2D" path="{res_dir}/{a["sheet"]}" id="{i}_tex"]')
        frames = []
        for (x, y, w, h) in a["regions"]:
            sid = f"AtlasTexture_{sub_id}"
            sub_id += 1
            lines_sub.append(f'[sub_resource type="AtlasTexture" id="{sid}"]\natlas = ExtResource("{i}_tex")\n'
                             f"region = Rect2({x}, {y}, {w}, {h})")
            frames.append('{\n"duration": 1.0,\n"texture": SubResource("%s")\n}' % sid)
        anim_blocks.append('{\n"frames": [%s],\n"loop": %s,\n"name": &"%s",\n"speed": %s\n}'
                           % (", ".join(frames), "true" if a["loop"] else "false", a["name"], float(a["fps"])))
    head = f'[gd_resource type="SpriteFrames" load_steps={len(lines_ext) + len(lines_sub) + 1} format=3]'
    return "\n\n".join([head, *lines_ext, *lines_sub, "[resource]\nanimations = [%s]" % ", ".join(anim_blocks)]) + "\n"


def godot_zip(char: dict, jobs: list[GenJob], result_dir_fn, res_dir: str | None = None) -> bytes:
    """Một nhân vật -> zip gồm <nhân vật>.tres và sprite sheet từng hành động."""
    slug = char["slug"]
    res_dir = res_dir or f"res://sprites/{slug}"
    if not re.match(r"^res://[\w\-./]*$", res_dir):
        raise ValueError("Đường dẫn Godot phải bắt đầu bằng res:// và không có ký tự đặc biệt")
    picked: dict[str, GenJob] = {}
    # mỗi hành động: bản đã chọn, nếu chưa chọn thì bản xong gần nhất
    for j in sorted(jobs, key=lambda j: j.created):
        if j.kind == "anim" and j.status == "done" and (j.action not in picked or j.chosen or not picked[j.action].chosen):
            picked[j.action] = j
    if not picked:
        raise ValueError("Nhân vật này chưa có animation nào xong")
    buf = io.BytesIO()
    anims = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for action, j in picked.items():
            d = result_dir_fn(j)
            name = anim_name(action)
            sheet = f"{slug}_{name}.png"
            z.write(d / "sheet.png", f"{slug}/{sheet}")
            anims.append({"name": name, "sheet": sheet, "regions": _regions(d, j),
                          "fps": j.outputs.get("fps", 10), "loop": j.loop})
        z.writestr(f"{slug}/{slug}.tres", godot_tres(anims, res_dir))
        z.writestr(f"{slug}/HUONG_DAN.txt",
                   f"Chép thư mục {slug} vào dự án Godot sao cho đường dẫn là {res_dir}/\n"
                   f"Rồi tạo AnimatedSprite2D, kéo {slug}.tres vào thuộc tính Sprite Frames.\n"
                   "Nhớ đặt Texture Filter = Nearest cho pixel art (Project Settings > Rendering > Textures).\n"
                   f"Animation: {', '.join(a['name'] for a in anims)}\n")
    return buf.getvalue()


def generic_zip(j: GenJob, result_dir: Path) -> bytes:
    """Một animation -> zip gồm từng frame PNG, sprite sheet, JSON (định dạng Aseprite/TexturePacker) và GIF."""
    name = anim_name(j.action)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(result_dir.iterdir()):
            if re.match(r"f\d+\.png$", f.name):
                z.write(f, f"{name}/frames/{name}_{f.stem[1:]}.png")
        meta_f = result_dir / "sheet.json"
        if meta_f.is_file():
            meta = json.loads(meta_f.read_text(encoding="utf-8"))
            meta.setdefault("meta", {})["image"] = f"{name}_sheet.png"
            meta["frames"] = {f"{name}_{i:02d}.png": v for i, v in enumerate(meta.get("frames", {}).values())}
            z.writestr(f"{name}/{name}_sheet.json", json.dumps(meta, indent=1))
        for local, out in (("sheet.png", f"{name}_sheet.png"), ("preview.gif", f"{name}.gif")):
            if (result_dir / local).is_file():
                z.write(result_dir / local, f"{name}/{out}")
    return buf.getvalue()
