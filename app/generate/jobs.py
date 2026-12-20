"""Hàng đợi tạo animation: mỗi job là một hành động của một nhân vật, chạy lần lượt trên ComfyUI."""
from __future__ import annotations

import io
import json
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from . import glb, model3d, post, workflows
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
    grip: str = "auto"              # auto | two_hands | right_hand | left_hand
    variants: int = 1               # số bản tư thế vẽ thử (job kind=pose)
    engine: str = ""                # job kind=model3d: pixal3d | trellis2
    quality: str = ""               # job kind=model3d: game | balanced | detail
    src: str = ""                   # job kind=model3d: tpose | apose | source (ảnh đầu vào)
    views: str = "front"            # job kind=model3d: front | four (thêm mặt bên, mặt sau do AI vẽ)

    def to_dict(self):
        return asdict(self)


class Library:
    """Lưu nhân vật và kết quả trong data/library/<nhân vật>/."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    @property
    def trash_dir(self) -> Path:
        return self.root.parent / "trash"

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
            self._set_image(slug, image, kind)
            info["has_image"] = True
        (d / "character.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        return info

    def _set_image(self, slug: str, image: bytes, kind: str) -> None:
        import shutil
        d = self.char_dir(slug)
        (d / "source.png").write_bytes(image)
        poses = d / "poses"          # ảnh gốc đổi: các ảnh tư thế cũ không còn đúng
        if poses.is_dir():
            for f in poses.iterdir():
                shutil.rmtree(f) if f.is_dir() else f.unlink()
        if kind == "item":           # ảnh vật phẩm đổi: xoá các ảnh tư thế nhân vật đang cầm vật phẩm này
            for f in self.root.glob(f"*/poses/*__cam_{slug}*"):
                shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)

    def replace_image(self, slug: str, png: bytes) -> None:
        """Thay ảnh gốc (sau khi sửa tạo hình), giữ bản cũ trong history/ để hoàn tác."""
        d = self.char_dir(slug)
        src = d / "source.png"
        if src.is_file():
            hist = d / "history"
            hist.mkdir(exist_ok=True)
            (hist / f"{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}.png").write_bytes(src.read_bytes())
        self._set_image(slug, png, (self.get_character(slug) or {}).get("kind", "character"))

    def undo_image(self, slug: str) -> bool:
        hist = self.char_dir(slug) / "history"
        olds = sorted(hist.glob("*.png")) if hist.is_dir() else []
        if not olds:
            return False
        last = olds[-1]
        data = last.read_bytes()
        last.unlink()
        self._set_image(slug, data, (self.get_character(slug) or {}).get("kind", "character"))
        return True

    def delete_character(self, slug: str, jobs: list[dict] | None = None) -> Path | None:
        """Chuyển thư mục nhân vật vào data/trash/<tên>_<thời gian>/ (lỡ tay còn lấy lại được)."""
        import shutil
        d = self.char_dir(slug)
        if not (d.is_dir() and d.resolve().parent == self.root.resolve()):
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        trash = self.trash_dir / f"{slug}_{stamp}"
        while trash.exists():
            trash = self.trash_dir / f"{slug}_{stamp}_{uuid.uuid4().hex[:4]}"
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(trash))
        if jobs is not None:
            (trash / "jobs.json").write_text(json.dumps(jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        return trash

    def _trash_entry_dir(self, trash_id: str) -> Path:
        if not trash_id or "/" in trash_id or "\\" in trash_id or ".." in trash_id:
            raise ValueError("Mã thùng rác không hợp lệ")
        d = self.trash_dir / trash_id
        if not (d.is_dir() and self.trash_dir.is_dir() and d.resolve().parent == self.trash_dir.resolve()):
            raise ValueError("Không tìm thấy mục này trong thùng rác")
        return d

    def list_trash(self) -> list[dict]:
        """Danh sách nhân vật/vật phẩm đang nằm trong data/trash (mới xoá đứng trước)."""
        if not self.trash_dir.is_dir():
            return []
        out = []
        for f in self.trash_dir.glob("*/character.json"):
            try:
                d = f.parent
                info = json.loads(f.read_text(encoding="utf-8"))
                jf = d / "jobs.json"
                jlist = json.loads(jf.read_text(encoding="utf-8")) if jf.is_file() else []
                anim_count = sum(1 for j in jlist if j.get("kind", "anim") == "anim" and j.get("status") == "done")
                out.append({
                    "id": d.name,
                    "slug": info.get("slug") or slugify(info.get("name", d.name)),
                    "name": info.get("name") or d.name,
                    "kind": info.get("kind", "character"),
                    "style": info.get("style", "pixel"),
                    "subject": info.get("subject", ""),
                    "deleted_at": d.stat().st_mtime,
                    "anim_count": anim_count,
                })
            except Exception:
                pass
        return sorted(out, key=lambda x: x["deleted_at"], reverse=True)

    def purge_trash(self, trash_id: str) -> None:
        """Xoá hẳn một mục khỏi thùng rác."""
        import shutil
        d = self._trash_entry_dir(trash_id)
        shutil.rmtree(d)


POSE_VERSION = 2   # tăng khi đổi cách tạo ảnh tư thế: ảnh cũ sẽ được tạo lại


def pose_path(char_dir: Path, view: str, held: str = "", grip: str = "auto") -> Path:
    tail = ""
    if held:
        tail = f"__cam_{slugify(held)}"
        if grip and grip != "auto":
            tail += f"__{slugify(grip)}"
    return char_dir / "poses" / f"{slugify(view)}{tail}.v{POSE_VERSION}.png"


def pose_candidates_dir(char_dir: Path, view: str, held: str = "", grip: str = "auto") -> Path:
    p = pose_path(char_dir, view, held, grip)
    return p.with_name(p.name[:-len(".png")] + "_cands")


def pick_pose(char_dir: Path, view: str, held: str, grip: str, name: str) -> None:
    """Dùng một bản tư thế đã vẽ thử làm tư thế hiện tại (giữ bản cũ để Dùng bản trước)."""
    if not re.fullmatch(r"c\d{1,2}\.png", name):
        raise ValueError("Bản tư thế không hợp lệ")
    src = pose_candidates_dir(char_dir, view, held, grip) / name
    if not src.is_file():
        raise ValueError("Không có bản tư thế này")
    p = pose_path(char_dir, view, held, grip)
    if p.is_file():
        prev_pose_path(p).write_bytes(p.read_bytes())
    p.write_bytes(src.read_bytes())


def pose3d_path(char_dir: Path, pose: str, side: str = "front") -> Path:
    """Ảnh dáng chuẩn (chữ T/chữ A, tay không) để dựng model 3D gắn xương; side = front | side | back."""
    return char_dir / "poses" / f"{pose}_3d_{side}.png"


def prev_pose_path(pose: Path) -> Path:
    return pose.with_name(pose.stem + "_prev.png")


def edit_pose(char_dir: Path, view: str, op: str, held: str = "", grip: str = "auto") -> None:
    """op='flip': lật ngang (nhân vật quay sai hướng); op='undo': đổi chỗ với bản vẽ trước."""
    from PIL import Image
    p = pose_path(char_dir, view, held, grip)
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
                known = set(GenJob.__dataclass_fields__)
                for d in json.loads(self.index.read_text(encoding="utf-8")):
                    j = GenJob(**{k: v for k, v in d.items() if k in known})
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
                    held: str = "", grip: str = "auto", variants: int = 3) -> GenJob:
        if not self.lib.get_character(character):
            raise ValueError("Chưa có nhân vật này")
        if view not in workflows.VIEW_TEXT and not (held and view == "keep facing direction"):
            raise ValueError("Góc nhìn này không cần chuẩn bị tư thế")
        if grip not in workflows.GRIPS:
            raise ValueError("Kiểu cầm không hợp lệ")
        self._check_held(held)
        j = GenJob(id=uuid.uuid4().hex[:10], character=character, action="pose", view=view, style=style,
                   seed=seed if seed is not None else int(time.time() * 1000) % 2**31, subject=subject,
                   kind="pose", loop=False, held=held, grip=grip if held else "auto",
                   variants=max(1, min(variants, 4)))
        with self.lock:
            self.jobs[j.id] = j
        self._save()
        self.wake.set()
        return j

    def submit_edit(self, character: str, instruction: str, variants: int = 2, seed: int | None = None) -> GenJob:
        char = self.lib.get_character(character)
        if not char:
            raise ValueError("Chưa có nhân vật này")
        if not instruction.strip():
            raise ValueError("Hãy mô tả chỗ cần sửa")
        j = GenJob(id=uuid.uuid4().hex[:10], character=character, action="edit", view="keep facing direction",
                   style=char.get("style", "hd"), subject=char.get("subject", ""),
                   seed=seed if seed is not None else int(time.time() * 1000) % 2**31,
                   kind="edit", loop=False, custom_motion=instruction.strip()[:500], variants=max(1, min(variants, 4)))
        with self.lock:
            self.jobs[j.id] = j
        self._save()
        self.wake.set()
        return j

    def submit_model3d(self, character: str, engine: str = "pixal3d", quality: str = "game",
                       src: str = "tpose", redo_pose: bool = False, seed: int | None = None,
                       views: str = "front") -> GenJob:
        char = self.lib.get_character(character)
        if not char:
            raise ValueError("Chưa có nhân vật này")
        if engine not in model3d.ENGINES:
            raise ValueError("Engine 3D không hợp lệ")
        if quality not in model3d.QUALITIES:
            raise ValueError("Mức chất lượng không hợp lệ")
        if src not in model3d.SOURCES:
            raise ValueError("Ảnh đầu vào không hợp lệ")
        if views not in model3d.VIEWSETS:
            raise ValueError("Bộ góc nhìn không hợp lệ")
        if char.get("kind") == "item":           # vật phẩm (vũ khí...): dựng thẳng từ ảnh gốc
            src, views = "source", "front"
        if engine != "pixal3d":                   # TRELLIS.2 chỉ nhận một ảnh
            views = "front"
        j = GenJob(id=uuid.uuid4().hex[:10], character=character, action="model3d", view="front view",
                   style=char.get("style", "hd"), subject=char.get("subject", ""),
                   seed=seed if seed is not None else int(time.time() * 1000) % 2**31,
                   kind="model3d", loop=False, engine=engine, quality=quality, src=src, views=views,
                   custom_motion="redo" if (redo_pose and src != "source") else "")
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
        """Xoá nhân vật/vật phẩm cùng mọi kết quả (chuyển vào data/trash); huỷ các lượt đang chờ liên quan."""
        for j in [j for j in self.jobs.values() if j.character == slug or (j.held == slug and j.status in ACTIVE)]:
            self.cancel(j.id)
        with self.lock:
            removed = [self.jobs.pop(k).to_dict() for k in [k for k, j in self.jobs.items() if j.character == slug]]
        trash = self.lib.delete_character(slug, removed)
        self._save()
        return trash

    def restore_character(self, trash_id: str) -> dict:
        """Khôi phục nhân vật/vật phẩm từ data/trash về data/library kèm toàn bộ danh sách animation cũ."""
        import shutil
        d = self.lib._trash_entry_dir(trash_id)
        cf = d / "character.json"
        if not cf.is_file():
            raise ValueError("Mục thùng rác thiếu thông tin nhân vật")
        info = json.loads(cf.read_text(encoding="utf-8"))
        slug = slugify(info.get("slug") or info.get("name") or d.name)
        info["slug"] = slug
        dst = self.lib.char_dir(slug)
        if dst.exists():
            raise ValueError(f'Đã có "{info.get("name", slug)}" trong thư viện. Hãy xoá bản hiện tại trước khi khôi phục.')
        jf = d / "jobs.json"
        saved_jobs = json.loads(jf.read_text(encoding="utf-8")) if jf.is_file() else []
        shutil.move(str(d), str(dst))
        (dst / "jobs.json").unlink(missing_ok=True)
        (dst / "character.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        known = set(GenJob.__dataclass_fields__)
        with self.lock:
            for jd in saved_jobs:
                j = GenJob(**{k: v for k, v in jd.items() if k in known})
                j.character = slug
                if j.status in ACTIVE:
                    j.status, j.prompt_id, j.position = "cancelled", None, None
                self.jobs[j.id] = j
        self._save()
        return info

    def rename_character(self, slug: str, new_name: str) -> dict:
        """Đổi tên nhân vật/vật phẩm, di chuyển thư mục và cập nhật lại toàn bộ job cùng ảnh tư thế cầm tay."""
        import shutil
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("Tên mới không được để trống")
        info = self.lib.get_character(slug)
        if not info:
            raise ValueError("Không có nhân vật hoặc vật phẩm này")
        new_slug = slugify(new_name)
        if new_slug == slug:
            info["name"] = new_name
            (self.lib.char_dir(slug) / "character.json").write_text(
                json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return info
        dst = self.lib.char_dir(new_slug)
        if dst.exists():
            raise ValueError(f'Đã có mục trùng tên "{new_name}" ({new_slug}) trong thư viện')
        with self.lock:
            busy = [j for j in self.jobs.values() if j.status in ACTIVE and (j.character == slug or j.held == slug)]
            if busy:
                raise ValueError("Đang có lượt tạo chạy cho mục này. Hãy chờ xong hoặc huỷ trước khi đổi tên.")
            shutil.move(str(self.lib.char_dir(slug)), str(dst))
            info["slug"] = new_slug
            info["name"] = new_name
            (dst / "character.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            for j in self.jobs.values():
                if j.character == slug:
                    j.character = new_slug
                if j.held == slug:
                    j.held = new_slug
            if info.get("kind") == "item":
                old_tag, new_tag = f"__cam_{slug}", f"__cam_{new_slug}"
                for p in self.lib.root.glob(f"*/poses/*{old_tag}*.png"):
                    p.rename(p.with_name(p.name.replace(old_tag, new_tag, 1)))
        self._save()
        return info

    def duplicate_character(self, slug: str, new_name: str | None = None) -> dict:
        """Nhân bản nhân vật/vật phẩm (chép ảnh gốc, thông tin và ảnh tư thế) để tạo biến thể mới."""
        import shutil
        info = self.lib.get_character(slug)
        if not info:
            raise ValueError("Không có nhân vật hoặc vật phẩm này")
        base_name = (new_name or "").strip()
        if not base_name:
            cand = f"{info['name']} (bản sao)"
            n = 2
            while self.lib.char_dir(slugify(cand)).exists():
                cand = f"{info['name']} (bản sao {n})"
                n += 1
            base_name = cand
        new_slug = slugify(base_name)
        dst = self.lib.char_dir(new_slug)
        if dst.exists():
            raise ValueError(f'Đã có "{base_name}" trong thư viện')
        src = self.lib.char_dir(slug)
        dst.mkdir(parents=True, exist_ok=True)
        if (src / "source.png").is_file():
            shutil.copy2(src / "source.png", dst / "source.png")
        if (src / "poses").is_dir():
            shutil.copytree(src / "poses", dst / "poses")
        new_info = dict(info)
        new_info.update(slug=new_slug, name=base_name, created=time.time())
        (dst / "character.json").write_text(json.dumps(new_info, ensure_ascii=False, indent=2), encoding="utf-8")
        return new_info

    def submit(self, character: str, actions: list[str], view: str, style: str, subject: str,
               custom_motion: str, variants: int, seed: int | None, frames: int = 33,
               use_pose: bool = True, smooth: str = "normal", hd_size: int = 384, held: str = "",
               grip: str = "auto") -> list[GenJob]:
        if smooth not in workflows.SMOOTHNESS:
            raise ValueError("Độ mượt không hợp lệ")
        if hd_size not in workflows.HD_SIZES:
            raise ValueError("Kích thước HD không hợp lệ")
        if grip not in workflows.GRIPS:
            raise ValueError("Kiểu cầm không hợp lệ")
        if smooth == "very_smooth":
            frames = max(frames, 49)     # đủ khung video để chọn x3 frame sprite
        char = self.lib.get_character(character)
        if not char:
            raise ValueError("Chưa có nhân vật này")
        if char.get("kind") == "item":           # vật phẩm: giữ nguyên ảnh gốc, không cầm gì
            view, use_pose, held, grip = "keep facing direction", False, "", "auto"
        self._check_held(held)
        if held:
            use_pose = True                       # cầm vật phẩm: phải vẽ tư thế có vật phẩm trên tay
        else:
            grip = "auto"
        can_pose = (view in workflows.VIEW_TEXT) or bool(held)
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
                               use_pose=use_pose and can_pose, smooth=smooth, hd_size=hd_size,
                               held=held if can_pose else "", grip=grip if (held and can_pose) else "auto")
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
            if chosen:   # mỗi (nhân vật, hành động, vật phẩm cầm) chỉ chọn một bản
                for o in self.jobs.values():
                    if (o.id != j.id and o.character == j.character
                            and o.action == j.action and (o.held or "") == (j.held or "")):
                        o.chosen = False
        self._save()

    def has_anim_backup(self, j: GenJob) -> bool:
        return (self.result_dir(j) / "_backup" / "orig.json").is_file()

    def edit_job_anim(self, job_id: str, *, fps: float | None = None,
                      keep_frames: list[str] | None = None, reset: bool = False) -> GenJob:
        """Sửa FPS và/hoặc bỏ frame lỗi/trùng cho animation đã xong; lần đầu sửa tự sao lưu bản gốc vào _backup/."""
        import shutil
        from PIL import Image

        with self.lock:
            j = self.jobs.get(job_id)
            if not j or j.kind != "anim" or j.status != "done":
                raise ValueError("Chỉ sửa được animation đã hoàn thành")
            d = self.result_dir(j)
            bdir = d / "_backup"

            if reset:
                if not (bdir / "orig.json").is_file():
                    raise ValueError("Chưa có bản gốc để khôi phục")
                orig = json.loads((bdir / "orig.json").read_text(encoding="utf-8"))
                for f in list(d.iterdir()):
                    if f.is_file() and (re.fullmatch(r"f\d{2,3}\.png", f.name)
                                        or f.name in ("sheet.png", "sheet.json", "preview.gif")):
                        f.unlink()
                for f in bdir.iterdir():
                    if f.is_file() and f.name != "orig.json":
                        shutil.copy2(f, d / f.name)
                shutil.rmtree(bdir)
                j.outputs.update(
                    frames=orig["frames"],
                    count=len(orig["frames"]),
                    fps=orig["fps"],
                    w=orig.get("w"),
                    h=orig.get("h"),
                    edited=False,
                )
                self._save()
                return j

            cur_frames = list(j.outputs.get("frames") or [])
            if not cur_frames:
                raise ValueError("Animation không có frame nào")
            new_fps = float(j.outputs.get("fps", 10)) if fps is None else round(float(fps), 2)
            if new_fps < 1.0 or new_fps > 60.0:
                raise ValueError("FPS phải từ 1 đến 60")
            wanted = cur_frames if keep_frames is None else list(keep_frames)
            if not wanted:
                raise ValueError("Animation phải giữ lại ít nhất 1 frame")
            if any(f not in cur_frames for f in wanted):
                raise ValueError("Danh sách frame không hợp lệ")

            # Lần đầu sửa: sao lưu bản gốc để người dùng có thể khôi phục
            if not (bdir / "orig.json").is_file():
                bdir.mkdir(parents=True, exist_ok=True)
                for f in cur_frames:
                    if (d / f).is_file():
                        shutil.copy2(d / f, bdir / f)
                for extra in ("sheet.png", "sheet.json", "preview.gif"):
                    if (d / extra).is_file():
                        shutil.copy2(d / extra, bdir / extra)
                (bdir / "orig.json").write_text(json.dumps({
                    "frames": cur_frames,
                    "fps": j.outputs.get("fps", 10),
                    "w": j.outputs.get("w"),
                    "h": j.outputs.get("h"),
                }, indent=1), encoding="utf-8")

            imgs = [Image.open(d / f).convert("RGBA").copy() for f in wanted]
            gif_scale = 8 if j.style == "pixel" else 1
            new_names, w, h = post.rebuild_result(d, imgs, new_fps, gif_scale=gif_scale)
            j.outputs.update(
                frames=new_names,
                count=len(new_names),
                fps=new_fps,
                w=w,
                h=h,
                edited=True,
                gif="preview.gif",
                json="sheet.json",
                sheet="sheet.png",
            )
        self._save()
        return j

    def delete(self, job_id: str):
        import shutil
        self.cancel(job_id)
        with self.lock:
            j = self.jobs.pop(job_id, None)
        if j:
            d = self.result_dir(j)
            if d.is_dir():
                shutil.rmtree(d)
        self._save()

    def picked(self, character: str, held: str | None = None) -> dict[str, GenJob]:
        """Mỗi hành động: bản đã chọn, nếu chưa chọn thì bản xong gần nhất. Có thể lọc theo vật phẩm cầm (`held`)."""
        out: dict[str, GenJob] = {}
        for j in sorted(self.list(character), key=lambda j: j.created):
            if j.status != "done":
                continue
            if held is not None and (j.held or "") != held:
                continue
            if j.action not in out or j.chosen or not out[j.action].chosen:
                out[j.action] = j
        return out

    def held_sets(self, character: str) -> list[str]:
        """Các bộ trang bị cầm tay đã có animation xong của nhân vật ("" = tay không, còn lại là slug vật phẩm)."""
        seen = []
        for j in sorted(self.list(character), key=lambda j: j.created):
            if j.status == "done" and (j.held or "") not in seen:
                seen.append(j.held or "")
        return seen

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
                    text = "; ".join(msgs) or "không rõ"
                    if "K mismatch" in text:
                        text += (" (ComfyUI đang chạy với --fast bật fp16_accumulation, không hợp với Wan GGUF. "
                                 "Trên Colab: mở notebook bản mới hoặc bỏ '--fast' ở ô 6 rồi chạy lại ô đó.)")
                    raise ComfyError("ComfyUI báo lỗi khi chạy: " + text)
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

    def _make_pose(self, j: GenJob, c: ComfyClient, seed: int, backup: bool = True,
                   out: Path | None = None, prompt: str = "", src_path: Path | None = None) -> Path:
        """Vẽ lại nhân vật đúng góc nhìn, dáng đứng tự nhiên; lưu vào poses/<góc nhìn>.png.
        Job kind=edit: sửa ảnh gốc theo mô tả (j.custom_motion), lưu vào `out`."""
        src = self.lib.char_dir(j.character) / "source.png"
        plain = pose_path(self.lib.char_dir(j.character), j.view)
        # cầm vật phẩm: vẽ từ tư thế không cầm (đã đúng góc nhìn) nếu có, chỉ thêm vật phẩm vào tay
        first = src_path or (plain if j.held and plain.is_file() else src)
        image = c.upload_image(first.read_bytes(), f"{j.character}.png")
        item_image, item_desc = "", ""
        if j.held:
            it = self.lib.get_character(j.held) or {}
            item_image = c.upload_image((self.lib.char_dir(j.held) / "source.png").read_bytes(), f"{j.held}.png")
            item_desc = it.get("subject") or it.get("name") or "the item"
        g = workflows.build_pose(workflows.load_edit_template(j.style), image=image, view=j.view, style=j.style,
                                 seed=seed, prefix=f"sprite_studio/{j.character}/pose_{j.id}",
                                 model_files=self.model_files_fn(), backdrop=post.pick_backdrop(src),
                                 item_image=item_image, item_desc=item_desc, grip=j.grip,
                                 instruction=j.custom_motion if j.kind == "edit" else "", prompt=prompt)
        h = self._wait(j, c, g)
        imgs = [im for out in h.get("outputs", {}).values() for im in out.get("images", [])]
        ref = next((im for im in imgs if "_raw" not in im["filename"]), None)
        raw = next((im for im in imgs if "_raw" in im["filename"]), None)
        if not ref:
            raise ComfyError("Không thấy ảnh tư thế trong kết quả của ComfyUI")
        base = re.sub(r"(_x\d+)?\.png$", "", ref["filename"])
        data = c.view(base + ".png", ref.get("subfolder", ""))
        out = out or pose_path(self.lib.char_dir(j.character), j.view, j.held, j.grip)
        out.parent.mkdir(parents=True, exist_ok=True)
        if backup and out.is_file():         # giữ bản trước để quay lại nếu bản mới tệ hơn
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
            if j.kind == "edit":
                # sửa tạo hình ảnh gốc theo mô tả: vẽ vài bản để chọn, chưa thay ảnh gốc cho tới khi người dùng chọn
                d = self.result_dir(j)
                d.mkdir(parents=True, exist_ok=True)
                names = []
                for i in range(max(1, j.variants)):
                    self._make_pose(j, c, j.seed + i * 7919, backup=False, out=d / f"c{i}.png")
                    names.append(f"c{i}.png")
                    j.outputs = {"candidates": list(names)}
                    self._set_status(j, "submitting")
                j.outputs = {"candidates": names}
                j.status, j.finished, j.position = "done", time.time(), None
                return
            if j.kind == "model3d":
                self._run_model3d(j, c)
                return
            if j.kind == "pose":
                # vẽ vài bản (seed khác nhau) để người dùng chọn; bản đầu dùng làm tư thế hiện tại
                cd = self.lib.char_dir(j.character)
                cdir = pose_candidates_dir(cd, j.view, j.held, j.grip)
                if cdir.is_dir():
                    for f in cdir.glob("*.png"):
                        f.unlink()
                cdir.mkdir(parents=True, exist_ok=True)
                main = pose_path(cd, j.view, j.held, j.grip)
                before = main.read_bytes() if main.is_file() else None
                for i in range(max(1, j.variants)):
                    p = self._make_pose(j, c, j.seed + i * 7919, backup=False)
                    (cdir / f"c{i}.png").write_bytes(p.read_bytes())
                    j.outputs = {"candidates": sorted(f.name for f in cdir.glob("c*.png"))}
                    self._set_status(j, "submitting")
                first = (cdir / "c0.png").read_bytes()
                main.write_bytes(first)
                if before is not None:
                    prev_pose_path(main).write_bytes(before)
                d = self.result_dir(j)
                d.mkdir(parents=True, exist_ok=True)
                (d / "pose.png").write_bytes(first)
                j.outputs = {"image": "pose.png", "candidates": sorted(f.name for f in cdir.glob("c*.png"))}
                j.status, j.finished, j.position = "done", time.time(), None
                return
            start = self.lib.char_dir(j.character) / "source.png"
            if j.use_pose:
                start = pose_path(self.lib.char_dir(j.character), j.view, j.held, j.grip)
                if not start.is_file():          # chưa có ảnh tư thế cho góc nhìn này: tạo trước
                    start = self._make_pose(j, c, j.seed)
                    self._set_status(j, "submitting")
            image = c.upload_image(start.read_bytes(), f"{j.character}_{slugify(j.view)}.png")
            tpl = workflows.load_template(j.style, j.loop)
            prefix = f"sprite_studio/{j.character}/{slugify(j.action)}_{j.id}"
            g = workflows.build(tpl, image=image, subject=j.subject, action=j.action, view=j.view,
                                custom_motion=j.custom_motion, style=j.style, seed=j.seed, prefix=prefix,
                                model_files=self.model_files_fn(), frames=j.frames, smooth=j.smooth,
                                hd_size=j.hd_size, backdrop=post.pick_backdrop(start), held=self._held_desc(j),
                                grip=j.grip)
            h = self._wait(j, c, g)
            self._set_status(j, "saving")
        except Cancelled:
            return
        j.outputs = self._collect(j, c, h)
        d = self.result_dir(j)
        raws = self._collect_raw(j, c, h) if j.style == "hd" else []
        char_info = self.lib.get_character(j.character) or {}
        is_item = char_info.get("kind") == "item"
        try:
            if j.style == "hd":
                st = post.finish_hd(d, j.outputs["frames"], raws, j.loop, j.hd_size, center_y=is_item)
            else:
                st = post.stabilize_result(d, j.outputs["frames"], j.loop, gif_scale=8, center_y=is_item)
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

    def _run_model3d(self, j: GenJob, c: ComfyClient) -> None:
        """Ảnh -> (vẽ dáng chữ T/A, mặt bên, mặt sau nếu chọn) -> Pixal3D/TRELLIS.2 -> chỉnh màu -> model.glb"""
        from PIL import Image, ImageOps
        d = self.result_dir(j)
        d.mkdir(parents=True, exist_ok=True)
        cd = self.lib.char_dir(j.character)
        src = cd / "source.png"
        backdrop = post.pick_backdrop(src)
        redo = j.custom_motion == "redo"
        front = src
        if j.src in ("tpose", "apose"):
            front = pose3d_path(cd, j.src, "front")
            if redo or not front.is_file():
                self._make_pose(j, c, j.seed, backup=True, out=front,
                                prompt=model3d.pose3d_prompt(j.src, "front", j.style, backdrop))
                self._set_status(j, "submitting")
        extra: dict[str, bytes] = {}
        if j.views == "four":
            # mặt bên (quay phải) và mặt sau vẽ từ ảnh mặt trước; mặt bên kia lấy bằng cách lật ngang
            for side in ("side", "back"):
                p = pose3d_path(cd, j.src if j.src != "source" else "source", side)
                if redo or not p.is_file():
                    self._make_pose(j, c, j.seed + 17, backup=True, out=p, src_path=front,
                                    prompt=model3d.pose3d_prompt(j.src if j.src != "source" else "tpose", side,
                                                                 j.style, backdrop))
                    self._set_status(j, "submitting")
                extra[side] = p.read_bytes()
        prepared = model3d.prepare_image(front.read_bytes(), j.style)
        (d / "input.png").write_bytes(prepared)
        outputs = {"input": "input.png"}
        uploads: dict[str, str] = {}
        if extra:
            side_img = Image.open(io.BytesIO(extra["side"]))
            mirrored = io.BytesIO()
            ImageOps.mirror(side_img).save(mirrored, "PNG")
            # quay phải = camera bên phải nhân vật ("right"); lật ngang = bên trái ("left")
            for key, raw, name in (("right", extra["side"], "input_side.png"), ("left", mirrored.getvalue(), None),
                                   ("back", extra["back"], "input_back.png")):
                img = model3d.prepare_image(raw, j.style)
                if name:
                    (d / name).write_bytes(img)
                    outputs[key] = name
                uploads[key] = c.upload_image(img, f"{j.character}_3d_{key}.png")
        j.outputs = dict(outputs)
        files, missing = model3d.pick_files(j.engine, c.model_options(
            [model3d.FILES[k][0] for k in model3d.needed_files(j.engine)]))
        if missing:
            names = ", ".join(model3d.FILES[k][2] for k in missing)
            raise ComfyError(f"ComfyUI chưa có mô hình: {names}. Vào trang Thiết lập, chọn nhóm "
                             "\"Model 3D\" rồi bấm cài.")
        is_item = (self.lib.get_character(j.character) or {}).get("kind") == "item"
        image = c.upload_image(prepared, f"{j.character}_3d.png")
        g = model3d.build(image=image, engine=j.engine, quality=j.quality, seed=j.seed, files=files,
                          prefix=f"sprite_studio/{j.character}/3d_{j.id}", views=uploads or None, matte=not is_item)
        h = self._wait(j, c, g)
        self._set_status(j, "saving")
        refs = model3d.glb_refs(h)
        if not refs:
            raise ComfyError("Không thấy file .glb trong kết quả của ComfyUI")
        r = refs[-1]
        data = c.view(r["filename"], r.get("subfolder", ""), r.get("type", "output"))
        (d / "model_raw.glb").write_bytes(data)
        try:   # màu texture nướng từ voxel thường nhạt: kéo về giống ảnh gốc
            data = glb.recolor(data, front.read_bytes(), model3d.COLOR_MATCH)
            outputs["recolored"] = True
        except Exception as e:  # noqa: BLE001 - chỉnh màu hỏng thì vẫn giữ model gốc
            outputs["post_error"] = str(e)
        (d / "model.glb").write_bytes(data)
        j.outputs = {**outputs, "model": "model.glb", "raw": "model_raw.glb", "bytes": len(data)}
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
