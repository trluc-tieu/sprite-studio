"""Tìm ComfyUI trên máy và đọc thông số phần cứng."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field, asdict
from pathlib import Path

import httpx
import psutil
import yaml

IS_WIN = platform.system() == "Windows"


@dataclass
class ComfyInstall:
    root: str                      # thư mục chứa main.py
    python: str | None             # python của ComfyUI (để pip install requirements)
    models_dir: str                # thư mục models chính (nơi tải mô hình về)
    extra_model_dirs: list[str] = field(default_factory=list)  # thư mục models khai báo thêm
    custom_nodes_dir: str = ""
    workflows_dir: str = ""
    version: str | None = None
    source: str = ""               # tìm thấy bằng cách nào

    def to_dict(self):
        return asdict(self)


@dataclass
class Hardware:
    os: str
    gpus: list[dict]               # [{name, vram_gb}]
    vram_gb: float                 # VRAM của GPU lớn nhất
    ram_gb: float
    disk_free_gb: float | None     # ổ chứa thư mục models

    def to_dict(self):
        return asdict(self)


# ---------- tìm ComfyUI ----------

_SKIP = {"models", "custom_nodes", "output", "input", "temp", "user", ".git", ".venv", "venv",
         "node_modules", "__pycache__", "standalone-env", "python_embeded", "logs", "locales", "resources"}


def _is_comfy(d: Path) -> bool:
    return (d / "main.py").is_file() and (d / "comfy").is_dir()


def _main_py_under(base: Path, depth: int = 4) -> Path | None:
    """Tìm thư mục chứa main.py của ComfyUI trong base, đi sâu tối đa `depth` cấp.
    Ví dụ ComfyUI Desktop: F:\\AILocal\\ComfyUI\\Comfy\\ComfyUI\\ComfyUI\\main.py"""
    level = [base]
    for _ in range(depth + 1):
        nxt = []
        # ưu tiên thư mục tên ComfyUI
        for d in sorted(level, key=lambda p: p.name.lower() != "comfyui"):
            if _is_comfy(d):
                return d
            try:
                nxt += [c for c in d.iterdir() if c.is_dir() and c.name not in _SKIP]
            except OSError:
                pass
        level = nxt[:200]
        if not level:
            break
    return None


def _desktop_config_dirs() -> list[Path]:
    dirs = []
    if IS_WIN and os.environ.get("APPDATA"):
        dirs.append(Path(os.environ["APPDATA"]) / "ComfyUI")
    home = Path.home()
    dirs += [home / "Library" / "Application Support" / "ComfyUI", home / ".config" / "ComfyUI"]
    return [d for d in dirs if d.is_dir()]


def _desktop_base_paths() -> list[Path]:
    import json
    out = []
    for d in _desktop_config_dirs():
        cfg = d / "config.json"
        if cfg.is_file():
            try:
                bp = json.loads(cfg.read_text(encoding="utf-8")).get("basePath")
                if bp:
                    out.append(Path(bp))
            except Exception:
                pass
    return out


def candidate_roots() -> list[tuple[Path, str]]:
    home = Path.home()
    cands: list[tuple[Path, str]] = [(p, "ComfyUI Desktop config") for p in _desktop_base_paths()]
    for p in [Path("/content/ComfyUI"), home / "ComfyUI", home / "Documents" / "ComfyUI", home / "ComfyUI-Installs",
              home / "ComfyUI_windows_portable", Path("C:/ComfyUI"), Path("D:/ComfyUI"),
              Path("E:/ComfyUI"), Path("F:/ComfyUI"), Path("F:/AILocal/ComfyUI")]:
        cands.append((p, "vị trí thường gặp"))
    return cands


def _find_python(root: Path) -> str | None:
    if os.environ.get("SPRITE_STUDIO_COMFY_PYTHON"):      # vd. Colab: ComfyUI chạy bằng Python hệ thống
        return os.environ["SPRITE_STUDIO_COMFY_PYTHON"]
    exe = "python.exe" if IS_WIN else "python"
    sub = "Scripts" if IS_WIN else "bin"
    for p in [root / ".venv" / sub / exe, root.parent / ".venv" / sub / exe,
              root.parent / "python_embeded" / exe, root / "venv" / sub / exe]:
        if p.is_file():
            return str(p)
    return None


def _read_version(root: Path) -> str | None:
    f = root / "comfyui_version.py"
    if f.is_file():
        for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("__version__"):
                return line.split("=", 1)[1].strip().strip("\"'")
    return None


def _extra_model_dirs(root: Path) -> list[str]:
    """Đọc extra_model_paths.yaml của ComfyUI và extra_models_config.yaml của Desktop."""
    files = [root / "extra_model_paths.yaml"] + [d / "extra_models_config.yaml" for d in _desktop_config_dirs()]
    dirs: list[str] = []
    for f in files:
        if not f.is_file():
            continue
        try:
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        for section in data.values():
            if not isinstance(section, dict):
                continue
            base = Path(section.get("base_path", "") or ".")
            if not base.is_absolute():
                base = (f.parent / base)
            models = base / "models" if (base / "models").is_dir() else base
            if models.is_dir():
                dirs.append(str(models.resolve()))
    return sorted(set(dirs))


def inspect_root(root: Path, source: str = "người dùng chọn") -> ComfyInstall | None:
    main_dir = _main_py_under(Path(root))
    if not main_dir:
        return None
    main_dir = main_dir.resolve()
    models = main_dir / "models"
    extra = [d for d in _extra_model_dirs(main_dir) if Path(d) != models.resolve()]
    return ComfyInstall(
        root=str(main_dir),
        python=_find_python(main_dir),
        models_dir=str(models),
        extra_model_dirs=extra,
        custom_nodes_dir=str(main_dir / "custom_nodes"),
        workflows_dir=str(main_dir / "user" / "default" / "workflows"),
        version=_read_version(main_dir),
        source=source,
    )


def find_comfy(saved_root: str | None = None) -> ComfyInstall | None:
    if saved_root:
        found = inspect_root(Path(saved_root), "đã lưu trong cấu hình")
        if found:
            return found
    for path, src in candidate_roots():
        if path.is_dir():
            found = inspect_root(path, src)
            if found:
                return found
    return None


# ---------- ComfyUI đang chạy? ----------

def probe_server(urls: list[str], timeout: float = 1.5) -> dict | None:
    for url in urls:
        try:
            r = httpx.get(url.rstrip("/") + "/system_stats", timeout=timeout)
            if r.status_code == 200:
                return {"url": url.rstrip("/"), "stats": r.json()}
        except Exception:
            continue
    return None


def server_node_classes(url: str, timeout: float = 10) -> set[str] | None:
    try:
        r = httpx.get(url.rstrip("/") + "/object_info", timeout=timeout)
        r.raise_for_status()
        return set(r.json().keys())
    except Exception:
        return None


# ---------- phần cứng ----------

def _nvidia_gpus() -> list[dict]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2:
            try:
                gpus.append({"name": parts[0], "vram_gb": round(float(parts[1]) / 1024, 1)})
            except ValueError:
                pass
    return gpus


def read_hardware(models_dir: str | None) -> Hardware:
    gpus = _nvidia_gpus()
    disk = None
    if models_dir and not os.environ.get("SPRITE_STUDIO_NO_DISK_CHECK"):
        p = Path(models_dir)
        while not p.exists() and p.parent != p:
            p = p.parent
        try:
            disk = round(shutil.disk_usage(p).free / 1024**3, 1)
        except Exception:
            disk = None
    return Hardware(
        os=f"{platform.system()} {platform.release()}",
        gpus=gpus,
        vram_gb=max((g["vram_gb"] for g in gpus), default=0.0),
        ram_gb=round(psutil.virtual_memory().total / 1024**3, 1),
        disk_free_gb=disk,
    )
