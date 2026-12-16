"""Cấu hình lưu trong data/config.json (đường dẫn ComfyUI, địa chỉ server, nhóm tuỳ chọn)."""
from __future__ import annotations

import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CONFIG_FILE = DATA_DIR / "config.json"

DEFAULTS = {
    "comfy_root": None,
    "comfy_urls": ["http://127.0.0.1:8000", "http://127.0.0.1:8188"],
    "optional_groups": [],
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.is_file():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


def save(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
