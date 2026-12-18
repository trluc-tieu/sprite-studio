"""Xuất kết quả: Godot (.tres), Unity (sprite sheet + .meta), Atlas gộp (Aseprite JSON) và gói chung."""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

from PIL import Image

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


def _pick_for_export(jobs: list[GenJob], held: str | None = None) -> list[tuple[str, GenJob]]:
    """Trả về danh sách [(tên_animation, job)] đã chọn (hoặc mới nhất) theo bộ vật phẩm cầm."""
    picked: dict[tuple[str, str], GenJob] = {}
    for j in sorted(jobs, key=lambda j: j.created):
        if j.kind != "anim" or j.status != "done":
            continue
        jh = j.held or ""
        if held is not None and jh != held:
            continue
        key = (j.action, "" if held is not None else jh)
        if key not in picked or j.chosen or not picked[key].chosen:
            picked[key] = j
    if not picked:
        raise ValueError("Chưa có animation nào xong cho lựa chọn này")
    out: list[tuple[str, GenJob]] = []
    for (action, jh), j in picked.items():
        base_name = anim_name(action)
        name = f"{base_name}__{slugify(jh)}" if jh else base_name
        out.append((name, j))
    return out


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


def godot_zip(char: dict, jobs: list[GenJob], result_dir_fn, res_dir: str | None = None,
              held: str | None = None) -> bytes:
    """Một nhân vật -> zip gồm <nhân vật>.tres và sprite sheet từng hành động.
    held=None: xuất mọi bộ (tay không giữ tên gốc vd. walk, cầm vật phẩm đặt walk__<vat_pham>);
    held='' hoặc held='<vat_pham>': chỉ xuất đúng bộ đó với tên chuẩn (walk, sword_slash...)."""
    slug = char["slug"]
    res_dir = res_dir or f"res://sprites/{slug}"
    if not re.match(r"^res://[\w\-./]*$", res_dir):
        raise ValueError("Đường dẫn Godot phải bắt đầu bằng res:// và không có ký tự đặc biệt")
    picked = _pick_for_export(jobs, held)
    buf = io.BytesIO()
    anims = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, j in picked:
            d = result_dir_fn(j)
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


def _stable_hex(seed: str) -> str:
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


def _stable_id(seed: str) -> int:
    return int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:15], 16)


def unity_meta(sheet_name: str, sheet_size: tuple[int, int], anim_label: str,
               regions: list[tuple[int, int, int, int]], *, pixel_art: bool = True,
               is_item: bool = False) -> str:
    """Sinh file .png.meta chuẩn Unity TextureImporter (Sprite Mode: Multiple, đã cắt sẵn từng frame)."""
    sw, sh = sheet_size
    guid = _stable_hex(f"sprite_studio:{sheet_name}")
    ppu = 32 if pixel_art else 100
    filter_mode = 0 if pixel_art else 1        # 0 = Point (no filter), 1 = Bilinear
    compression = 0 if pixel_art else 1        # 0 = None, 1 = Normal
    pivot_y = 0.5 if is_item else 0.0          # Vật phẩm neo tâm, nhân vật neo chân
    alignment = 0 if is_item else 7            # 0 = Center, 7 = BottomCenter

    id_table_lines = []
    sprite_blocks = []
    for i, (x, y, w, h) in enumerate(regions):
        fname = f"{anim_label}_{i:02d}"
        iid = _stable_id(f"{sheet_name}:{fname}")
        sid = _stable_hex(f"{sheet_name}:{fname}:sid")
        uy = max(0, sh - (y + h))              # Unity gốc toạ độ ở góc dưới-trái
        id_table_lines.append(f"  - first:\n      213: {iid}\n    second: {fname}")
        sprite_blocks.append(
            f"    - serializedVersion: 2\n"
            f"      name: {fname}\n"
            f"      rect:\n"
            f"        serializedVersion: 2\n"
            f"        x: {x}\n"
            f"        y: {uy}\n"
            f"        width: {w}\n"
            f"        height: {h}\n"
            f"      alignment: {alignment}\n"
            f"      pivot: {{x: 0.5, y: {pivot_y}}}\n"
            f"      border: {{x: 0, y: 0, z: 0, w: 0}}\n"
            f"      outline: []\n"
            f"      physicsShape: []\n"
            f"      tessellationDetail: 0\n"
            f"      bones: []\n"
            f"      spriteID: {sid}\n"
            f"      internalID: {iid}\n"
            f"      vertices: []\n"
            f"      indices: \n"
            f"      edges: []\n"
            f"      weights: []"
        )

    id_table = "\n".join(id_table_lines)
    sprites_yaml = "\n".join(sprite_blocks)
    return (
        f"fileFormatVersion: 2\n"
        f"guid: {guid}\n"
        f"TextureImporter:\n"
        f"  internalIDToNameTable:\n"
        f"{id_table}\n"
        f"  externalObjects: {{}}\n"
        f"  serializedVersion: 12\n"
        f"  mipmaps:\n"
        f"    mipMapMode: 0\n"
        f"    enableMipMap: 0\n"
        f"  textureType: 8\n"
        f"  textureShape: 1\n"
        f"  spriteMode: 2\n"
        f"  spriteExtrude: 1\n"
        f"  spriteMeshType: 1\n"
        f"  alignment: {alignment}\n"
        f"  spritePivot: {{x: 0.5, y: {pivot_y}}}\n"
        f"  spritePixelsToUnits: {ppu}\n"
        f"  alphaIsTransparency: 1\n"
        f"  textureSettings:\n"
        f"    serializedVersion: 2\n"
        f"    filterMode: {filter_mode}\n"
        f"    aniso: 1\n"
        f"    mipBias: 0\n"
        f"    wrapU: 1\n"
        f"    wrapV: 1\n"
        f"    wrapW: 1\n"
        f"  spriteSheet:\n"
        f"    serializedVersion: 2\n"
        f"    sprites:\n"
        f"{sprites_yaml}\n"
        f"    outline: []\n"
        f"    physicsShape: []\n"
        f"    bones: []\n"
        f"    spriteID: {_stable_hex(sheet_name + ':sheet')}\n"
        f"    internalID: 0\n"
        f"    vertices: []\n"
        f"    indices: \n"
        f"    edges: []\n"
        f"    weights: []\n"
        f"  platformSettings:\n"
        f"  - serializedVersion: 3\n"
        f"    buildTarget: DefaultTexturePlatform\n"
        f"    maxTextureSize: 4096\n"
        f"    textureCompression: {compression}\n"
        f"  userData: \n"
        f"  assetBundleName: \n"
        f"  assetBundleVariant: \n"
    )


def unity_zip(char: dict, jobs: list[GenJob], result_dir_fn, held: str | None = None) -> bytes:
    """Một nhân vật -> zip cho Unity gồm các sprite sheet PNG, file .png.meta đã slice sẵn và metadata JSON."""
    slug = char["slug"]
    pixel_art = char.get("style") != "hd"
    is_item = char.get("kind") == "item"
    picked = _pick_for_export(jobs, held)
    buf = io.BytesIO()
    manifest = {"character": char.get("name", slug), "slug": slug, "style": char.get("style", "pixel"),
                "kind": char.get("kind", "character"), "animations": []}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, j in picked:
            d = result_dir_fn(j)
            sheet_path = d / "sheet.png"
            sheet_file = f"{slug}_{name}.png"
            with Image.open(sheet_path) as im:
                size = im.size
            regs = _regions(d, j)
            z.write(sheet_path, f"{slug}/{sheet_file}")
            z.writestr(
                f"{slug}/{sheet_file}.meta",
                unity_meta(sheet_file, size, name, regs, pixel_art=pixel_art, is_item=is_item),
            )
            manifest["animations"].append({
                "name": name,
                "sheet": sheet_file,
                "fps": j.outputs.get("fps", 10),
                "loop": j.loop,
                "held": j.held or "",
                "frames": [f"{name}_{i:02d}" for i in range(len(regs))],
            })
        z.writestr(f"{slug}/{slug}_animations.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr(
            f"{slug}/HUONG_DAN_UNITY.txt",
            f"1. Giải nén và chép cả thư mục {slug} (giữ nguyên các file .png.meta đi kèm) vào Assets/Sprites/ trong Unity.\n"
            f"2. Unity sẽ tự nhận Sprite Mode = Multiple, cắt sẵn từng frame, Filter = {'Point' if pixel_art else 'Bilinear'},\n"
            f"   Pivot = {'Center' if is_item else 'Bottom Center'}.\n"
            f"3. Chọn các sprite con của một sheet rồi kéo thẳng vào Scene để tạo AnimationClip.\n"
            f"   Xem FPS & loop chuẩn trong {slug}_animations.json.\n"
            f"Animation: {', '.join(a['name'] for a in manifest['animations'])}\n",
        )
    return buf.getvalue()


def atlas_zip(char: dict, jobs: list[GenJob], result_dir_fn, held: str | None = None) -> bytes:
    """Gộp toàn bộ animation đã chọn vào 1 ảnh atlas duy nhất (<slug>_atlas.png) + JSON chuẩn Aseprite frameTags."""
    slug = char["slug"]
    picked = _pick_for_export(jobs, held)
    rows = []
    for name, j in picked:
        d = result_dir_fn(j)
        im = Image.open(d / "sheet.png").convert("RGBA")
        regs = _regions(d, j)
        fps = float(j.outputs.get("fps", 10) or 10)
        rows.append((name, j, im, regs, fps))

    atlas_w = max(im.width for _, _, im, _, _ in rows)
    atlas_h = sum(im.height for _, _, im, _, _ in rows)
    atlas = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))

    frames_meta: dict[str, dict] = {}
    frame_tags: list[dict] = []
    y_off = 0
    idx = 0
    for name, j, im, regs, fps in rows:
        atlas.paste(im, (0, y_off))
        dur = int(round(1000 / fps)) if fps else 100
        start_idx = idx
        for i, (x, y, w, h) in enumerate(regs):
            frames_meta[f"{name}_{i:02d}.png"] = {
                "frame": {"x": x, "y": y_off + y, "w": w, "h": h},
                "rotated": False,
                "trimmed": False,
                "spriteSourceSize": {"x": 0, "y": 0, "w": w, "h": h},
                "sourceSize": {"w": w, "h": h},
                "duration": dur,
            }
            idx += 1
        frame_tags.append({
            "name": name,
            "from": start_idx,
            "to": idx - 1,
            "direction": "forward",
            "fps": fps,
            "loop": j.loop,
            "held": j.held or "",
        })
        y_off += im.height
        im.close()

    atlas_meta = {
        "frames": frames_meta,
        "meta": {
            "app": "Sprite Studio",
            "version": "1.0",
            "image": f"{slug}_atlas.png",
            "format": "RGBA8888",
            "size": {"w": atlas_w, "h": atlas_h},
            "scale": "1",
            "frameTags": frame_tags,
        },
    }
    png_buf = io.BytesIO()
    atlas.save(png_buf, "PNG")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{slug}_atlas/{slug}_atlas.png", png_buf.getvalue())
        z.writestr(f"{slug}_atlas/{slug}_atlas.json", json.dumps(atlas_meta, ensure_ascii=False, indent=2))
        z.writestr(
            f"{slug}_atlas/HUONG_DAN_ATLAS.txt",
            f"Gói Atlas gộp của {char.get('name', slug)} ({atlas_w}x{atlas_h} px):\n"
            f"- {slug}_atlas.png: tất cả animation xếp theo từng hàng.\n"
            f"- {slug}_atlas.json: định dạng Aseprite JSON kèm frameTags (tương thích Phaser, PixiJS, Cocos, Godot Aseprite Wizard, Unity Aseprite Importer...).\n"
            f"Animation: {', '.join(t['name'] for t in frame_tags)}\n",
        )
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
