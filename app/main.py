"""Sprite Studio: máy chủ web. Chạy: python -m app.main (mặc định mở cổng 7860 cho cả mạng LAN)."""
from __future__ import annotations

import argparse
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .setup import detect, scan as scanner
from .setup.installer import JobManager

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="Sprite Studio")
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


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


def main():
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 để máy khác trong mạng LAN vào được")
    ap.add_argument("--port", type=int, default=7860)
    a = ap.parse_args()
    uvicorn.run(app, host=a.host, port=a.port)


if __name__ == "__main__":
    main()
