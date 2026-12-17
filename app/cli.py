"""Dùng trình thiết lập không cần giao diện (vd. trên Google Colab).

    python -m app.cli scan [--comfy-root DIR]
    python -m app.cli install [--comfy-root DIR] [--optional hq_rotate parts] [--yes]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import config
from .setup import detect, scan as scanner
from .setup.installer import JobManager


def _report(args):
    cfg = config.load()
    if args.comfy_root:
        cfg["comfy_root"] = args.comfy_root
        config.save(cfg)
    comfy = detect.find_comfy(cfg.get("comfy_root"))
    hw = detect.read_hardware(comfy.models_dir if comfy else None)
    rep = scanner.scan(comfy, hw, None, args.optional or cfg.get("optional_groups"))
    return comfy, rep


def _print(comfy, rep):
    hw, sp = rep["hardware"], rep["support"]
    gpu = ", ".join(f"{g['name']} {g['vram_gb']} GB" for g in hw["gpus"]) or "không thấy GPU NVIDIA"
    print(f"ComfyUI : {comfy.root if comfy else 'CHƯA TÌM THẤY'}")
    print(f"Máy     : {gpu} · RAM {hw['ram_gb']} GB · ổ trống {hw['disk_free_gb']} GB")
    print(f"Mức     : {sp['label']}{' (KHOÁ)' if sp['blocked'] else ''}")
    for r in sp["reasons"]:
        print(f"  - {r}")
    for w in rep["warnings"]:
        print(f"  ! {w}")
    for n in rep.get("nodes", []):
        print(f"  [{'x' if n['installed'] else ' '}] node {n['name']}")
    for g in rep.get("groups", []):
        if not g["active"]:
            continue
        for m in g["models"]:
            print(f"  [{'x' if m['found'] else ' '}] {m['name']} ({m['size_gb']} GB)")
    print(f"Cần tải : {rep.get('missing_gb', 0)} GB · sẵn sàng: {'có' if rep.get('ready') else 'chưa'}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    ap.add_argument("command", choices=["scan", "install"])
    ap.add_argument("--comfy-root")
    ap.add_argument("--optional", nargs="*", default=None, help="nhóm tuỳ chọn: hq_rotate parts")
    ap.add_argument("--yes", action="store_true", help="không hỏi lại")
    args = ap.parse_args(argv)
    comfy, rep = _report(args)
    _print(comfy, rep)
    if args.command == "scan":
        return 0 if rep.get("ready") else 1
    if not comfy:
        print("Không tìm thấy ComfyUI.")
        return 2
    if rep["support"]["blocked"]:
        print("Máy chưa đủ điều kiện, không cài.")
        return 2
    if rep.get("ready"):
        print("Đã đủ, không cần cài thêm.")
        return 0
    if not args.yes and input(f"Cài node còn thiếu và tải {rep['missing_gb']} GB? [y/N] ").strip().lower() != "y":
        return 1
    job = JobManager(config.DATA_DIR / "cache").start(rep, comfy)
    shown = 0
    last = 0.0
    while job.status == "running":
        time.sleep(2)
        for line in job.log[shown:]:
            print(line)
        shown = len(job.log)
        if time.time() - last > 30:            # tiến độ tải mỗi 30 giây
            last = time.time()
            for s in job.steps:
                if s.status == "running" and s.total_bytes:
                    print(f"  … {s.label}: {s.done_bytes / 1024**3:.1f}/{s.total_bytes / 1024**3:.1f} GB")
    for line in job.log[shown:]:
        print(line)
    bad = [s for s in job.steps if s.status == "error"]
    for s in bad:
        print(f"LỖI {s.label}: {s.message}")
    return 0 if job.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
