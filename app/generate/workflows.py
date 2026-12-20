"""Dựng workflow ComfyUI từ mẫu API của SpriteKiln, điền ảnh, hành động, seed và tên mô hình có trên máy."""
from __future__ import annotations

import copy
import json
from pathlib import Path

TEMPLATE_DIR = Path(__file__).with_name("templates")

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

# hành động dành cho vật phẩm (không vẽ lại tư thế, giữ nguyên hướng ảnh gốc)
ITEM_ACTIONS = ["coin / item spin", "glow pulse", "hover / float", "fire / torch flicker",
                "sway (tree / grass / banner)", "chest / door opening", "explode / break", "water flow / waterfall",
                "custom"]

# (số frame sprite, fps) mặc định của từng hành động, khớp ACTIONS trong SpriteKiln
TIMING = {
    "idle": (6, 6), "walk": (8, 10), "run": (8, 12), "sword slash": (6, 12), "attack combo (3 hits)": (12, 12),
    "attack (thrust / stab)": (6, 12), "attack (ranged)": (6, 10), "kick": (6, 12), "cast spell": (8, 10),
    "charge up": (8, 10), "crouch": (4, 10), "crouch idle": (4, 6), "block / guard": (4, 10), "dodge roll": (8, 14),
    "dash": (6, 14), "slide": (6, 12), "jump": (8, 10), "climb": (6, 10), "hurt": (4, 8), "death": (8, 8),
    "victory / emote": (8, 8), "creature idle (breathe)": (6, 6), "slime bounce": (6, 10), "wing flap / fly": (6, 10),
    "slither / crawl": (8, 10), "monster attack (bite / claw)": (6, 12), "roar": (8, 10),
    "fire / torch flicker": (6, 10), "sway (tree / grass / banner)": (8, 8), "water flow / waterfall": (8, 10),
    "chest / door opening": (6, 10), "coin / item spin": (8, 12), "hover / float": (6, 8), "glow pulse": (6, 8),
    "explode / break": (8, 12), "custom": (8, 10),
}

# hành động có chu kỳ chuyển động lớn: bỏ vài khung đầu của video (lúc mô hình còn "khởi động")
MOVING = {"walk", "run", "climb", "slither / crawl", "wing flap / fly", "slime bounce"}

# Viết lại mô tả chuyển động của SpriteKiln cho vài hành động (bản gốc vung tay quá mạnh).
# Gửi qua hành động "custom" của SK_AnimationPreset; số frame, fps, lặp vẫn theo TIMING/ACTIONS.
MOTION_OVERRIDE = {
    "run": ("jogs in place at a light steady pace, a smooth natural run cycle with clear alternating leg strides; "
            "arms stay close to the body with elbows bent and only swing gently, hands stay below the chest, "
            "not flailing; upper body stays calm; long clothing and hair flow naturally; "
            "the character stays in the center of the frame"),
    "walk": ("walks in place, a calm natural walk cycle with clear alternating steps; arms relaxed with small "
             "swings close to the body; the character stays in the center of the frame"),
}

# độ mượt: nhân số frame sprite và fps (giữ nguyên thời lượng)
SMOOTHNESS = {"normal": 1, "smooth": 2, "very_smooth": 3}
HD_SIZES = (384, 512, 768)

VIEWS = ["side view", "front view", "three-quarter view", "top-down view", "isometric view", "keep facing direction"]

EDIT_TEMPLATES = {"pixel": "04_edit_pixel_art.api.json", "hd": "23_hd_edit.api.json"}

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
    "klein4b": "flux-2-klein-4b.safetensors",
    "qwen3_4b": "qwen_3_4b.safetensors",
    "flux2_vae": "flux2-vae.safetensors",
}

VIEW_TEXT = {
    "side view": "a side view, facing right (profile)",
    "front view": "a front view, facing the viewer",
    "three-quarter view": "a three-quarter view, facing front-right",
    "top-down view": "a top-down game view",
    "isometric view": "an isometric view, facing front-right",
}

GRIPS = {
    "auto": "Tự động (một tay)",
    "two_hands": "Hai tay (đại kiếm, trượng, cung...)",
    "right_hand": "Tay phải",
    "left_hand": "Tay trái",
}


def pose_prompt(view: str, style: str, backdrop: str = "gray", item: str = "", grip: str = "auto") -> str:
    art = "pixel art style, same outline" if style == "pixel" else "hand-painted art style"
    arms = "arms lowered and relaxed at the sides"
    hold = ""
    if item:
        if grip == "two_hands":
            arms = (f"both hands hold {item} from image 2 together in a natural two-handed grip by its handle, "
                    "fingers wrapped around it so it is clearly attached to the hands")
        elif grip == "right_hand":
            arms = (f"the right hand holds {item} from image 2 by its handle or grip, fingers wrapped around it so it "
                    "is clearly attached to the hand, held the way a person really uses it; "
                    "the left hand is empty and relaxed at the side")
        elif grip == "left_hand":
            arms = (f"the left hand holds {item} from image 2 by its handle or grip, fingers wrapped around it so it "
                    "is clearly attached to the hand, held the way a person really uses it; "
                    "the right hand is empty and relaxed at the side")
        else:
            arms = (f"one hand holds {item} from image 2 by its handle or grip, fingers wrapped around it so it is "
                    "clearly attached to the hand, held the way a person really uses it; the other hand is empty "
                    "and relaxed at the side")
        hold = (" Exactly one item: copy the exact design and colors of the item from image 2, at a realistic size "
                "relative to the character. Do not draw a second copy of the item, no floating or detached parts.")
    view_desc = VIEW_TEXT.get(
        view,
        "the exact same camera angle and facing direction as image 1" if view == "keep facing direction" else view,
    )
    return (f"Redraw the character in image 1 in {view_desc}, standing in a natural relaxed ready "
            f"stance: {arms}, legs slightly apart, weight balanced. Not a T-pose, "
            "arms are not stretched out. Keep exactly the same character design, outfit, colors, proportions, "
            f"size and {art}.{hold} Full body, centered, plain solid {backdrop} background, no ground shadow.")


RAW_POSE_NODE = "sprite_studio_raw"
RAW_FRAMES_NODE = "sprite_studio_raw_frames"
INFO_NODE = "sprite_studio_frame_info"
VIDEO_FPS = 16          # Wan 2.2 tạo video 16 khung/giây
# hệ số nhịp sau khi khớp video gốc (chạy hơi nhanh hơn trông có lực hơn)
TEMPO = {"run": 1.25}


def _apply_backdrop(g: dict, backdrop: str) -> None:
    """Màu nền khi tạo (để tách nhân vật): chọn theo nhân vật, khác xa màu trang phục.
    Tắt xoá bóng đổ của bản HD: bước đó xoá nhầm phần vải sáng màu có bóng xám ở gấu váy."""
    for n in g.values():
        if n["class_type"] in ("SK_ToCanvas", "SK_HDCanvas", "SK_AnimationPreset"):
            n["inputs"]["background"] = backdrop
        if n["class_type"] == "SK_HDCutout" and n["inputs"].get("mode") != "none":
            n["inputs"]["remove_shadow"] = False
        if n["class_type"] == "SK_Stabilize":
            n["inputs"]["anchor"] = "none"       # chống rung làm sau, trong post.py


def _read(name: str) -> dict:
    return json.loads((TEMPLATE_DIR / name).read_text(encoding="utf-8"))


def load_template(style: str, loop: bool) -> dict:
    return _read(TEMPLATES[(style, loop)])


def load_edit_template(style: str) -> dict:
    return _read(EDIT_TEMPLATES[style])


def _nodes(g: dict, cls: str) -> list[dict]:
    return [n for n in g.values() if n["class_type"] == cls]


def _rename_models(g: dict, model_files: dict[str, str]) -> None:
    rename = {MODEL_DEFAULTS[k]: v for k, v in model_files.items() if k in MODEL_DEFAULTS and v}
    for n in g.values():
        for key in ("unet_name", "clip_name", "vae_name", "lora_name", "bg_removal_name"):
            val = n["inputs"].get(key)
            if isinstance(val, str) and val in rename:
                n["inputs"][key] = rename[val]


def edit_prompt(instruction: str, style: str, backdrop: str = "gray") -> str:
    art = "pixel art style, same outline and pixel size" if style == "pixel" else "hand-painted art style"
    return (f"Edit the image 1: {instruction.strip().rstrip('.')}. Change only that. Keep everything else exactly "
            f"identical: same subject, shape, design, colors, proportions, size, camera angle and {art}. "
            f"Plain solid {backdrop} background, no ground shadow.")


def build_pose(template: dict, *, image: str, view: str, style: str, seed: int, prefix: str,
               model_files: dict[str, str], backdrop: str = "gray", item_image: str = "",
               item_desc: str = "", grip: str = "auto", instruction: str = "",
               prompt: str = "") -> dict:
    """Vẽ lại nhân vật đúng góc nhìn và dáng đứng tự nhiên (bỏ T-pose) bằng FLUX.2 klein, trước khi tạo animation.
    Dùng mẫu chỉnh sửa của SpriteKiln. Có item_image: ảnh tham chiếu thứ hai là vật phẩm nhân vật cầm trên tay;
    không có thì bỏ ảnh tham chiếu thứ hai."""
    g = copy.deepcopy(template)
    loads = [k for k, n in g.items() if n["class_type"] == "LoadImage"]
    main_id, extra = loads[0], set(loads[1:])
    if item_image and extra:
        g[loads[1]]["inputs"]["image"] = item_image
        extra = set()
    # ReferenceLatent nhận latent của ảnh tham chiếu thì nối tắt (bỏ qua); node khác phụ thuộc ảnh đó thì bỏ
    skip_to: dict[str, list] = {}
    changed = True
    while changed:
        changed = False
        for k, n in g.items():
            if k in extra or k in skip_to:
                continue
            deps = {key: v for key, v in n["inputs"].items() if isinstance(v, list)}
            if n["class_type"] == "ReferenceLatent" and deps.get("latent", [None])[0] in extra:
                skip_to[k] = n["inputs"]["conditioning"]
                changed = True
            elif any(v[0] in extra for v in deps.values()):
                extra.add(k)
                changed = True
    for k in extra | set(skip_to):
        g.pop(k, None)
    for n in g.values():
        for key, v in n["inputs"].items():
            while isinstance(v, list) and v[0] in skip_to:
                v = skip_to[v[0]]
            n["inputs"][key] = v
    # giữ một node lưu: không cầm gì thì khoá palette theo ảnh gốc; có vật phẩm thì dùng edit_free để giữ màu vật phẩm
    saves = [k for k, n in g.items() if n["class_type"] == "SK_SavePixelArt"]
    want = "free" if item_image else "locked"
    keep = next((k for k in saves if want in g[k]["inputs"].get("filename_prefix", "")), saves[-1])
    for k in saves:
        if k != keep:
            g.pop(k)
    _prune(g)
    g[main_id]["inputs"]["image"] = image
    for n in _nodes(g, "CLIPTextEncode"):
        if isinstance(n["inputs"].get("text"), str):
            n["inputs"]["text"] = prompt or (edit_prompt(instruction, style, backdrop) if instruction else
                                             pose_prompt(view, style, backdrop,
                                                         (item_desc or "the item") if item_image else "",
                                                         grip=grip))
    _apply_backdrop(g, backdrop)
    # ảnh tĩnh HD: tách theo mặt nạ BiRefNet, không cắt khung/thu nhỏ, và lưu thêm ảnh thô (còn nền).
    # post.merge_pose ghép lại: phần nào khác hẳn màu nền mà BiRefNet bỏ sót (váy sáng, vải mỏng) được lấy lại.
    for k, n in list(g.items()):
        if n["class_type"] == "SK_HDCutout" and "foreground_mask" in n["inputs"]:
            n["inputs"].update(mode="mask", trim=False, out_long_side=0, decontaminate=False)
            g[RAW_POSE_NODE] = {"class_type": "SK_SavePixelArt", "inputs": {
                "images": n["inputs"]["image"], "filename_prefix": prefix + "_raw", "upscale": 1,
                "as_animation": False, "fps": 8.0, "sheet_columns": 0}}
    for n in _nodes(g, "RandomNoise"):
        n["inputs"]["noise_seed"] = seed
    g[keep]["inputs"]["filename_prefix"] = prefix
    _rename_models(g, model_files)
    return g


def real_fps(info: str, action: str, fallback: float) -> float:
    """fps để animation chạy đúng nhịp video gốc: frame sprite cách nhau `step` khung video 16 fps."""
    import re
    import statistics
    m = re.search(r"picked \[([0-9,\s]+)\]", info or "")
    if not m:
        return fallback
    idx = [int(x) for x in m.group(1).split(",") if x.strip()]
    steps = [b - a for a, b in zip(idx, idx[1:]) if b > a]
    if not steps:
        return fallback
    step = statistics.mean(steps)
    loop_end = re.search(r"loop closes at frame (\d+)", info)
    if loop_end and idx:                 # vòng lặp: frame cuối nối về frame đầu, khoảng = điểm khép / số frame
        step = (int(loop_end.group(1)) - idx[0]) / len(idx)
    fps = VIDEO_FPS / step * TEMPO.get(action, 1.0)
    return round(max(2.0, min(30.0, fps)), 2)


def _prune(g: dict) -> None:
    """Bỏ node không dẫn tới node lưu nào (để ComfyUI không chạy thừa)."""
    outputs = {k for k, n in g.items() if n["class_type"] in ("SK_SavePixelArt", "SaveAnimatedWEBP")}
    need, stack = set(), list(outputs)
    while stack:
        k = stack.pop()
        if k in need or k not in g:
            continue
        need.add(k)
        stack += [v[0] for v in g[k]["inputs"].values() if isinstance(v, list)]
    for k in list(g):
        if k not in need:
            g.pop(k)


def build(template: dict, *, image: str, subject: str, action: str, view: str, custom_motion: str,
          style: str, seed: int, prefix: str, model_files: dict[str, str], frames: int = 33,
          smooth: str = "normal", hd_size: int = 384, backdrop: str = "gray", held: str = "",
          grip: str = "auto") -> dict:
    """Trả về workflow đã điền. model_files: id mô hình -> tên file như ComfyUI thấy (vd. 'x.gguf')."""
    if action not in ACTIONS:
        raise ValueError(f"Hành động không hợp lệ: {action}")
    if view not in VIEWS:
        raise ValueError(f"Góc nhìn không hợp lệ: {view}")
    g = copy.deepcopy(template)
    for n in _nodes(g, "LoadImage"):
        n["inputs"]["image"] = image
    preset_action, motion = action, custom_motion or ""
    if action in MOTION_OVERRIDE:
        preset_action = "custom"
        motion = MOTION_OVERRIDE[action] + (f"; {motion}" if motion else "")
    who = subject or "the character"
    if held:
        grip_note = {
            "two_hands": f"holding {held} with both hands",
            "right_hand": f"holding {held} in the right hand",
            "left_hand": f"holding {held} in the left hand",
        }.get(grip, f"holding {held} in hand")
        who += f", {grip_note} (keeps holding it the whole time, same item)"
    for n in _nodes(g, "SK_AnimationPreset"):
        n["inputs"].update(subject=who, action=preset_action, view=view,
                           custom_motion=motion,
                           art="pixel art" if style == "pixel" else "HD 2D (painted / cartoon)")
    if preset_action != action:      # số frame, fps, lặp không lấy theo "custom" mà theo hành động thật
        count, fps = TIMING.get(action, (8, 10))
        for n in _nodes(g, "SK_FrameSelect"):
            n["inputs"]["count"] = count
            n["inputs"]["loop"] = ACTIONS[action][1]
        for n in _nodes(g, "SK_SavePixelArt"):
            n["inputs"]["fps"] = float(fps)
    for n in _nodes(g, "PrimitiveInt"):
        if n["inputs"].get("value") == 33:          # số frame video
            n["inputs"]["value"] = frames
    for n in _nodes(g, "KSamplerAdvanced"):
        n["inputs"]["noise_seed"] = seed
    if action in MOVING and frames >= 33:
        # video thường đứng yên vài khung đầu rồi mới vào nhịp: bỏ qua để chu kỳ không bị khựng
        for n in _nodes(g, "SK_FrameSelect"):
            n["inputs"]["skip_start"] = max(n["inputs"].get("skip_start", 0), 5)
    mult = SMOOTHNESS.get(smooth, 1)
    if mult > 1:
        count, fps = TIMING.get(action, (8, 10))
        for n in _nodes(g, "SK_FrameSelect"):
            n["inputs"]["count"] = min(count * mult, frames - 2)
            # vòng lặp phải dài hơn số frame cần lấy, nếu không sẽ có frame trùng (giật)
            avail = max(1, frames - n["inputs"].get("skip_start", 0))
            need = (n["inputs"]["count"] + 1) / avail
            n["inputs"]["min_loop_fraction"] = round(min(1.0, max(n["inputs"].get("min_loop_fraction", 0.4), need)), 3)
        for n in _nodes(g, "SK_SavePixelArt"):
            n["inputs"]["fps"] = float(fps * mult)
    if style == "hd" and hd_size in HD_SIZES:
        for n in _nodes(g, "SK_HDCutout"):
            if isinstance(n["inputs"].get("out_long_side"), list):
                src = g.get(n["inputs"]["out_long_side"][0])
                if src and src["class_type"] == "PrimitiveInt":
                    src["inputs"]["value"] = hd_size
    if style == "hd":
        # HD: ComfyUI trả frame chưa cắt khung kèm ảnh thô (còn nền); post.finish_hd lấy lại chi tiết nhỏ
        # bị mặt nạ bỏ sót từng khung (trang sức chớp tắt), chống trôi, rồi mới cắt khung và thu nhỏ.
        sel = next((k for k, n in g.items() if n["class_type"] == "SK_FrameSelect"), None)
        if sel and any(n["class_type"] == "SK_HDCutout" for n in g.values()):
            for n in _nodes(g, "SK_HDCutout"):
                n["inputs"].update(trim=False, out_long_side=0)
            g[RAW_FRAMES_NODE] = {"class_type": "SK_SavePixelArt", "inputs": {
                "images": [sel, 0], "filename_prefix": prefix + "_raw", "upscale": 1,
                "as_animation": False, "fps": 8.0, "sheet_columns": 0}}
    sel = next((k for k, n in g.items() if n["class_type"] == "SK_FrameSelect"), None)
    if sel and not any(n["class_type"] == "PreviewAny" for n in g.values()):
        # thông tin chọn frame (chỉ số frame video đã lấy) để tính fps đúng nhịp video gốc
        g[INFO_NODE] = {"class_type": "PreviewAny", "inputs": {"source": [sel, 1]}}
    _apply_backdrop(g, backdrop)
    _rename_models(g, model_files)
    for k, n in g.items():
        if n["class_type"] == "SK_SavePixelArt" and k != RAW_FRAMES_NODE:
            n["inputs"]["filename_prefix"] = prefix
    for n in _nodes(g, "SaveAnimatedWEBP"):
        n["inputs"]["filename_prefix"] = prefix + "_raw"
    return g
