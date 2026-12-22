"""Sprite Studio: máy chủ web. Chạy: python -m app.main (mặc định mở cổng 7860 cho cả mạng LAN)."""
from __future__ import annotations

import argparse
import io
import re
import threading
import time
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .setup import detect, scan as scanner
from .setup.installer import JobManager
from .generate import export, glb, model3d, workflows
from .generate.jobs import (GenQueue, edit_pose, pick_pose, pose_candidates_dir, pose_path,
                            pose3d_path, prev_pose_path, slugify)

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="Sprite Studio")
app.add_middleware(GZipMiddleware, minimum_size=1024)   # đỡ chậm khi chạy qua đường truyền (Colab, LAN)
jobs = JobManager(config.DATA_DIR / "cache")


def _is_local_request(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def local_only(request: Request):
    """Thao tác cài đặt, xoá dữ liệu, mở thư mục chỉ cho phép từ chính máy chạy công cụ."""
    if not _is_local_request(request):
        raise HTTPException(403, "Chỉ thực hiện được thao tác này trên chính máy đang chạy Sprite Studio")


def _current():
    cfg = config.load()
    comfy = detect.find_comfy(cfg.get("comfy_root"))
    if comfy and cfg.get("comfy_root") != comfy.root:
        cfg["comfy_root"] = comfy.root
        config.save(cfg)
    return cfg, comfy


@app.get("/api/setup/scan")
def api_scan():
    cfg, comfy = _current()
    hw = detect.read_hardware(comfy.models_dir if comfy else None)
    server = detect.probe_server(cfg["comfy_urls"])
    classes = detect.server_node_classes(server["url"]) if server else None
    report = scanner.scan(comfy, hw, classes, cfg.get("optional_groups"))
    _scan_cache["t"] = 0.0          # trang Thiết lập quét lại: bỏ kết quả nhớ tạm
    report["server"] = {"url": server["url"], "running": True} if server else {"running": False}
    report["optional_groups"] = cfg.get("optional_groups", [])
    job = jobs.active()
    report["active_job"] = job.id if job else None
    return report


class RootIn(BaseModel):
    path: str


@app.post("/api/setup/comfy-root", dependencies=[Depends(local_only)])
def api_set_root(body: RootIn):
    found = detect.inspect_root(Path(body.path.strip().strip('"')))
    if not found:
        raise HTTPException(400, "Không thấy ComfyUI (main.py) trong thư mục này")
    cfg = config.load()
    cfg["comfy_root"] = found.root
    config.save(cfg)
    return found.to_dict()


class OptionalIn(BaseModel):
    groups: list[str]


@app.post("/api/setup/optional", dependencies=[Depends(local_only)])
def api_optional(body: OptionalIn):
    cfg = config.load()
    cfg["optional_groups"] = body.groups
    config.save(cfg)
    return {"ok": True}


@app.post("/api/setup/install", dependencies=[Depends(local_only)])
def api_install():
    report = api_scan()
    _, comfy = _current()
    if not comfy:
        raise HTTPException(400, "Chưa tìm thấy ComfyUI")
    try:
        job = jobs.start(report, comfy)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return job.to_dict()


@app.get("/api/setup/jobs/{job_id}")
def api_job(job_id: str):
    job = jobs.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Không có lượt cài này")
    return job.to_dict()


@app.post("/api/setup/jobs/{job_id}/cancel", dependencies=[Depends(local_only)])
def api_cancel(job_id: str):
    job = jobs.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Không có lượt cài này")
    job.cancel.set()
    return {"ok": True}


# ---------------- Tạo animation ----------------

_probe_cache = {"t": 0.0, "url": None}
_probe_lock = threading.Lock()


def comfy_url() -> str | None:
    """Địa chỉ ComfyUI đang chạy (nhớ 10 giây để khỏi dò liên tục)."""
    with _probe_lock:
        if time.time() - _probe_cache["t"] > 10:
            server = detect.probe_server(config.load()["comfy_urls"])
            _probe_cache.update(t=time.time(), url=server["url"] if server else None)
        return _probe_cache["url"]


_scan_cache: dict = {"t": 0.0, "key": None, "val": None}
_scan_lock = threading.Lock()


def _cached_scan(comfy):
    """Quét mô hình tốn thời gian (nhất là trên Google Drive): nhớ kết quả 60 giây."""
    key = comfy.root if comfy else None
    with _scan_lock:
        if _scan_cache["key"] != key or time.time() - _scan_cache["t"] > 60:
            hw = detect.read_hardware(comfy.models_dir if comfy else None)
            _scan_cache.update(t=time.time(), key=key, val=(hw, scanner.scan(comfy, hw)))
        return _scan_cache["val"]


def model_files() -> dict[str, str]:
    """id mô hình -> tên file theo cách ComfyUI gọi (đường dẫn tương đối trong thư mục loại mô hình)."""
    _, comfy = _current()
    if not comfy:
        return {}
    _, rep = _cached_scan(comfy)
    bases = [Path(comfy.models_dir)] + [Path(d) for d in comfy.extra_model_dirs]
    out = {}
    for g in rep["groups"]:
        for m in g["models"]:
            if not m["found"]:
                continue
            f = Path(m["found"])
            for b in bases:
                for sub in (m["folder"], "unet", "diffusion_models", "text_encoders", "clip"):
                    try:
                        out[m["id"]] = f.relative_to(b / sub).as_posix()
                        break
                    except ValueError:
                        continue
                if m["id"] in out:
                    break
    return out


gen = GenQueue(config.DATA_DIR, comfy_url, model_files)


@app.get("/api/gen/options")
def api_gen_options(request: Request):
    _, comfy = _current()
    hw, rep = _cached_scan(comfy)
    gpu = hw.gpus[0]["name"] if hw.gpus else ""
    return {
        "host": "colab" if _on_colab() else "local",
        "is_local": _is_local_request(request),
        "gpu": gpu,
        "support": rep["support"],
        "animation_ok": rep["animation_ok"],
        "ready": rep["ready"],
        "actions": [{"key": k, "label": v[0], "loop": v[1]} for k, v in workflows.ACTIONS.items()],
        "views": workflows.VIEWS,
        "item_actions": workflows.ITEM_ACTIONS,
        "grips": [{"key": k, "label": v} for k, v in workflows.GRIPS.items()],
        "library_dir": str(gen.lib.root.resolve()),
        "trash_dir": str(gen.lib.trash_dir.resolve()),
        "comfy_output": str(Path(comfy.root) / "output" / "sprite_studio") if comfy else None,
        "comfy_url": comfy_url(),
    }


def _on_colab() -> bool:
    import os
    return bool(os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU")) or Path("/content").is_dir()


_VI_GLOSSARY = [
    ("chém kiếm từ trên xuống", "slashes the sword overhead downward"),
    ("nhảy lên chém xuống đất", "leaps up and slams the weapon down into the ground"),
    ("nhảy lên chém xuống", "leaps up and slashes downward"),
    ("vung búa đập xuống đất", "swings a hammer overhead and smashes the ground"),
    ("xoay kiếm xung quanh", "spins around in a whirlwind sword slash"),
    ("xoay vòng tại chỗ", "spins smoothly in place"),
    ("xoay tại chỗ", "spins smoothly in place"),
    ("lơ lửng phát sáng", "floats gently in mid-air while glowing"),
    ("phát sáng nhịp nhàng", "pulses with a gentle magical glow"),
    ("bắn cung tên", "draws a bow and shoots an arrow forward"),
    ("bắn cung", "draws a bow and shoots an arrow"),
    ("đỡ đòn bằng khiên", "raises a shield in front to block an attack"),
    ("giơ khiên đỡ", "raises a shield to block"),
    ("niệm phép", "casts a magical spell with glowing energy"),
    ("gồng năng lượng", "charges up energy around the body"),
    ("lăn né đòn", "performs a quick forward dodge roll"),
    ("lăn né", "performs a dodge roll"),
    ("chém ngang", "swings a horizontal slash"),
    ("chém kiếm", "swings a sword slash"),
    ("vung kiếm", "swings the sword"),
    ("đâm tới", "lunges forward with a thrust"),
    ("bằng hai tay", "with both hands"),
    ("hai tay", "both hands"),
    ("tay phải", "right hand"),
    ("tay trái", "left hand"),
    ("áo choàng bay", "cape flowing in the wind"),
    ("tóc bay", "hair flowing naturally"),
    ("lửa cháy", "flickering flames"),
    ("nổ tung", "explodes into fragments"),
    ("mở nắp", "opens its lid"),
    ("mở rương", "treasure chest opens"),
    ("hiệp sĩ giáp xanh", "a knight in blue armor"),
    ("hiệp sĩ", "a knight"),
    ("pháp sư", "a mage"),
    ("cung thủ", "an archer"),
    ("kiếm lửa", "a flaming sword"),
    ("kiếm gỗ", "a wooden sword"),
    ("thanh kiếm", "a sword"),
    ("cây trượng phép", "a magic staff"),
    ("cây trượng", "a staff"),
    ("chiếc khiên", "a shield"),
    ("cây cung", "a bow"),
    ("rương báu", "a treasure chest"),
    ("đồng xu vàng", "a gold coin"),
    ("lọ máu", "a red healing potion bottle"),
]


def _offline_translate_vi(text: str) -> str | None:
    """Dịch nhanh các cụm từ hoạt cảnh game/vật phẩm phổ biến khi không kết nối được dịch vụ dịch."""
    s = re.sub(r"\s+", " ", text.strip().lower())
    changed = False
    for vi, en in _VI_GLOSSARY:
        if vi in s:
            s = s.replace(vi, en)
            changed = True
    # chỉ chấp nhận kết quả offline khi không còn từ có dấu tiếng Việt chưa dịch được
    if changed and all(ord(ch) < 128 for ch in s):
        return re.sub(r"\s+", " ", s).strip(" ,;")
    return None


class TranslateIn(BaseModel):
    text: str
    mode: str = "motion"    # motion | subject


@app.post("/api/translate")
def api_translate(body: TranslateIn):
    """Dịch mô tả (tiếng Việt...) sang tiếng Anh bằng Google Dịch (cần mạng), dự phòng MyMemory & từ điển sprite."""
    import httpx
    text = body.text.strip()
    if not text:
        return {"text": "", "source_lang": None}
    if len(text) > 2000:
        raise HTTPException(400, "Mô tả quá dài (tối đa 2000 ký tự)")
    try:
        r = httpx.get("https://translate.googleapis.com/translate_a/single",
                      params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text}, timeout=15)
        r.raise_for_status()
        data = r.json()
        out = "".join(part[0] for part in data[0] if part and part[0]).strip()
        if out:
            return {"text": out, "source_lang": data[2] if len(data) > 2 else None}
    except Exception:
        pass
    try:   # dự phòng: MyMemory (miễn phí, không cần khoá), kiểm tra đúng mã 200 để tránh chèn cảnh báo hết hạn mức
        r = httpx.get("https://api.mymemory.translated.net/get", params={"q": text[:500], "langpair": "vi|en"},
                      timeout=15)
        r.raise_for_status()
        payload = r.json()
        out = (payload.get("responseData") or {}).get("translatedText", "").strip()
        if payload.get("responseStatus") == 200 and out and "MYMEMORY WARNING" not in out.upper():
            return {"text": out, "source_lang": "vi"}
    except Exception:
        pass
    offline = _offline_translate_vi(text)
    if offline:
        return {"text": offline, "source_lang": "vi", "offline": True}
    raise HTTPException(502, "Không dịch được (cần kết nối mạng tới dịch vụ dịch). Bạn có thể tự gõ tiếng Anh.")


@app.get("/api/characters")
def api_characters():
    return gen.lib.characters()


@app.post("/api/characters")
async def api_add_character(name: str = Form(...), subject: str = Form(""), style: str = Form("pixel"),
                            kind: str = Form("character"), image: UploadFile | None = File(None)):
    from PIL import Image
    if style not in ("pixel", "hd"):
        raise HTTPException(400, "Phong cách phải là pixel hoặc hd")
    if kind not in ("character", "item"):
        raise HTTPException(400, "Loại phải là nhân vật hoặc vật phẩm")
    label = "vật phẩm" if kind == "item" else "nhân vật"
    if not name.strip():
        raise HTTPException(400, f"Cần đặt tên {label}")
    png = None
    if image is not None and getattr(image, "filename", "") != "":
        raw = await image.read()
        if raw:
            if len(raw) > 20 * 1024 * 1024:
                raise HTTPException(400, "Ảnh quá lớn (tối đa 20 MB)")
            try:
                im = Image.open(io.BytesIO(raw))
                im.load()
            except Exception:
                raise HTTPException(400, "Không đọc được ảnh")
            im = im.convert("RGBA")
            buf = io.BytesIO()
            im.save(buf, "PNG")
            png = buf.getvalue()
    if png is None and not gen.lib.get_character(slugify(name)):
        raise HTTPException(400, f"{label.capitalize()} mới cần có ảnh")
    return gen.lib.save_character(name.strip(), subject.strip(), style, png, kind)


@app.delete("/api/characters/{slug}", dependencies=[Depends(local_only)])
def api_delete_character(slug: str):
    s = slugify(slug)
    if not gen.lib.get_character(s):
        raise HTTPException(404, "Không có nhân vật hoặc vật phẩm này")
    trash = gen.delete_character(s)
    return {"ok": True, "trash": str(trash) if trash else None, "trash_id": trash.name if trash else None}


class RenameIn(BaseModel):
    name: str


@app.post("/api/characters/{slug}/rename", dependencies=[Depends(local_only)])
def api_rename_character(slug: str, body: RenameIn):
    try:
        return gen.rename_character(slugify(slug), body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))


class DuplicateIn(BaseModel):
    name: str = ""


@app.post("/api/characters/{slug}/duplicate", dependencies=[Depends(local_only)])
def api_duplicate_character(slug: str, body: DuplicateIn | None = None):
    try:
        return gen.duplicate_character(slugify(slug), body.name if body else None)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/trash")
def api_list_trash():
    return gen.lib.list_trash()


@app.post("/api/trash/{trash_id}/restore", dependencies=[Depends(local_only)])
def api_restore_trash(trash_id: str):
    try:
        char = gen.restore_character(trash_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "character": char}


@app.delete("/api/trash/{trash_id}", dependencies=[Depends(local_only)])
def api_purge_trash(trash_id: str):
    try:
        gen.lib.purge_trash(trash_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


class OpenFolderIn(BaseModel):
    target: str = "character"   # library | character | job | comfy | trash
    character: str = ""
    job_id: str = ""


@app.post("/api/open-folder", dependencies=[Depends(local_only)])
def api_open_folder(body: OpenFolderIn):
    """Mở thư mục chứa kết quả trong trình quản lý tệp của chính máy đang chạy Sprite Studio."""
    import os
    import platform
    import subprocess
    if _on_colab():
        raise HTTPException(400, "Đang chạy trên Google Colab: kết quả nằm trong Google Drive (MyDrive/SpriteStudio).")
    _, comfy = _current()
    if body.target == "library":
        p = gen.lib.root
    elif body.target == "trash":
        p = gen.lib.trash_dir
        p.mkdir(parents=True, exist_ok=True)
    elif body.target == "comfy":
        if not comfy:
            raise HTTPException(400, "Chưa tìm thấy thư mục ComfyUI")
        p = Path(comfy.root) / "output" / "sprite_studio"
        if body.character:
            cand = p / slugify(body.character)
            if cand.is_dir():
                p = cand
        if not p.is_dir():
            p = Path(comfy.root) / "output"
    elif body.target == "job":
        j = _job(body.job_id)
        p = gen.result_dir(j)
    else:
        if not body.character:
            p = gen.lib.root
        else:
            cdir = gen.lib.char_dir(slugify(body.character))
            p = cdir / "results" if (cdir / "results").is_dir() else cdir
    p = p.resolve()
    if not p.exists():
        raise HTTPException(404, f"Thư mục chưa tồn tại: {p}")
    sys_name = platform.system()
    try:
        if sys_name == "Windows" and hasattr(os, "startfile"):
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys_name == "Darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as e:
        raise HTTPException(500, f"Không mở được trình quản lý tệp: {e}")
    return {"ok": True, "path": str(p)}


@app.get("/api/characters/{slug}/image")
def api_character_image(slug: str):
    f = gen.lib.char_dir(slugify(slug)) / "source.png"
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


# ---------- sửa tạo hình ảnh gốc (nhân vật / vật phẩm) ----------
class EditIn(BaseModel):
    instruction: str
    variants: int = 2


@app.post("/api/characters/{slug}/edit")
def api_edit_submit(slug: str, body: EditIn):
    """AI sửa ảnh gốc theo mô tả (FLUX.2 klein). Kết quả là vài bản để chọn, chưa thay ảnh gốc."""
    try:
        j = gen.submit_edit(slugify(slug), body.instruction, body.variants)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return j.to_dict()


class ApplyIn(BaseModel):
    job: str
    name: str


def _png_bytes(raw: bytes) -> bytes:
    from PIL import Image
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(400, "Ảnh quá lớn (tối đa 20 MB)")
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        raise HTTPException(400, "Không đọc được ảnh")
    buf = io.BytesIO()
    im.convert("RGBA").save(buf, "PNG")
    return buf.getvalue()


@app.post("/api/characters/{slug}/image/apply")
def api_image_apply(slug: str, body: ApplyIn):
    """Dùng một bản AI sửa làm ảnh gốc mới (ảnh cũ vào history, hoàn tác được)."""
    s = slugify(slug)
    j = _job(body.job)
    if j.character != s or j.kind != "edit" or not re.fullmatch(r"c\d{1,2}\.png", body.name):
        raise HTTPException(400, "Bản sửa không hợp lệ")
    f = gen.result_dir(j) / body.name
    if not f.is_file():
        raise HTTPException(404, "Không có bản sửa này")
    gen.lib.replace_image(s, f.read_bytes())
    return {"ok": True}


@app.post("/api/characters/{slug}/image/upload")
async def api_image_upload(slug: str, image: UploadFile = File(...)):
    """Lưu ảnh đã sửa tay (bút tẩy / tô màu trên trình duyệt) làm ảnh gốc mới."""
    s = slugify(slug)
    if not gen.lib.get_character(s):
        raise HTTPException(404, "Không có nhân vật này")
    gen.lib.replace_image(s, _png_bytes(await image.read()))
    return {"ok": True}


@app.post("/api/characters/{slug}/image/undo")
def api_image_undo(slug: str):
    if not gen.lib.undo_image(slugify(slug)):
        raise HTTPException(400, "Không còn bản cũ để quay lại")
    return {"ok": True}


@app.get("/api/characters/{slug}/image/info")
def api_image_info(slug: str):
    hist = gen.lib.char_dir(slugify(slug)) / "history"
    return {"history": len(list(hist.glob("*.png"))) if hist.is_dir() else 0}


class GenIn(BaseModel):
    character: str
    actions: list[str]
    view: str = "side view"
    style: str = "pixel"
    subject: str = ""
    custom_motion: str = ""
    variants: int = 1
    seed: int | None = None
    frames: int = 33
    use_pose: bool = True
    smooth: str = "smooth"
    hd_size: int = 512
    held: str = ""
    grip: str = "auto"


@app.post("/api/gen/jobs")
def api_gen_submit(body: GenIn):
    if body.view not in workflows.VIEWS or body.style not in ("pixel", "hd") or not body.actions:
        raise HTTPException(400, "Thiếu hoặc sai tham số")
    try:
        js = gen.submit(body.character, body.actions, body.view, body.style, body.subject,
                        body.custom_motion, body.variants, body.seed, body.frames, body.use_pose,
                        body.smooth, body.hd_size, slugify(body.held) if body.held else "", body.grip)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return [j.to_dict() for j in js]


@app.get("/api/gen/jobs")
def api_gen_jobs(character: str | None = None, kind: str = "anim"):
    return [j.to_dict() for j in gen.list(character, kind)]


@app.get("/api/characters/{slug}/anims")
def api_char_anims(slug: str, request: Request, held: str | None = None):
    """Animation dùng để xem tổng hợp: mỗi hành động một bản (đã chọn hoặc mới nhất), có thể lọc theo vật phẩm cầm."""
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    held_filter: str | None = None
    if held is not None and held != "__all":
        held_filter = "" if held in ("", "__none") else slugify(held)
    out = []
    for action, j in gen.picked(char["slug"], held=held_filter).items():
        o = j.outputs
        out.append({"action": action, "label": workflows.ACTIONS.get(action, (action,))[0], "job": j.id,
                    "loop": j.loop, "fps": o.get("fps", 10), "frames": o.get("frames", []), "w": o.get("w"),
                    "h": o.get("h"), "chosen": j.chosen, "held": j.held, "grip": j.grip,
                    "edited": bool(o.get("edited")), "has_backup": gen.has_anim_backup(j)})
    held_sets = [
        {"slug": h, "name": (gen.lib.get_character(h) or {}).get("name", h) if h else "Không cầm gì"}
        for h in gen.held_sets(char["slug"])
    ]
    return {"character": char, "anims": out, "held_sets": held_sets, "is_local": _is_local_request(request),
            "library_dir": str((gen.lib.char_dir(char["slug"]) / "results").resolve())}


class PoseIn(BaseModel):
    view: str
    seed: int | None = None
    held: str = ""
    grip: str = "auto"
    variants: int = 3


@app.post("/api/characters/{slug}/pose")
def api_pose(slug: str, body: PoseIn):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    try:
        j = gen.submit_pose(char["slug"], body.view, char["style"], char.get("subject", ""), body.seed,
                            slugify(body.held) if body.held else "", body.grip, body.variants)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return j.to_dict()


@app.get("/api/characters/{slug}/pose")
def api_pose_image(slug: str, view: str, held: str = "", grip: str = "auto"):
    f = pose_path(gen.lib.char_dir(slugify(slug)), view, slugify(held) if held else "", grip)
    if not f.is_file():
        raise HTTPException(404, "Chưa có ảnh tư thế cho góc nhìn này")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


class PoseEditIn(BaseModel):
    view: str
    op: str          # flip | undo
    held: str = ""
    grip: str = "auto"


@app.post("/api/characters/{slug}/pose/edit")
def api_pose_edit(slug: str, body: PoseEditIn):
    d = gen.lib.char_dir(slugify(slug))
    try:
        edit_pose(d, body.view, body.op, slugify(body.held) if body.held else "", body.grip)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/characters/{slug}/pose/info")
def api_pose_info(slug: str, view: str, held: str = "", grip: str = "auto"):
    d, h = gen.lib.char_dir(slugify(slug)), slugify(held) if held else ""
    p = pose_path(d, view, h, grip)
    cdir = pose_candidates_dir(d, view, h, grip)
    cands = sorted(f.name for f in cdir.glob("c*.png")) if cdir.is_dir() else []
    return {"exists": p.is_file(), "has_prev": prev_pose_path(p).is_file(), "candidates": cands}


@app.get("/api/characters/{slug}/pose/candidate/{name}")
def api_pose_candidate(slug: str, name: str, view: str, held: str = "", grip: str = "auto"):
    if not re.fullmatch(r"c\d{1,2}\.png", name):
        raise HTTPException(404)
    f = pose_candidates_dir(gen.lib.char_dir(slugify(slug)), view, slugify(held) if held else "", grip) / name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


class PosePickIn(BaseModel):
    view: str
    held: str = ""
    grip: str = "auto"
    name: str


@app.post("/api/characters/{slug}/pose/pick")
def api_pose_pick(slug: str, body: PosePickIn):
    try:
        pick_pose(gen.lib.char_dir(slugify(slug)), body.view, slugify(body.held) if body.held else "",
                  body.grip, body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


def _job(job_id: str):
    j = gen.jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Không có job này")
    return j


@app.post("/api/gen/jobs/{job_id}/cancel")
def api_gen_cancel(job_id: str):
    gen.cancel(_job(job_id).id)
    return {"ok": True}


class ChooseIn(BaseModel):
    chosen: bool = True


@app.post("/api/gen/jobs/{job_id}/choose")
def api_gen_choose(job_id: str, body: ChooseIn):
    gen.set_chosen(_job(job_id).id, body.chosen)
    return {"ok": True}


class EditAnimIn(BaseModel):
    fps: float | None = None
    keep_frames: list[str] | None = None
    reset: bool = False


@app.post("/api/gen/jobs/{job_id}/edit", dependencies=[Depends(local_only)])
def api_gen_edit(job_id: str, body: EditAnimIn):
    try:
        j = gen.edit_job_anim(_job(job_id).id, fps=body.fps, keep_frames=body.keep_frames, reset=body.reset)
    except ValueError as e:
        raise HTTPException(400, str(e))
    o = j.outputs
    return {
        "ok": True,
        "job": j.id,
        "fps": o.get("fps", 10),
        "frames": o.get("frames", []),
        "count": o.get("count", 0),
        "w": o.get("w"),
        "h": o.get("h"),
        "edited": bool(o.get("edited")),
        "has_backup": gen.has_anim_backup(j),
    }


@app.delete("/api/gen/jobs/{job_id}", dependencies=[Depends(local_only)])
def api_gen_delete(job_id: str):
    gen.delete(_job(job_id).id)
    return {"ok": True}


@app.get("/api/gen/jobs/{job_id}/file/{name}")
def api_gen_file(job_id: str, name: str):
    if not re.fullmatch(r"(sheet\.png|sheet\.json|preview\.gif|pose\.png|input(_side|_back)?\.png|model(_raw)?\.glb|c\d{1,2}\.png"
                        r"|f\d{2,3}\.png)", name):
        raise HTTPException(404)
    j = _job(job_id)
    f = gen.result_dir(j) / name
    if not f.is_file():
        raise HTTPException(404)
    # kết quả đã xong và chưa chỉnh sửa thì cho trình duyệt nhớ lâu
    cache = "public, max-age=86400" if (j.status == "done" and not j.outputs.get("edited")) else "no-store"
    if name.endswith(".glb"):
        fname = f"{j.character}_3d_{j.id}.glb"
        return FileResponse(f, media_type="model/gltf-binary", filename=fname, headers={"Cache-Control": cache})
    return FileResponse(f, headers={"Cache-Control": cache})


def _model3d_job(job_id: str):
    j = _job(job_id)
    if j.kind != "model3d" or j.status != "done":
        raise HTTPException(400, "Chỉ tô được model 3D đã tạo xong")
    f = gen.result_dir(j) / "model.glb"
    if not f.is_file():
        raise HTTPException(404, "Không thấy file model")
    return j, f


@app.get("/api/gen/jobs/{job_id}/texture")
def api_model3d_texture(job_id: str):
    j, f = _model3d_job(job_id)
    png = glb.base_texture(f.read_bytes())
    if png is None:
        raise HTTPException(404, "Model không có texture màu")
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/gen/jobs/{job_id}/texture", dependencies=[Depends(local_only)])
async def api_model3d_texture_save(job_id: str, image: UploadFile = File(...)):
    """Lưu texture đã tô tay vào model.glb; bản trước lần tô đầu được giữ ở model_auto.glb để khôi phục."""
    j, f = _model3d_job(job_id)
    data = f.read_bytes()
    try:
        out = glb.set_base_texture(data, await image.read())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Không lưu được texture: {e}")
    backup = f.with_name("model_auto.glb")
    if not backup.exists():
        backup.write_bytes(data)
    f.write_bytes(out)
    j.outputs = {**j.outputs, "painted": True, "edited": True, "bytes": len(out)}
    gen._save()
    return {"ok": True, "bytes": len(out)}


@app.post("/api/gen/jobs/{job_id}/texture/reset", dependencies=[Depends(local_only)])
def api_model3d_texture_reset(job_id: str):
    j, f = _model3d_job(job_id)
    backup = f.with_name("model_auto.glb")
    if not backup.is_file():
        raise HTTPException(400, "Model này chưa được tô")
    f.write_bytes(backup.read_bytes())
    backup.unlink()
    j.outputs = {**j.outputs, "painted": False, "edited": True, "bytes": f.stat().st_size}
    gen._save()
    return {"ok": True}


@app.get("/api/gen/jobs/{job_id}/zip")
def api_gen_zip(job_id: str):
    j = _job(job_id)
    if j.status != "done":
        raise HTTPException(400, "Job chưa xong")
    data = export.generic_zip(j, gen.result_dir(j))
    held_part = f"_{slugify(j.held)}" if j.held else ""
    fname = f"{j.character}_{export.anim_name(j.action)}{held_part}.zip"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _parse_held_param(held: str | None) -> str | None:
    if held is None or held == "__all":
        return None
    return "" if held in ("", "__none") else slugify(held)


@app.get("/api/characters/{slug}/godot.zip")
def api_godot(slug: str, res_dir: str | None = None, held: str | None = None):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    held_filter = _parse_held_param(held)
    try:
        data = export.godot_zip(char, gen.list(char["slug"]), gen.result_dir, res_dir, held=held_filter)
    except ValueError as e:
        raise HTTPException(400, str(e))
    suffix = f"_{held_filter}" if held_filter else ""
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{char["slug"]}{suffix}_godot.zip"'})


@app.get("/api/characters/{slug}/unity.zip")
def api_unity(slug: str, held: str | None = None):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    held_filter = _parse_held_param(held)
    try:
        data = export.unity_zip(char, gen.list(char["slug"]), gen.result_dir, held=held_filter)
    except ValueError as e:
        raise HTTPException(400, str(e))
    suffix = f"_{held_filter}" if held_filter else ""
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{char["slug"]}{suffix}_unity.zip"'})


@app.get("/api/characters/{slug}/atlas.zip")
def api_atlas(slug: str, held: str | None = None):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    held_filter = _parse_held_param(held)
    try:
        data = export.atlas_zip(char, gen.list(char["slug"]), gen.result_dir, held=held_filter)
    except ValueError as e:
        raise HTTPException(400, str(e))
    suffix = f"_{held_filter}" if held_filter else ""
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{char["slug"]}{suffix}_atlas.zip"'})


# ---------------- Model 3D (để gắn xương, đổi vũ khí) ----------------

def _model3d_limits() -> dict:
    """Mức chất lượng dùng được theo VRAM của GPU đang chạy (máy này hoặc Colab)."""
    _, comfy = _current()
    hw, rep = _cached_scan(comfy)
    vram = float(hw.vram_gb or 0)
    group = next((g for g in rep.get("groups", []) if g["id"] == "model3d"), None)
    qualities = [{"key": k, "label": q["label"], "min_vram": q["min_vram"], "allowed": vram >= q["min_vram"]}
                 for k, q in model3d.QUALITIES.items()]
    blocked = not any(q["allowed"] for q in qualities)
    msg = ""
    if blocked:
        gpu_txt = f"GPU {vram:g} GB VRAM chưa đủ" if vram > 0 else "Không thấy GPU NVIDIA nên chưa đủ sức"
        msg = (f"{gpu_txt} để dựng model 3D (cần từ {model3d.MIN_VRAM} GB). Hãy dùng máy có "
               "card mạnh hơn (mở Sprite Studio của máy đó qua mạng LAN) hoặc chạy trên Google Colab.")
    elif not all(q["allowed"] for q in qualities):
        top = max(q["min_vram"] for q in qualities)
        msg = (f"GPU {vram:g} GB VRAM: mức cao hơn cần từ {top} GB, dùng được khi chạy trên card mạnh hơn "
               "hoặc Google Colab.")
    return {"vram": vram, "gpu": hw.gpus[0]["name"] if hw.gpus else "", "qualities": qualities,
            "blocked": blocked, "message": msg,
            "models_ready": bool(group and group["complete"]),
            "missing_models": [m["file"] for m in (group or {}).get("models", []) if not m["found"]]}


@app.get("/api/model3d/options")
def api_model3d_options():
    out = _model3d_limits()
    out.update(engines=[{"key": k, "label": v} for k, v in model3d.ENGINES.items()],
               sources=[{"key": k, "label": v} for k, v in model3d.SOURCES.items()],
               comfy_url=comfy_url())
    return out


class Model3DIn(BaseModel):
    engine: str = "pixal3d"
    quality: str = "game"
    src: str = "source"
    redo_pose: bool = False
    seed: int | None = None


@app.post("/api/characters/{slug}/model3d")
def api_model3d_submit(slug: str, body: Model3DIn):
    lim = _model3d_limits()
    q = next((q for q in lim["qualities"] if q["key"] == body.quality), None)
    if q and not q["allowed"]:
        raise HTTPException(400, lim["message"] or f"Mức này cần từ {q['min_vram']} GB VRAM")
    try:
        j = gen.submit_model3d(slugify(slug), body.engine, body.quality, body.src, body.redo_pose, body.seed)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return j.to_dict()


@app.get("/api/characters/{slug}/pose3d")
def api_pose3d_list(slug: str):
    """Các ảnh dáng chuẩn đã vẽ để dựng 3D (chữ T/chữ A, mặt trước/bên/sau)."""
    d = gen.lib.char_dir(slugify(slug))
    return [{"pose": pose, "side": "front"} for pose in ("tpose", "apose") if pose3d_path(d, pose).is_file()]


@app.get("/api/characters/{slug}/pose3d/{pose}/{side}")
def api_pose3d_image(slug: str, pose: str, side: str):
    if pose not in ("tpose", "apose", "source") or side not in ("front", "side", "back"):
        raise HTTPException(404)
    f = pose3d_path(gen.lib.char_dir(slugify(slug)), pose, side)
    if not f.is_file():
        raise HTTPException(404, "Chưa có ảnh này")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/animate")
def animate_page():
    return FileResponse(ROOT / "web" / "animate.html")


@app.get("/model3d")
def model3d_page():
    return FileResponse(ROOT / "web" / "model3d.html")


@app.get("/viewer")
def viewer_page():
    return FileResponse(ROOT / "web" / "viewer.html")


def main():
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 để máy khác trong mạng LAN vào được")
    ap.add_argument("--port", type=int, default=7860)
    a = ap.parse_args()
    uvicorn.run(app, host=a.host, port=a.port)


if __name__ == "__main__":
    main()
