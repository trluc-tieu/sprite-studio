"""Hàng đợi tạo animation: mỗi job là một hành động của một nhân vật, chạy lần lượt trên ComfyUI."""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from . import workflows
from .comfy_client import ComfyClient, ComfyError

ACTIVE = ("queued", "submitting", "waiting", "running", "saving")


def slugify(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_").lower()
    return t or "nhan_vat"


@dataclass
class GenJob:
    id: str
    character: str                  # slug
    action: str
    view: str
    style: str                      # pixel | hd
    seed: int
    subject: str
    custom_motion: str = ""
    loop: bool = True
    frames: int = 33
    status: str = "queued"
    position: int | None = None
    prompt_id: str | None = None
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    error: str | None = None
    chosen: bool = False
    outputs: dict = field(default_factory=dict)   # sheet, json, gif, frames[], fps, w, h, count

    def to_dict(self):
        return asdict(self)


class Library:
    """Lưu nhân vật và kết quả trong data/library/<nhân vật>/."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def char_dir(self, slug: str) -> Path:
        return self.root / slug

    def characters(self) -> list[dict]:
        out = []
        for f in sorted(self.root.glob("*/character.json")):
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                pass
        return out

    def get_character(self, slug: str) -> dict | None:
        f = self.char_dir(slug) / "character.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None

    def save_character(self, name: str, subject: str, style: str, image: bytes | None) -> dict:
        slug = slugify(name)
        d = self.char_dir(slug)
        d.mkdir(parents=True, exist_ok=True)
        info = self.get_character(slug) or {"slug": slug, "created": time.time()}
        info.update(name=name, subject=subject, style=style)
        if image:
            (d / "source.png").write_bytes(image)
            info["has_image"] = True
        (d / "character.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        return info


class GenQueue:
    def __init__(self, data_dir: Path, comfy_url_fn, model_files_fn, poll: float = 2.0):
        self.data_dir = data_dir
        self.cache_dir = data_dir / "cache"
        self.lib = Library(data_dir / "library")
        self.index = data_dir / "jobs.json"
        self.comfy_url_fn = comfy_url_fn          # () -> url | None
        self.model_files_fn = model_files_fn      # () -> {id: filename}
        self.poll = poll
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.jobs: dict[str, GenJob] = {}
        self._load()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    # ---------- lưu trữ ----------
    def _load(self):
        if self.index.is_file():
            try:
                for d in json.loads(self.index.read_text(encoding="utf-8")):
                    j = GenJob(**d)
                    if j.status in ACTIVE:      # máy chủ tắt giữa chừng: chạy lại từ đầu
                        j.status, j.prompt_id, j.position = "queued", None, None
                    self.jobs[j.id] = j
            except Exception:
                pass

    def _save(self):
        with self.lock:
            data = [j.to_dict() for j in self.jobs.values()]
        self.index.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.index.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.index)

    # ---------- thao tác ----------
    def submit(self, character: str, actions: list[str], view: str, style: str, subject: str,
               custom_motion: str, variants: int, seed: int | None, frames: int = 33) -> list[GenJob]:
        if not self.lib.get_character(character):
            raise ValueError("Chưa có nhân vật này")
        if frames < 9 or frames > 81 or (frames - 1) % 4:
            raise ValueError("Số frame video phải dạng 4n+1, từ 9 đến 81")
        out = []
        base_seed = seed if seed is not None else int(time.time() * 1000) % 2**31
        with self.lock:
            for a in actions:
                if a not in workflows.ACTIONS:
                    raise ValueError(f"Hành động không hợp lệ: {a}")
                for v in range(max(1, min(variants, 4))):
                    j = GenJob(id=uuid.uuid4().hex[:10], character=character, action=a, view=view,
                               style=style, seed=base_seed + v * 7919, subject=subject,
                               custom_motion=custom_motion, loop=workflows.ACTIONS[a][1], frames=frames)
                    self.jobs[j.id] = j
                    out.append(j)
        self._save()
        self.wake.set()
        return out

    def cancel(self, job_id: str):
        with self.lock:
            j = self.jobs.get(job_id)
            if not j or j.status not in ACTIVE:
                return
            prev, j.status, j.finished = j.status, "cancelled", time.time()
        url = self.comfy_url_fn()
        if url and j.prompt_id:
            c = ComfyClient(url)
            try:
                c.delete_from_queue(j.prompt_id)
                if prev == "running":
                    c.interrupt()
            except Exception:
                pass
        self._save()

    def set_chosen(self, job_id: str, chosen: bool):
        with self.lock:
            j = self.jobs[job_id]
            j.chosen = chosen
            if chosen:   # mỗi hành động của một nhân vật chỉ chọn một bản
                for o in self.jobs.values():
                    if o.id != j.id and o.character == j.character and o.action == j.action:
                        o.chosen = False
        self._save()

    def delete(self, job_id: str):
        self.cancel(job_id)
        with self.lock:
            j = self.jobs.pop(job_id, None)
        if j:
            d = self.result_dir(j)
            if d.is_dir():
                for f in d.iterdir():
                    f.unlink()
                d.rmdir()
        self._save()

    def result_dir(self, j: GenJob) -> Path:
        return self.lib.char_dir(j.character) / "results" / j.id

    def list(self, character: str | None = None) -> list[GenJob]:
        with self.lock:
            js = [j for j in self.jobs.values() if character is None or j.character == character]
        return sorted(js, key=lambda j: j.created, reverse=True)

    # ---------- chạy ----------
    def _next(self) -> GenJob | None:
        with self.lock:
            queued = sorted((j for j in self.jobs.values() if j.status == "queued"), key=lambda j: j.created)
            for i, j in enumerate(queued):
                j.position = i
            return queued[0] if queued else None

    def _worker(self):
        while True:
            j = self._next()
            if not j:
                self.wake.wait(5)
                self.wake.clear()
                continue
            url = self.comfy_url_fn()
            if not url:
                j.error = "ComfyUI chưa chạy. Hãy mở ComfyUI, job sẽ tự chạy tiếp."
                time.sleep(10)
                continue
            j.error = None
            try:
                self._run(j, ComfyClient(url))
            except Exception as e:
                if j.status != "cancelled":
                    j.status, j.error, j.finished = "error", str(e), time.time()
            self._save()

    def _run(self, j: GenJob, c: ComfyClient):
        j.status, j.started = "submitting", time.time()
        src = self.lib.char_dir(j.character) / "source.png"
        image = c.upload_image(src.read_bytes(), f"{j.character}.png")
        tpl = workflows.load_template(self.cache_dir, j.style, j.loop)
        prefix = f"sprite_studio/{j.character}/{j.action.split()[0].replace('/', '')}_{j.id}"
        g = workflows.build(tpl, image=image, subject=j.subject, action=j.action, view=j.view,
                            custom_motion=j.custom_motion, style=j.style, seed=j.seed, prefix=prefix,
                            model_files=self.model_files_fn(), frames=j.frames)
        if j.status == "cancelled":
            return
        j.prompt_id = c.queue(g)
        j.status = "waiting"
        self._save()
        while True:
            if j.status == "cancelled":
                return
            h = c.history(j.prompt_id)
            if h:
                st = h.get("status", {})
                if st.get("status_str") == "error":
                    msgs = [m[1].get("exception_message", "") for m in st.get("messages", [])
                            if m[0] == "execution_error"]
                    raise ComfyError("ComfyUI báo lỗi khi chạy: " + ("; ".join(msgs) or "không rõ"))
                if st.get("completed", True):
                    break
            pos = c.queue_position(j.prompt_id)
            j.position = pos
            if pos == 0:
                j.status = "running"
            time.sleep(self.poll)
        j.status = "saving"
        j.outputs = self._collect(j, c, h)
        j.status, j.finished, j.position = "done", time.time(), None

    def _collect(self, j: GenJob, c: ComfyClient, h: dict) -> dict:
        """Tải sprite sheet, JSON, GIF và từng frame từ thư mục output của ComfyUI về thư viện."""
        sheet_ref = None
        for out in h.get("outputs", {}).values():
            for im in out.get("images", []):
                if "_sheet" in im["filename"] and im["filename"].endswith(".png"):
                    sheet_ref = im
        if not sheet_ref:
            raise ComfyError("Không thấy sprite sheet trong kết quả của ComfyUI")
        base = re.sub(r"_sheet(_x\d+)?\.png$", "", sheet_ref["filename"])
        sub = sheet_ref.get("subfolder", "")
        d = self.result_dir(j)
        d.mkdir(parents=True, exist_ok=True)

        def fetch(name: str, local: str) -> bool:
            try:
                (d / local).write_bytes(c.view(name, sub))
                return True
            except httpx.HTTPStatusError:
                return False

        fetch(f"{base}_sheet.png", "sheet.png")
        fetch(f"{base}_sheet.json", "sheet.json")
        has_gif = fetch(f"{base}.gif", "preview.gif") or fetch(f"{base}_x8.gif", "preview.gif")
        frames = []
        for i in range(200):
            if not fetch(f"{base}_f{i:02d}.png", f"f{i:02d}.png"):
                break
            frames.append(f"f{i:02d}.png")
        meta = json.loads((d / "sheet.json").read_text(encoding="utf-8")) if (d / "sheet.json").is_file() else {}
        fr = list(meta.get("frames", {}).values())
        dur = fr[0]["duration"] if fr else 100
        w = fr[0]["frame"]["w"] if fr else None
        h_ = fr[0]["frame"]["h"] if fr else None
        return {"sheet": "sheet.png", "json": "sheet.json" if meta else None,
                "gif": "preview.gif" if has_gif else None, "frames": frames, "count": len(frames),
                "fps": round(1000 / dur, 2) if dur else 10, "w": w, "h": h_}
