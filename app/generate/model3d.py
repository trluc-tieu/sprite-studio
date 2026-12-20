"""Tạo model 3D (.glb có màu) từ ảnh nhân vật/vật phẩm bằng Pixal3D hoặc TRELLIS.2, chạy sẵn trong ComfyUI.

Đồ thị dựng theo mẫu gốc của ComfyUI "3d_pixal3d_trellis2_image_to_model" (Comfy-Org/workflow_templates),
bỏ các node xem trước và công tắc, chọn thẳng một engine. Model ra để sau này gắn xương (rig) cho game 3D.
"""
from __future__ import annotations

import io

ENGINES = {
    "pixal3d": "Pixal3D (bám sát ảnh, khuyên dùng)",
    "trellis2": "TRELLIS.2",
}

# Mỗi mức chất lượng: độ phân giải lưới khi phóng to, lưới dựng lại, số mặt tối đa, cỡ texture, VRAM tối thiểu (GB).
# Model cho game cần nhẹ: số mặt ít dễ gắn xương và chạy mượt trong Godot.
QUALITIES = {
    "game": {"label": "Nhẹ cho game (~30 nghìn mặt, texture 2K)", "upsample": 1024, "remesh": 512,
             "faces": 30_000, "texture": 2048, "normal": 1024, "ao": 1024, "min_vram": 8},
    "balanced": {"label": "Vừa (~100 nghìn mặt, texture 2K)", "upsample": 1536, "remesh": 768,
                 "faces": 100_000, "texture": 2048, "normal": 2048, "ao": 1024, "min_vram": 11},
    "detail": {"label": "Chi tiết (~300 nghìn mặt, texture 4K)", "upsample": 1536, "remesh": 768,
               "faces": 300_000, "texture": 4096, "normal": 2048, "ao": 1024, "min_vram": 16},
}
MIN_VRAM = min(q["min_vram"] for q in QUALITIES.values())

# Ảnh đầu vào: AI vẽ lại dáng chuẩn để gắn xương (nhìn thẳng, tay không), hoặc giữ ảnh gốc.
# Chữ T tách hẳn tay và tay áo khỏi thân (áo tay rộng không bị dính vào người khi dựng 3D).
SOURCES = {
    "tpose": "Vẽ lại dáng chữ T, nhìn thẳng, tay không (khuyên dùng, tay áo không dính thân)",
    "apose": "Vẽ lại dáng chữ A, nhìn thẳng, tay không",
    "source": "Ảnh gốc",
}

# Góc nhìn đưa vào Pixal3D. Thêm mặt bên/sau (AI vẽ) giúp lưng, hông, tóc sau đúng hơn nhưng lâu hơn.
VIEWSETS = {
    "front": "Chỉ mặt trước",
    "four": "Thêm mặt bên và mặt sau (AI vẽ thêm 2 ảnh, lâu hơn)",
}
# Pixal3D nhiều góc: camera xoay quanh vật, ngang tầm mắt; tranh vẽ gần như nhìn thẳng (ít phối cảnh) nên FOV nhỏ.
# Nhờ camera ngang tầm mắt, model ra đứng thẳng (một ảnh + MoGe ước FOV phối cảnh làm nhân vật bị nghiêng).
MULTIVIEW_FOV = 20.0
# mức kéo màu texture về giống ảnh gốc (0 = giữ nguyên, 1 = khớp hẳn)
COLOR_MATCH = 0.75

# tên file theo mẫu gốc của ComfyUI; máy đặt tên khác thì tự tìm theo từ khoá trong danh sách ComfyUI báo về
FILES = {
    "pixal3d": ("UNETLoader", "unet_name", "pixal3d_int8_convrot.safetensors", ("pixal3d",)),
    "trellis2": ("UNETLoader", "unet_name", "trellis_2_int8_convrot.safetensors", ("trellis_2", "trellis2")),
    "shape_vae": ("VAELoader", "vae_name", "trellis_2_shape_vae_bf16.safetensors", ("shape_vae",)),
    "texture_vae": ("VAELoader", "vae_name", "trellis_2_texture_vae_bf16.safetensors", ("texture_vae",)),
    "dino": ("CLIPVisionLoader", "clip_name", "dino_v3_L_naf_fp32.safetensors", ("dino_v3", "dinov3")),
    "birefnet": ("LoadBackgroundRemovalModel", "bg_removal_name", "birefnet.safetensors", ("birefnet",)),
}


def needed_files(engine: str) -> list[str]:
    return [engine, "shape_vae", "texture_vae", "dino", "birefnet"]


def pick_files(engine: str, options: dict[str, list[str]]) -> tuple[dict[str, str], list[str]]:
    """Chọn file mô hình từ danh sách ComfyUI đang thấy (options: class node -> các lựa chọn).
    Trả về (key -> tên file, các key còn thiếu)."""
    out, missing = {}, []
    for key in needed_files(engine):
        cls, _, default, words = FILES[key]
        choices = options.get(cls)
        if choices is None:              # không hỏi được ComfyUI: dùng tên mặc định, ComfyUI sẽ báo nếu sai
            out[key] = default
            continue
        if default in choices:
            out[key] = default
            continue
        low = [(c, c.lower().replace("\\", "/").rsplit("/", 1)[-1]) for c in choices]
        hit = next((c for c, base in low if any(w in base for w in words)
                    and (key != "trellis2" or "vae" not in base)), None)
        if hit:
            out[key] = hit
        else:
            missing.append(key)
    return out, missing


def prepare_image(png: bytes, style: str, size: int = 1024) -> bytes:
    """Cắt sát nhân vật, phóng lên ~1024 px (pixel art phóng kiểu điểm ảnh, không nhoè), đặt giữa nền xám.
    Ảnh nhỏ như sprite 64 px mà đưa thẳng vào thì mô hình 3D không đủ chi tiết để dựng."""
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    alpha = im.getchannel("A")
    if alpha.getextrema()[0] < 250:          # có nền trong suốt: cắt theo phần nhìn thấy
        box = alpha.point(lambda a: 255 if a > 16 else 0).getbbox()
        if box:
            im = im.crop(box)
    w, h = im.size
    target = int(size * 0.86)
    scale = target / max(w, h)
    resample = Image.NEAREST if style == "pixel" else Image.LANCZOS
    if style == "pixel" and scale >= 1:
        scale = max(1, int(scale))           # phóng số nguyên để điểm ảnh đều nhau
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    im = im.resize((nw, nh), resample)
    canvas = Image.new("RGBA", (size, size), (128, 128, 128, 255))
    canvas.alpha_composite(im, ((size - nw) // 2, (size - nh) // 2))
    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def build(*, image: str, engine: str, quality: str, seed: int, prefix: str, files: dict[str, str],
          views: dict[str, str] | None = None, matte: bool = False) -> dict:
    """Workflow dạng API cho ComfyUI: ảnh -> tách nền -> dựng khối -> phóng to -> texture -> lưới nhẹ -> .glb
    views: ảnh thêm cho Pixal3D theo góc {"left"|"back"|"right": tên file đã tải lên}.
    matte: bỏ bản đồ kim loại/độ nhám (vải, da không bóng kim loại: màu không bị xám bệch)."""
    if engine not in ENGINES:
        raise ValueError("Engine 3D không hợp lệ")
    if quality not in QUALITIES:
        raise ValueError("Mức chất lượng không hợp lệ")
    q = QUALITIES[quality]
    seed = int(seed) % 2**31

    def ks(model, cond, latent, s, steps, cfg, scheduler="normal"):
        return {"class_type": "KSampler", "inputs": {
            "model": model, "positive": [cond, 0], "negative": [cond, 1], "latent_image": latent,
            "seed": s, "steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": scheduler, "denoise": 1.0}}

    g: dict[str, dict] = {
        "1": {"class_type": "LoadImage", "inputs": {"image": image}},
        "2": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": files["birefnet"]}},
        "3": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "ImageCropToMask", "inputs": {
            "images": ["1", 0], "masks": ["3", 0], "width": 1024, "height": 1024, "pad_factor": 1.1,
            "grow_mask": 0, "background": "#000000"}},
        "5": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": files["dino"]}},
        "6": {"class_type": "UNETLoader", "inputs": {"unet_name": files[engine], "weight_dtype": "default"}},
        "16": {"class_type": "VAELoader", "inputs": {"vae_name": files["shape_vae"]}},
        "17": {"class_type": "VAELoader", "inputs": {"vae_name": files["texture_vae"]}},
    }
    if engine == "pixal3d":   # camera vòng quanh ngang tầm mắt: model đứng thẳng, mặt trước hướng ra trước
        cond = {"clip_vision_model": ["5", 0], "fov": MULTIVIEW_FOV, "front": ["4", 0]}
        for i, (side, name) in enumerate(sorted((views or {}).items())):
            if side not in ("left", "back", "right"):
                raise ValueError("Góc nhìn không hợp lệ")
            a, b, c = f"v{i}_load", f"v{i}_mask", f"v{i}_crop"
            g[a] = {"class_type": "LoadImage", "inputs": {"image": name}}
            g[b] = {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["2", 0], "image": [a, 0]}}
            g[c] = {"class_type": "ImageCropToMask", "inputs": {
                "images": [a, 0], "masks": [b, 0], "width": 1024, "height": 1024, "pad_factor": 1.1,
                "grow_mask": 0, "background": "#000000"}}
            cond[side] = [c, 0]
        g["7"] = {"class_type": "Pixal3DMultiViewConditioning", "inputs": cond}
    else:
        g["7"] = {"class_type": "Trellis2Conditioning", "inputs": {"clip_vision_model": ["5", 0], "image": ["4", 0]}}
    g.update({
        # bước 1: khối thô (structure)
        "11": {"class_type": "CFGOverride", "inputs": {"model": ["6", 0], "cfg": 1.0, "start_percent": 0.667,
                                                       "end_percent": 1.0}},
        "12": {"class_type": "RescaleCFG", "inputs": {"model": ["11", 0], "multiplier": 0.7}},
        "13": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["12", 0], "shift": 5.0}},
        "14": {"class_type": "EmptyTrellis2LatentStructure", "inputs": {"batch_size": 1}},
        "15": ks(["13", 0], "7", ["14", 0], seed, 12, 7.5),
        "18": {"class_type": "VaeDecodeStructureTrellis2", "inputs": {
            "samples": ["15", 0], "vae": ["16", 0], "resolution": "32"}},
        # bước 2: hình dạng, rồi phóng to độ phân giải
        "19": {"class_type": "Trellis2ShapeStage", "inputs": {"positive": ["7", 0], "negative": ["7", 1],
                                                             "voxel": ["18", 0]}},
        "20": {"class_type": "CFGOverride", "inputs": {"model": ["6", 0], "cfg": 1.0, "start_percent": 0.769,
                                                       "end_percent": 1.0}},
        "21": {"class_type": "RescaleCFG", "inputs": {"model": ["20", 0], "multiplier": 0.5}},
        "22": {"class_type": "KSampler", "inputs": {
            "model": ["21", 0], "positive": ["19", 0], "negative": ["19", 1], "latent_image": ["19", 2],
            "seed": seed + 1, "steps": 20, "cfg": 7.5, "sampler_name": "euler", "scheduler": "normal",
            "denoise": 1.0}},
        "23": {"class_type": "Trellis2UpsampleStage", "inputs": {
            "positive": ["19", 0], "negative": ["19", 1], "shape_latent": ["22", 0], "vae": ["16", 0],
            "target_resolution": q["upsample"]}},
        "24": {"class_type": "KSampler", "inputs": {
            "model": ["21", 0], "positive": ["23", 0], "negative": ["23", 1], "latent_image": ["23", 2],
            "seed": seed + 2, "steps": 12, "cfg": 7.5, "sampler_name": "euler", "scheduler": "simple",
            "denoise": 1.0}},
        "25": {"class_type": "VaeDecodeShapeTrellis", "inputs": {"samples": ["24", 0], "vae": ["16", 0]}},
        # bước 3: màu (texture voxel)
        "26": {"class_type": "Trellis2TextureStage", "inputs": {
            "positive": ["23", 0], "negative": ["23", 1], "shape_latent": ["24", 0]}},
        "27": {"class_type": "KSampler", "inputs": {
            "model": ["6", 0], "positive": ["26", 0], "negative": ["26", 1], "latent_image": ["26", 2],
            "seed": seed + 3, "steps": 12, "cfg": 1.0, "sampler_name": "euler", "scheduler": "normal",
            "denoise": 1.0}},
        "28": {"class_type": "VaeDecodeTextureTrellis", "inputs": {
            "samples": ["27", 0], "vae": ["17", 0], "shape_subdivides": ["25", 1]}},
        # bước 4: lưới sạch, kín, ít mặt (dễ gắn xương), trải UV và nướng texture
        "29": {"class_type": "RemeshMesh", "inputs": {
            "mesh": ["25", 0], "resolution": q["remesh"], "sign_mode": "solid", "sign_mode.fill": 20.0,
            "sign_mode.qef": False, "band": 1.0, "project_back": 0.0, "fix_poles": False, "smooth_iters": 20,
            "drop_small_components": 0.01, "precluster_max_verts": 20_000_000}},
        "30": {"class_type": "DecimateMesh", "inputs": {
            "mesh": ["29", 0], "target_face_count": q["faces"], "placement_mode": "midpoint"}},
        "31": {"class_type": "MeshSmoothNormals", "inputs": {"mesh": ["30", 0], "crease_angle": 180.0}},
        "32": {"class_type": "UnwrapMesh", "inputs": {
            "mesh": ["31", 0], "segmenter": "pec", "resolution": q["texture"], "padding": 1,
            "weld_distance": 0.0002}},
        "33": {"class_type": "BakeTextureFromVoxel", "inputs": {
            "mesh": ["32", 0], "voxel_colors": ["28", 0], "texture_size": q["texture"],
            "reference_mesh": ["25", 0]}},
        "34": {"class_type": "BakeNormalMapFromMesh", "inputs": {
            "low_poly": ["32", 0], "high_poly": ["29", 0], "resolution": q["normal"], "cage_distance": 0.05,
            "ignore_backfaces": True}},
        "35": {"class_type": "BakeAmbientOcclusion", "inputs": {
            "low_poly": ["32", 0], "high_poly": ["29", 0], "resolution": q["ao"], "samples": 64,
            "max_distance": 0.71, "strength": 1.0, "bias": 0.01}},
        "36": {"class_type": "ApplyTextureToMesh", "inputs": {
            "mesh": ["32", 0], "base_color": ["33", 0], "occlusion": ["35", 0], "normal_map": ["34", 0],
            **({} if matte else {"metallic": ["33", 1], "roughness": ["33", 2]})}},
        "37": {"class_type": "MeshSmoothNormals", "inputs": {"mesh": ["36", 0], "crease_angle": 180.0}},
        "38": {"class_type": "SaveGLB", "inputs": {"mesh": ["37", 0], "filename_prefix": prefix}},
    })
    return g


def glb_refs(history: dict) -> list[dict]:
    """Các file .glb trong kết quả ComfyUI (node SaveGLB trả về dưới khoá '3d')."""
    out = []
    for o in history.get("outputs", {}).values():
        for key in ("3d", "result", "meshes"):
            for r in o.get(key, []) or []:
                if isinstance(r, dict) and str(r.get("filename", "")).lower().endswith(".glb"):
                    out.append(r)
    return out


_ARMS = {
    "tpose": ("standing perfectly upright in a T-pose: both arms stretched straight out horizontally to the sides at "
              "shoulder height, palms facing down, sleeves hanging below the arms and clearly separated from the torso "
              "with empty space under each arm"),
    "apose": ("standing perfectly upright in an A-pose: both arms straight and angled about 40 degrees away from the "
              "body, sleeves clearly separated from the torso with empty space between the arms and the body"),
}


def pose3d_prompt(pose: str, side: str, style: str, backdrop: str = "gray") -> str:
    """Ảnh tham chiếu để dựng 3D gắn xương: thẳng người, tay tách thân, tay không; side = front | side | back."""
    art = "pixel art style, same outline" if style == "pixel" else "hand-painted art style"
    keep = (f"Keep exactly the same character design, outfit, colors, proportions and {art}. Full body from head to "
            f"feet, centered, orthographic, no perspective, plain solid {backdrop} background, no ground shadow.")
    if side == "front":
        return ("Redraw the character in image 1 as a clean 3D modeling reference sheet: front view facing the viewer, "
                f"{_ARMS[pose]}, spine straight and not leaning, legs straight and slightly apart with a gap between "
                "them, hands open and empty, holding nothing, no weapon, no shield. " + keep)
    if side == "side":
        return ("Redraw the character in image 1 from the side: exact profile view, the character faces to the right "
                "of the picture, same pose and same height as image 1, standing perfectly upright, hands empty. "
                + keep)
    return ("Redraw the character in image 1 from behind: exact back view, we see the back of the head, hair and "
            "outfit, same pose and same height as image 1, standing perfectly upright, hands empty. " + keep)
