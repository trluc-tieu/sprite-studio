"""Cài node còn thiếu và tải mô hình còn thiếu, chạy nền với tiến độ."""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .detect import ComfyInstall
from .scan import load_manifest

PROTECTED = ("torch", "torchvision", "torchaudio", "xformers")
CHUNK = 1024 * 1024


@dataclass
class Step:
    id: str
    label: str
    kind: str                     # node | model | workflows
    status: str = "pending"       # pending | running | done | skipped | error
    done_bytes: int = 0
    total_bytes: int = 0
    message: str = ""


@dataclass
class Job:
    id: str
    steps: list[Step]
    status: str = "running"       # running | done | error | cancelled
    log: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    cancel: threading.Event = field(default_factory=threading.Event)

    def to_dict(self):
        return {
            "id": self.id, "status": self.status, "started": self.started,
            "steps": [s.__dict__ for s in self.steps], "log": self.log[-200:],
        }

    def say(self, msg: str):
        self.log.append(time.strftime("%H:%M:%S ") + msg)


class Cancelled(Exception):
    pass


# ---------- node ----------

def _run(cmd: list[str], job: Job, cwd: str | None = None, timeout: int = 1800) -> None:
    job.say("$ " + " ".join(cmd))
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    tail = (p.stdout + p.stderr).strip().splitlines()[-15:]
    for line in tail:
        job.say("  " + line)
    if p.returncode != 0:
        raise RuntimeError(f"Lệnh lỗi (mã {p.returncode}): {' '.join(cmd[:3])}...")


def _fetch_repo(repo: str, branch: str, dest: Path, job: Job) -> None:
    """Lấy mã nguồn repo về dest: dùng git nếu có, không thì tải zip."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    git = shutil.which("git")
    if git:
        _run([git, "clone", "--depth", "1", "-b", branch, f"https://github.com/{repo}.git", str(dest)], job)
        return
    url = f"https://codeload.github.com/{repo}/zip/refs/heads/{branch}"
    job.say(f"Không có git, tải zip: {url}")
    r = httpx.get(url, follow_redirects=True, timeout=300)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z, tempfile.TemporaryDirectory() as tmp:
        z.extractall(tmp)
        top = next(Path(tmp).iterdir())
        shutil.move(str(top), str(dest))


def _torch_constraints(python: str, job: Job) -> Path | None:
    """Ghim phiên bản torch hiện có để pip không nâng/hạ nó."""
    code = ("import importlib.metadata as m\n"
            f"for n in {PROTECTED!r}:\n"
            "    try: print(f'{n}=={m.version(n)}')\n"
            "    except Exception: pass\n")
    try:
        out = subprocess.run([python, "-c", code], capture_output=True, text=True, timeout=60).stdout
    except Exception as e:
        job.say(f"Không đọc được phiên bản torch: {e}")
        return None
    f = Path(tempfile.gettempdir()) / "sprite_studio_constraints.txt"
    f.write_text(out, encoding="utf-8")
    job.say("Giữ nguyên: " + ", ".join(out.split()) if out.strip() else "Chưa thấy torch trong Python của ComfyUI")
    return f


def _is_protected(line: str) -> bool:
    """Dòng requirements cài đúng một gói torch được giữ nguyên (không bắt nhầm torchsde, torchdiffeq...)."""
    name = re.split(r"[\s<>=!~;\[@]", line.strip(), maxsplit=1)[0].lower()
    return name in PROTECTED


def _pip_requirements(node_dir: Path, comfy: ComfyInstall, job: Job) -> None:
    req = node_dir / "requirements.txt"
    if not req.is_file():
        return
    if not comfy.python:
        raise RuntimeError("Không tìm thấy Python của ComfyUI để cài requirements")
    # bỏ các dòng torch trong requirements của node
    lines = [l for l in req.read_text(encoding="utf-8").splitlines() if not _is_protected(l)]
    filtered = Path(tempfile.gettempdir()) / f"sprite_studio_req_{node_dir.name}.txt"
    filtered.write_text("\n".join(lines), encoding="utf-8")
    cmd = [comfy.python, "-m", "pip", "install", "-r", str(filtered)]
    cons = _torch_constraints(comfy.python, job)
    if cons and cons.read_text().strip():
        cmd += ["-c", str(cons)]
    _run(cmd, job)


def install_node(n: dict, comfy: ComfyInstall, cache_dir: Path, job: Job) -> None:
    target = Path(comfy.custom_nodes_dir) / n["dir"]
    if n.get("subdir") or n.get("workflows"):
        src = cache_dir / n["repo"].replace("/", "__")
        _fetch_repo(n["repo"], n.get("branch", "main"), src, job)
        if n.get("subdir"):
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(src / n["subdir"], target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            _fetch_repo(n["repo"], n.get("branch", "main"), target, job)
        if n.get("workflows"):
            wf_dst = Path(comfy.workflows_dir) / n["name"]
            wf_dst.mkdir(parents=True, exist_ok=True)
            count = 0
            for f in (src / n["workflows"]).glob(n.get("workflows_glob", "*.json")):
                shutil.copy2(f, wf_dst / f.name)
                count += 1
            job.say(f"Đã chép {count} workflow vào {wf_dst}")
    else:
        if target.exists():
            job.say(f"{target} đã có, bỏ qua bước tải mã nguồn")
        else:
            _fetch_repo(n["repo"], n.get("branch", "main"), target, job)
    _pip_requirements(target, comfy, job)


# ---------- mô hình ----------

def download(url: str, dest: Path, step: Step, job: Job, sha256: str | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    headers = {"User-Agent": "sprite-studio-setup"}
    token = os.environ.get("HF_TOKEN")
    if token and "huggingface.co" in url:
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(1, 11):
        have = part.stat().st_size if part.exists() else 0
        h = dict(headers)
        if have:
            h["Range"] = f"bytes={have}-"
        try:
            with httpx.stream("GET", url, headers=h, follow_redirects=True,
                              timeout=httpx.Timeout(60, read=120)) as r:
                if r.status_code == 416:          # đã tải đủ
                    break
                r.raise_for_status()
                if have and r.status_code != 206:  # máy chủ không hỗ trợ tải tiếp
                    have = 0
                total = int(r.headers.get("content-length", 0)) + have
                step.total_bytes, step.done_bytes = total, have
                with open(part, "ab" if have else "wb") as f:
                    for chunk in r.iter_bytes(CHUNK):
                        if job.cancel.is_set():
                            raise Cancelled()
                        f.write(chunk)
                        step.done_bytes += len(chunk)
            break
        except Cancelled:
            raise
        except Exception as e:
            job.say(f"Lỗi tải {dest.name} (lần {attempt}): {e}")
            if attempt == 10:
                raise
            time.sleep(min(30, 3 * attempt))
    if sha256:
        step.message = "Đang kiểm tra SHA256"
        hsh = hashlib.sha256()
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK * 8), b""):
                hsh.update(chunk)
        if hsh.hexdigest().lower() != sha256.lower():
            part.unlink(missing_ok=True)
            raise RuntimeError(f"Sai SHA256 cho {dest.name}, đã xoá file tải dở")
    os.replace(part, dest)


# ---------- điều phối ----------

class JobManager:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def active(self) -> Job | None:
        return next((j for j in self.jobs.values() if j.status == "running"), None)

    def start(self, report: dict, comfy: ComfyInstall) -> Job:
        with self.lock:
            if self.active():
                raise RuntimeError("Đang có một lượt cài đặt chạy")
            sup = report.get("support", {})
            if sup.get("blocked"):
                raise RuntimeError("Máy chưa đủ điều kiện: " + "; ".join(sup.get("reasons", [])))
            manifest = load_manifest()
            plan: list[tuple[Step, dict]] = []
            for n in report["nodes"]:
                if not n["installed"]:
                    nd = next(x for x in manifest["nodes"] if x["id"] == n["id"])
                    plan.append((Step(n["id"], f"Cài node {n['name']}", "node"), nd))
            planned: set[tuple[str, str]] = set()   # cùng một file có trong hai nhóm thì chỉ tải một lần
            for g in report["groups"]:
                if not g["active"]:
                    continue
                for m in g["models"]:
                    if not m["found"] and (m["folder"], m["file"]) not in planned:
                        planned.add((m["folder"], m["file"]))
                        st = Step(m["id"], f"Tải {m['name']} ({m['size_gb']} GB)", "model",
                                  total_bytes=int(m["size_gb"] * 1024**3))
                        plan.append((st, m))
            job = Job(uuid.uuid4().hex[:8], [s for s, _ in plan])
            self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job, plan, comfy), daemon=True).start()
        return job

    def _run(self, job: Job, plan, comfy: ComfyInstall):
        failed = False
        for step, item in plan:
            if job.cancel.is_set():
                step.status = "skipped"
                continue
            step.status = "running"
            job.say(step.label)
            try:
                if step.kind == "node":
                    install_node(item, comfy, self.cache_dir, job)
                else:
                    dest = Path(comfy.models_dir) / item["folder"] / item["file"]
                    download(item["url"], dest, step, job, item.get("sha256"))
                step.status = "done"
            except Cancelled:
                step.status = "skipped"
                step.message = "Đã huỷ, lần sau sẽ tải tiếp"
            except Exception as e:
                step.status = "error"
                step.message = str(e)
                job.say(f"LỖI: {e}")
                failed = True
        if job.cancel.is_set():
            job.status = "cancelled"
        else:
            job.status = "error" if failed else "done"
        job.say("Xong. Khởi động lại ComfyUI để nạp node mới." if job.status == "done"
                else f"Kết thúc với trạng thái: {job.status}")
