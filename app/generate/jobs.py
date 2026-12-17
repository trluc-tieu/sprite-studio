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

from . import post, workflows
from .comfy_client import ComfyClient, ComfyError

ACTIVE = ("queued", "submitting", "waiting", "running", "saving")


class Cancelled(Exception):
    pass


def _is_ours(prompt: dict) -> bool:
    """Lượt do Sprite Studio gửi: node lưu có filename_prefix bắt đầu bằng sprite_studio/."""
    for n in prompt.values():
        pre = n.get("inputs", {}).get("filename_prefix") if isinstance(n, dict) else None
        if isinstance(pre, str) and pre.startswith("sprite_studio/"):
            return True
    return False


def _drop_prompt(c: ComfyClient, prompt_id: str, running: bool | None = None) -> None:
    """Gỡ một lượt khỏi hàng đợi ComfyUI; nếu nó đang chạy thì dừng luôn."""
    if running is None:
        running = c.queue_position(prompt_id) == 0
    c.delete_from_queue(prompt_id)
    if running:
        c.interrupt(prompt_id)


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
    kind: str = "anim"              # anim | pose (vẽ lại tư thế/góc nhìn trước khi tạo animation)
    use_pose: bool = True           # animation bắt đầu từ ảnh tư thế đã chuẩn bị thay vì ảnh gốc
    smooth: str = "normal"          # normal | smooth | very_smooth
    hd_size: int = 384
    held: str = ""                  # slug vật phẩm nhân vật cầm trên tay ("" = không cầm)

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

    def save_character(self, name: str, subject: str, style: str, image: bytes | None,
                       kind: str = "character") -> dict:
        slug = slugify(name)
        d = self.char_dir(slug)
        d.mkdir(parents=True, exist_ok=True)
        info = self.get_character(slug) or {"slug": slug, "created": time.time()}
        info.update(name=name, subject=subject, style=style, kind=kind)
        if image:
            (d / "source.png").write_bytes(image)
            info["has_image"] = True
            poses = d / "poses"          # ảnh gốc đổi: các ảnh tư thế cũ không còn đúng
            if poses.is_dir():
                for f in poses.glob("*.png"):
                    f.unlink()
        (d / "character.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        return info


    def delete_character(self, slug: str, jobs: list[dict] | None = None) -> Path | None:
        """Chuyển thư mục nhân vật vào data/trash/<tên>_<thời gian>/ (lỡ tay còn lấy lại được)."""
        import shutil
        d = self.char_dir(slug)
        if not (d.is_dir() and d.resolve().parent == self.root.resolve()):
            return None
        trash = self.root.parent / "trash" / f"{slug}_{time.strftime('%Y%m%d-%H%M%S')}"
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(trash))
        if jobs is not None:
            (trash / "jobs.json").write_text(json.dumps(jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        return trash


POSE_VERSION = 2   # tăng khi đổi cách tạo ảnh tư thế: ảnh cũ sẽ được tạo lại


def pose_path(char_dir: Path, view: str, held: str = "") -> Path:
    tail = f"__cam_{slugify(held)}" if held else ""
    return char_dir / "poses" / f"{slugify(view)}{tail}.v{POSE_VERSION}.png"


def prev_pose_path(pose: Path) -> Path:
    return pose.with_name(pose.stem + "_prev.png")


def edit_pose(char_dir: Path, view: str, op: str, held: str = "") -> None:
    """op='flip': lật ngang (nhân vật quay sai hướng); op='undo': đổi chỗ với bản vẽ trước."""
    from PIL import Image
    p = pose_path(char_dir, view, held)
    if not p.is_file():
        raise ValueError("Chưa có ảnh tư thế cho góc nhìn này")
    if op == "flip":
        Image.open(p).transpose(Image.FLIP_LEFT_RIGHT).save(p)
    elif op == "undo":
        prev = prev_pose_path(p)
        if not prev.is_file():
            raise ValueError("Không có bản vẽ trước")
        cur = p.read_bytes()
        p.write_bytes(prev.read_bytes())
        prev.write_bytes(cur)
    else:
        raise ValueError("Thao tác không hợp lệ")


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
    def submit_pose(self, character: str, view: str, style: str, subject: str, seed: int | None = None,
                    held: str = "") -> GenJob:
        if not self.lib.get_character(character):
            raise ValueError("Chưa có nhân vật này")
        if view not in workflows.VIEW_TEXT:
            raise ValueError("Góc nhìn này không cần chuẩn bị tư thế")
        self._check_held(held)
        j = GenJob(id=uuid.uuid4().hex[:10], character=character, action="pose", view=view, style=style,
                   seed=seed if seed is not None else int(time.time() * 1000) % 2**31, subject=subject,
                   kind="pose", loop=False, held=held)
        with self.lock:
            self.jobs[j.id] = j
        self._save()
        self.wake.set()
        return j

    def _check_held(self, held: str) -> None:
        if held:
            it = self.lib.get_character(held)
            if not it or it.get("kind") != "item":
                raise ValueError("Không có vật phẩm này")

    def delete_character(self, slug: str) -> Path | None:
        """Xoá nhân vật/vật phẩm cùng mọi kết quả (chuyển vào data/trash); huỷ các lượt đang chờ của nó."""
        for j in [j for j in self.jobs.values() if j.character == slug]:
            self.cancel(j.id)
        with self.lock:
            removed = [self.jobs.pop(k).to_dict() for k in [k for k, j in self.jobs.items() if j.character == slug]]
        trash = self.lib.delete_character(slug, removed)
        self._save()
        return trash

    def submit(self, character: str, actions: list[str], view: str, style: str, subject: str,
               custom_motion: str, variants: int, seed: int | None, frames: int = 33,
               use_pose: bool = True, smooth: str = "normal", hd_size: int = 384, held: str = "") -> list[GenJob]:
        if smooth not in workflows.SMOOTHNESS:
            raise ValueError("Độ mượt không hợp lệ")
        if hd_size not in workflows.HD_SIZES:
            raise ValueError("Kích thước HD không hợp lệ")
        if smooth == "very_smooth":
            frames = max(frames, 49)     # đủ khung video để chọn x3 frame sprite
        char = self.lib.get_character(character)
        if not char:
            raise ValueError("Chưa có nhân vật này")
        if char.get("kind") == "item":           # vật phẩm: giữ nguyên ảnh gốc, không cầm gì
            view, use_pose, held = "keep facing direction", False, ""
        self._check_held(held)
        if held:
            use_pose = True                       # cầm vật phẩm: phải vẽ tư thế có vật phẩm trên tay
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
                               custom_motion=custom_motion, loop=workflows.ACTIONS[a][1], frames=frames,
                               use_pose=use_pose and view in workflows.VIEW_TEXT, smooth=smooth, hd_size=hd_size,
                               held=held if view in workflows.VIEW_TEXT else "")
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
            j.status, j.finished = "cancelled", time.time()
        url = self.comfy_url_fn()
        if url and j.prompt_id:
            try:
                _drop_prompt(ComfyClient(url), j.prompt_id)
            except Exception:
                pass
        self._save()

    def _set_status(self, j: GenJob, status: str) -> None:
        """Đổi trạng thái, trừ khi người dùng đã huỷ (không để luồng chạy ghi đè 'cancelled')."""
        with self.lock:
            if j.status == "cancelled":
                raise Cancelled()
            j.status = status

    def clean_comfy_queue(self, c: ComfyClient) -> int:
        """Gỡ khỏi hàng đợi ComfyUI các lượt do Sprite Studio gửi mà không còn job nào chờ
        (job đã huỷ/xoá, hoặc còn sót lại khi Sprite Studio khởi động lại). Trả về số lượt đã gỡ."""
        with self.lock:
            live = {j.prompt_id for j in self.jobs.values() if j.status in ACTIVE and j.prompt_id}
        n = 0
        for pid, running, prompt in c.queue_items():
            if pid in live or not _is_ours(prompt):
                continue
            _drop_prompt(c, pid, running)
            n += 1
        return n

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

    def picked(self, character: str) -> dict[str, GenJob]:
        """Mỗi hành động: bản đã chọn, nếu chưa chọn thì bản xong gần nhất."""
        out: dict[str, GenJob] = {}
        for j in sorted(self.list(character), key=lambda j: j.created):
            if j.status == "done" and (j.action not in out or j.chosen or not out[j.action].chosen):
                out[j.action] = j
        return out

    def result_dir(self, j: GenJob) -> Path:
        return self.lib.char_dir(j.character) / "results" / j.id

    def list(self, character: str | None = None, kind: str | None = "anim") -> list[GenJob]:
        with self.lock:
            js = [j for j in self.jobs.values() if (character is None or j.character == character)
                  and (kind is None or j.kind == kind)]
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

    def _wait(self, j: GenJob, c: ComfyClient, prompt: dict) -> dict:
        """Gửi workflow lên ComfyUI và chờ xong; trả về mục history."""
        pid = c.queue(prompt)
        j.prompt_id = pid
        if j.status == "cancelled":          # huỷ đúng lúc đang gửi: gỡ ngay lượt vừa gửi
            _drop_prompt(c, pid)
            raise Cancelled()
        self._set_status(j, "waiting")
        self._save()
        cleaned = False
        while True:
            if j.status == "cancelled":
                raise Cancelled()
            h = c.history(j.prompt_id)
            if h:
                st = h.get("status", {})
                if st.get("status_str") == "error":
                    msgs = [m[1].get("exception_message", "") for m in st.get("messages", [])
                            if m[0] == "execution_error"]
                    raise ComfyError("ComfyUI báo lỗi khi chạy: " + ("; ".join(msgs) or "không rõ"))
                if st.get("completed", True):
                    return h
            pos = c.queue_position(j.prompt_id)
            if pos and pos > 0 and not cleaned:   # đang đứng sau ai? gỡ lượt cũ bị bỏ rơi một lần
                cleaned = True
                try:
                    if self.clean_comfy_queue(c):
                        pos = c.queue_position(j.prompt_id)
                except Exception:
                    pass
            j.position = pos
            if pos == 0:
                self._set_status(j, "running")
            time.sleep(self.poll)

    def _make_pose(self, j: GenJob, c: ComfyClient, seed: int) -> Path:
        """Vẽ lại nhân vật đúng góc nhìn, dáng đứng tự nhiên; lưu vào poses/<góc nhìn>.png."""
        src = self.lib.char_dir(j.character) / "source.png"
        plain = pose_path(self.lib.char_dir(j.character), j.view)
        # cầm vật phẩm: vẽ từ tư thế không cầm (đã đúng góc nhìn) nếu có, chỉ thêm vật phẩm vào tay
        first = plain if j.held and plain.is_file() else src
        image = c.upload_image(first.read_bytes(), f"{j.character}.png")
        item_image, item_desc = "", ""
        if j.held:
            it = self.lib.get_character(j.held) or {}
            item_image = c.upload_image((self.lib.char_dir(j.held) / "source.png").read_bytes(), f"{j.held}.png")
            item_desc = it.get("subject") or it.get("name") or "the item"
        g = workflows.build_pose(workflows.load_edit_template(j.style), image=image, view=j.view, style=j.style,
                                 seed=seed, prefix=f"sprite_studio/{j.character}/pose_{j.id}",
                                 model_files=self.model_files_fn(), backdrop=post.pick_backdrop(src),
                                 item_image=item_image, item_desc=item_desc)
        h = self._wait(j, c, g)
        imgs = [im for out in h.get("outputs", {}).values() for im in out.get("images", [])]
        ref = next((im for im in imgs if "_raw" not in im["filename"]), None)
        raw = next((im for im in imgs if "_raw" in im["filename"]), None)
        if not ref:
            raise ComfyError("Không thấy ảnh tư thế trong kết quả của ComfyUI")
        base = re.sub(r"(_x\d+)?\.png$", "", ref["filename"])
        data = c.view(base + ".png", ref.get("subfolder", ""))
        out = pose_path(self.lib.char_dir(j.character), j.view, j.held)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.is_file():                    # giữ bản trước để quay lại nếu bản mới tệ hơn
            prev_pose_path(out).write_bytes(out.read_bytes())
        out.write_bytes(data)
        try:
            if raw:
                rp = out.with_name(out.stem + "_raw.png")
                rp.write_bytes(c.view(re.sub(r"(_x\d+)?\.png$", "", raw["filename"]) + ".png",
                                      raw.get("subfolder", "")))
                post.merge_pose(out, rp)
                rp.unlink()
            post.fill_small_holes(out)
        except Exception:  # noqa: BLE001 - xử lý thêm hỏng thì vẫn dùng ảnh của ComfyUI
            pass
        if raw:   # bản cắt chưa thu gọn khung (xem build_pose)
            post.trim_resize(out, long_side=768, margin=8)
        return out

    def _run(self, j: GenJob, c: ComfyClient):
        j.started = time.time()
        try:
            self._set_status(j, "submitting")
            if j.kind == "pose":
                p = self._make_pose(j, c, j.seed)
                d = self.result_dir(j)
                d.mkdir(parents=True, exist_ok=True)
                (d / "pose.png").write_bytes(p.read_bytes())
                j.outputs = {"image": "pose.png"}
                j.status, j.finished, j.position = "done", time.time(), None
                return
            start = self.lib.char_dir(j.character) / "source.png"
            if j.use_pose:
                start = pose_path(self.lib.char_dir(j.character), j.view, j.held)
                if not start.is_file():          # chưa có ảnh tư thế cho góc nhìn này: tạo trước
                    start = self._make_pose(j, c, j.seed)
                    self._set_status(j, "submitting")
            image = c.upload_image(start.read_bytes(), f"{j.character}_{slugify(j.view)}.png")
            tpl = workflows.load_template(j.style, j.loop)
            prefix = f"sprite_studio/{j.character}/{slugify(j.action)}_{j.id}"
            g = workflows.build(tpl, image=image, subject=j.subject, action=j.action, view=j.view,
                                custom_motion=j.custom_motion, style=j.style, seed=j.seed, prefix=prefix,
                                model_files=self.model_files_fn(), frames=j.frames, smooth=j.smooth,
                                hd_size=j.hd_size, backdrop=post.pick_backdrop(start), held=self._held_desc(j))
            h = self._wait(j, c, g)
            self._set_status(j, "saving")
        except Cancelled:
            return
        j.outputs = self._collect(j, c, h)
        d = self.result_dir(j)
        raws = self._collect_raw(j, c, h) if j.style == "hd" else []
        try:
            if j.style == "hd":
                st = post.finish_hd(d, j.outputs["frames"], raws, j.loop, j.hd_size)
            else:
                st = post.stabilize_result(d, j.outputs["frames"], j.loop, gif_scale=8)
            if st:
                j.outputs.update(w=st["w"], h=st["h"])
            info = " ".join(str(t) for out in h.get("outputs", {}).values() for t in out.get("text", []))
            fps = workflows.real_fps(info, j.action, j.outputs.get("fps", 10))
            if fps != j.outputs.get("fps"):
                post.set_fps(d, j.outputs["frames"], fps, gif_scale=8 if j.style == "pixel" else 1)
                j.outputs["fps"] = fps
        except Exception as e:  # noqa: BLE001 - xử lý thêm hỏng thì vẫn giữ kết quả gốc
            j.outputs["post_error"] = str(e)
        finally:
            for r in raws:
                (d / r).unlink(missing_ok=True)
        j.status, j.finished, j.position = "done", time.time(), None

    def _held_desc(self, j: GenJob) -> str:
        if not j.held:
            return ""
        it = self.lib.get_character(j.held) or {}
        return it.get("subject") or it.get("name") or "an item"

    def _collect_raw(self, j: GenJob, c: ComfyClient, h: dict) -> list[str]:
        """Tải các frame thô (còn nền) của bản HD, theo thứ tự."""
        refs = sorted((im for out in h.get("outputs", {}).values() for im in out.get("images", [])
                       if "_raw_" in im["filename"]), key=lambda im: im["filename"])
        names = []
        try:
            for i, im in enumerate(refs):
                name = f"raw{i:02d}.png"
                (self.result_dir(j) / name).write_bytes(c.view(im["filename"], im.get("subfolder", "")))
                names.append(name)
        except Exception:  # noqa: BLE001
            return names if len(names) == len(refs) else []
        return names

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
