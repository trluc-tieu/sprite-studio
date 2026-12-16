"""Dựng workflow ComfyUI từ mẫu API của SpriteKiln, điền ảnh, hành động, seed và tên mô hình có trên máy."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from ..setup import installer

SPRITEKILN_REPO = "brunocpf/spritekiln"

# Danh sách hành động: khớp với ACTIONS trong node SK_AnimationPreset của SpriteKiln.
# (tên tiếng Việt, có lặp hay không)
ACTIONS = {
    "idle": ("Đứng thở", True),
    "walk": ("Đi bộ", True),
    "run": ("Chạy", True),
    "jump": ("Nhảy", False),
    "sword slash": ("Chém kiếm", False),
    "attack combo (3 hits)": ("Combo 3 đòn", False),
    "attack (thrust / stab)": ("Đâm", False),
    "attack (ranged)": ("Bắn xa", False),
    "kick": ("Đá", False),
    "cast spell": ("Niệm phép", False),
    "charge up": ("Gồng lực", True),
    "crouch": ("Ngồi xuống", False),
    "crouch idle": ("Ngồi chờ", True),
    "block / guard": ("Đỡ đòn", False),
    "dodge roll": ("Lăn né", False),
    "dash": ("Lướt", False),
    "slide": ("Trượt", False),
    "climb": ("Leo thang", True),
    "hurt": ("Bị đánh", False),
    "death": ("Gục ngã", False),
    "victory / emote": ("Ăn mừng", False),
    "creature idle (breathe)": ("Quái thở", True),
    "slime bounce": ("Slime nảy", True),
    "wing flap / fly": ("Vỗ cánh bay", True),
    "slither / crawl": ("Bò trườn", True),
    "monster attack (bite / claw)": ("Quái cắn/vồ", False),
    "roar": ("Gầm", False),
    "fire / torch flicker": ("Lửa cháy", True),
    "sway (tree / grass / banner)": ("Đung đưa", True),
    "water flow / waterfall": ("Nước chảy", True),
    "chest / door opening": ("Mở rương/cửa", False),
    "coin / item spin": ("Xoay vật phẩm", True),
    "hover / float": ("Lơ lửng", True),
    "glow pulse": ("Phát sáng nhịp", True),
    "explode / break": ("Nổ/vỡ", False),
    "custom": ("Tự mô tả", True),
}

VIEWS = ["side view", "front view", "three-quarter view", "top-down view", "isometric view", "keep facing direction"]

TEMPLATES = {
    ("pixel", False): "10_animate_sprite.api.json",
    ("pixel", True): "11_animate_sprite_hq_loop.api.json",   # khoá frame đầu và cuối: lặp mượt
    ("hd", False): "25_hd_animate.api.json",
    ("hd", True): "25_hd_animate.api.json",
}

# id mô hình trong manifest -> tên file mặc định trong mẫu SpriteKiln
MODEL_DEFAULTS = {
    "wan_high": "wan2.2_i2v_high_noise_14B_Q4_K_M.gguf",
    "wan_low": "wan2.2_i2v_low_noise_14B_Q4_K_M.gguf",
    "umt5": "umt5_xxl_fp16.safetensors",
    "wan21_vae": "wan_2.1_vae.safetensors",
    "birefnet": "birefnet.safetensors",
}


def spritekiln_dir(cache_dir: Path) -> Path:
    """Thư mục mã nguồn SpriteKiln (tải về nếu chưa có) để đọc mẫu workflow API."""
    d = cache_dir / SPRITEKILN_REPO.replace("/", "__")
    if not (d / "workflows" / "api").is_dir():
        job = installer.Job("wf", [])
        installer._fetch_repo(SPRITEKILN_REPO, "main", d, job)
    return d


def load_template(cache_dir: Path, style: str, loop: bool) -> dict:
    f = spritekiln_dir(cache_dir) / "workflows" / "api" / TEMPLATES[(style, loop)]
    return json.loads(f.read_text(encoding="utf-8"))


def _nodes(g: dict, cls: str) -> list[dict]:
    return [n for n in g.values() if n["class_type"] == cls]


def build(template: dict, *, image: str, subject: str, action: str, view: str, custom_motion: str,
          style: str, seed: int, prefix: str, model_files: dict[str, str], frames: int = 33) -> dict:
    """Trả về workflow đã điền. model_files: id mô hình -> tên file như ComfyUI thấy (vd. 'x.gguf')."""
    if action not in ACTIONS:
        raise ValueError(f"Hành động không hợp lệ: {action}")
    if view not in VIEWS:
        raise ValueError(f"Góc nhìn không hợp lệ: {view}")
    g = copy.deepcopy(template)
    for n in _nodes(g, "LoadImage"):
        n["inputs"]["image"] = image
    for n in _nodes(g, "SK_AnimationPreset"):
        n["inputs"].update(subject=subject or "the character", action=action, view=view,
                           custom_motion=custom_motion or "",
                           art="pixel art" if style == "pixel" else "HD 2D (painted / cartoon)")
    for n in _nodes(g, "PrimitiveInt"):
        if n["inputs"].get("value") == 33:          # số frame video
            n["inputs"]["value"] = frames
    for n in _nodes(g, "KSamplerAdvanced"):
        n["inputs"]["noise_seed"] = seed
    # tên mô hình: thay tên mặc định của mẫu bằng file thật trên máy
    rename = {MODEL_DEFAULTS[k]: v for k, v in model_files.items() if k in MODEL_DEFAULTS and v}
    for n in g.values():
        for key in ("unet_name", "clip_name", "vae_name", "lora_name", "bg_removal_name"):
            val = n["inputs"].get(key)
            if isinstance(val, str) and val in rename:
                n["inputs"][key] = rename[val]
    for n in _nodes(g, "SK_SavePixelArt"):
        n["inputs"]["filename_prefix"] = prefix
    for n in _nodes(g, "SaveAnimatedWEBP"):
        n["inputs"]["filename_prefix"] = prefix + "_raw"
    return g
