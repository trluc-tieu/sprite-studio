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
from .generate import export, workflows
from .generate.jobs import GenQueue, edit_pose, pose_path, prev_pose_path, slugify

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="Sprite Studio")
app.add_middleware(GZipMiddleware, minimum_size=1024)   # đỡ chậm khi chạy qua đường truyền (Colab, LAN)
jobs = JobManager(config.DATA_DIR / "cache")


def local_only(request: Request):
    """Thao tác cài đặt chỉ cho phép từ chính máy chạy công cụ, không cho máy khác trong LAN."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(403, "Chỉ thao tác cài đặt được trên chính máy chạy Sprite Studio")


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
def api_gen_options():
    _, comfy = _current()
    hw, rep = _cached_scan(comfy)
    gpu = hw.gpus[0]["name"] if hw.gpus else ""
    return {
        "host": "colab" if _on_colab() else "local",
        "gpu": gpu,
        "support": rep["support"],
        "animation_ok": rep["animation_ok"],
        "ready": rep["ready"],
        "actions": [{"key": k, "label": v[0], "loop": v[1]} for k, v in workflows.ACTIONS.items()],
        "views": workflows.VIEWS,
        "item_actions": workflows.ITEM_ACTIONS,
        "library_dir": str(gen.lib.root.resolve()),
        "comfy_output": str(Path(comfy.root) / "output" / "sprite_studio") if comfy else None,
        "comfy_url": comfy_url(),
    }


def _on_colab() -> bool:
    import os
    return bool(os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU")) or Path("/content").is_dir()


class TranslateIn(BaseModel):
    text: str


@app.post("/api/translate")
def api_translate(body: TranslateIn):
    """Dịch mô tả (tiếng Việt...) sang tiếng Anh bằng Google Dịch (cần mạng). Mô hình tạo video hiểu tiếng Anh tốt nhất."""
    import httpx
    text = body.text.strip()
    if not text:
        return {"text": ""}
    if len(text) > 2000:
        raise HTTPException(400, "Mô tả quá dài (tối đa 2000 ký tự)")
    try:
        r = httpx.get("https://translate.googleapis.com/translate_a/single",
                      params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text}, timeout=15)
        r.raise_for_status()
        data = r.json()
        out = "".join(part[0] for part in data[0] if part and part[0])
        return {"text": out.strip(), "source_lang": data[2] if len(data) > 2 else None}
    except Exception:
        pass
    try:   # dự phòng: MyMemory (miễn phí, không cần khoá), coi nguồn là tiếng Việt
        r = httpx.get("https://api.mymemory.translated.net/get", params={"q": text[:500], "langpair": "vi|en"},
                      timeout=15)
        r.raise_for_status()
        out = r.json()["responseData"]["translatedText"]
        if out:
            return {"text": out.strip(), "source_lang": "vi"}
    except Exception:
        pass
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
    if not name.strip():
        raise HTTPException(400, "Cần đặt tên nhân vật")
    png = None
    if image is not None:
        raw = await image.read()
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
    elif not gen.lib.get_character(slugify(name)):
        raise HTTPException(400, "Nhân vật mới cần có ảnh")
    return gen.lib.save_character(name.strip(), subject.strip(), style, png, kind)


@app.delete("/api/characters/{slug}", dependencies=[Depends(local_only)])
def api_delete_character(slug: str):
    s = slugify(slug)
    if not gen.lib.get_character(s):
        raise HTTPException(404, "Không có nhân vật này")
    trash = gen.delete_character(s)
    return {"ok": True, "trash": str(trash) if trash else None}


@app.get("/api/characters/{slug}/image")
def api_character_image(slug: str):
    f = gen.lib.char_dir(slugify(slug)) / "source.png"
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)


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


@app.post("/api/gen/jobs")
def api_gen_submit(body: GenIn):
    if body.view not in workflows.VIEWS or body.style not in ("pixel", "hd") or not body.actions:
        raise HTTPException(400, "Thiếu hoặc sai tham số")
    try:
        js = gen.submit(body.character, body.actions, body.view, body.style, body.subject,
                        body.custom_motion, body.variants, body.seed, body.frames, body.use_pose,
                        body.smooth, body.hd_size, slugify(body.held) if body.held else "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return [j.to_dict() for j in js]


@app.get("/api/gen/jobs")
def api_gen_jobs(character: str | None = None, kind: str = "anim"):
    return [j.to_dict() for j in gen.list(character, kind)]


@app.get("/api/characters/{slug}/anims")
def api_char_anims(slug: str):
    """Animation dùng để xem tổng hợp: mỗi hành động một bản (đã chọn hoặc mới nhất)."""
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    out = []
    for action, j in gen.picked(char["slug"]).items():
        o = j.outputs
        out.append({"action": action, "label": workflows.ACTIONS.get(action, (action,))[0], "job": j.id,
                    "loop": j.loop, "fps": o.get("fps", 10), "frames": o.get("frames", []), "w": o.get("w"),
                    "h": o.get("h"), "chosen": j.chosen})
    return {"character": char, "anims": out}


class PoseIn(BaseModel):
    view: str
    seed: int | None = None
    held: str = ""


@app.post("/api/characters/{slug}/pose")
def api_pose(slug: str, body: PoseIn):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    try:
        j = gen.submit_pose(char["slug"], body.view, char["style"], char.get("subject", ""), body.seed,
                            slugify(body.held) if body.held else "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return j.to_dict()


@app.get("/api/characters/{slug}/pose")
def api_pose_image(slug: str, view: str, held: str = ""):
    f = pose_path(gen.lib.char_dir(slugify(slug)), view, slugify(held) if held else "")
    if not f.is_file():
        raise HTTPException(404, "Chưa có ảnh tư thế cho góc nhìn này")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


class PoseEditIn(BaseModel):
    view: str
    op: str          # flip | undo
    held: str = ""


@app.post("/api/characters/{slug}/pose/edit")
def api_pose_edit(slug: str, body: PoseEditIn):
    d = gen.lib.char_dir(slugify(slug))
    try:
        edit_pose(d, body.view, body.op, slugify(body.held) if body.held else "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/characters/{slug}/pose/info")
def api_pose_info(slug: str, view: str, held: str = ""):
    p = pose_path(gen.lib.char_dir(slugify(slug)), view, slugify(held) if held else "")
    return {"exists": p.is_file(), "has_prev": prev_pose_path(p).is_file()}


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


@app.delete("/api/gen/jobs/{job_id}", dependencies=[Depends(local_only)])
def api_gen_delete(job_id: str):
    gen.delete(_job(job_id).id)
    return {"ok": True}


@app.get("/api/gen/jobs/{job_id}/file/{name}")
def api_gen_file(job_id: str, name: str):
    if not re.fullmatch(r"(sheet\.png|sheet\.json|preview\.gif|pose\.png|f\d{2,3}\.png)", name):
        raise HTTPException(404)
    j = _job(job_id)
    f = gen.result_dir(j) / name
    if not f.is_file():
        raise HTTPException(404)
    # kết quả đã xong thì không đổi nữa: cho trình duyệt nhớ, khỏi tải lại qua mạng mỗi lần làm mới
    cache = "public, max-age=86400" if j.status == "done" else "no-store"
    return FileResponse(f, headers={"Cache-Control": cache})


@app.get("/api/gen/jobs/{job_id}/zip")
def api_gen_zip(job_id: str):
    j = _job(job_id)
    if j.status != "done":
        raise HTTPException(400, "Job chưa xong")
    data = export.generic_zip(j, gen.result_dir(j))
    fname = f"{j.character}_{export.anim_name(j.action)}.zip"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.get("/api/characters/{slug}/godot.zip")
def api_godot(slug: str, res_dir: str | None = None):
    char = gen.lib.get_character(slugify(slug))
    if not char:
        raise HTTPException(404, "Không có nhân vật này")
    try:
        data = export.godot_zip(char, gen.list(char["slug"]), gen.result_dir, res_dir)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{char["slug"]}_godot.zip"'})


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/animate")
def animate_page():
    return FileResponse(ROOT / "web" / "animate.html")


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
