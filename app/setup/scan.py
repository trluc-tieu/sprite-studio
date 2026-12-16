"""So máy hiện tại với manifest: thiếu node nào, thiếu mô hình nào, cần tải bao nhiêu."""
from __future__ import annotations

from pathlib import Path

import yaml

from .detect import ComfyInstall, Hardware

MANIFEST_PATH = Path(__file__).with_name("manifest.yaml")


def load_manifest(path: Path = MANIFEST_PATH) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def pick_profile(manifest: dict, vram_gb: float) -> dict:
    for p in manifest["profiles"]:
        if vram_gb >= p["min_vram"]:
            return p
    return manifest["profiles"][-1]


def resolve_model(m: dict, manifest: dict, profile: dict, ram_gb: float) -> dict:
    """Chọn đúng file cần tải cho máy này; trả về bản ghi phẳng."""
    hf = manifest.get("hf", "https://huggingface.co")
    accepted = set(m.get("alternatives", []))
    if "variants" in m:
        for v in m["variants"].values():
            accepted.add(v["file"])           # bản khác mức nén vẫn chạy được
        chosen = m["variants"].get(profile["wan_quant"]) or next(iter(m["variants"].values()))
    elif "low_ram" in m and ram_gb < manifest.get("low_ram_gb", 0):
        chosen = m["low_ram"]
    else:
        chosen = m
    if "low_ram" in m:
        accepted.add(m["low_ram"]["file"])
    if "file" in m:
        accepted.add(m["file"])
    accepted.add(chosen["file"])
    return {
        "id": m["id"],
        "name": m["name"],
        "folder": m["folder"],
        "file": chosen["file"],
        "url": chosen["url"].replace("{hf}", hf),
        "size_gb": chosen.get("size_gb", 0),
        "sha256": chosen.get("sha256"),
        "accepted": sorted(accepted),
    }


def _find_model(model_dirs: list[Path], folder: str, accepted: list[str]) -> str | None:
    # ComfyUI coi unet/ và diffusion_models/ là một; text_encoders/ và clip/ cũng vậy
    aliases = {"unet": ["unet", "diffusion_models"], "diffusion_models": ["diffusion_models", "unet"],
               "text_encoders": ["text_encoders", "clip"], "clip": ["clip", "text_encoders"]}
    for base in model_dirs:
        for sub in aliases.get(folder, [folder]):
            d = base / sub
            if not d.is_dir():
                continue
            for name in accepted:
                f = d / name
                # file .part còn đó nghĩa là tải dở
                if f.is_file() and not (d / (name + ".part")).exists():
                    return str(f)
            # cho phép mô hình nằm trong thư mục con
            for name in accepted:
                hits = [h for h in d.rglob(name) if h.is_file()]
                if hits:
                    return str(hits[0])
    return None


def scan(comfy: ComfyInstall | None, hw: Hardware, server_classes: set[str] | None = None,
         selected_optional: list[str] | None = None, manifest: dict | None = None) -> dict:
    manifest = manifest or load_manifest()
    profile = pick_profile(manifest, hw.vram_gb)
    selected_optional = selected_optional or []
    report: dict = {
        "comfy": comfy.to_dict() if comfy else None,
        "hardware": hw.to_dict(),
        "profile": profile,
        "nodes": [],
        "groups": [],
        "warnings": [],
    }
    if not hw.gpus:
        report["warnings"].append("Không thấy GPU NVIDIA (nvidia-smi). Animation sẽ không chạy được hoặc rất chậm.")
    elif hw.vram_gb < 11:
        report["warnings"].append(f"GPU chỉ có {hw.vram_gb} GB VRAM: dùng bản Wan nén mạnh, chậm và kém hơn.")
    if hw.ram_gb < 32:
        report["warnings"].append(f"RAM {hw.ram_gb} GB hơi ít; nên từ 32 GB.")

    if not comfy:
        report["ready"] = False
        report["missing_gb"] = 0
        return report
    if not comfy.python:
        report["warnings"].append("Không tìm thấy Python của ComfyUI nên chưa cài được requirements của node.")

    # node
    cn = Path(comfy.custom_nodes_dir)
    for n in manifest["nodes"]:
        on_disk = (cn / n["dir"]).is_dir()
        loaded = None if server_classes is None else (n.get("check_class") in server_classes)
        report["nodes"].append({
            "id": n["id"], "name": n["name"], "why": n.get("why", ""),
            "installed": on_disk, "loaded": loaded,
        })
        if on_disk and loaded is False:
            report["warnings"].append(f"{n['name']} đã có trên ổ nhưng ComfyUI chưa nạp được: cần khởi động lại ComfyUI hoặc xem log lỗi.")

    # mô hình
    model_dirs = [Path(comfy.models_dir)] + [Path(d) for d in comfy.extra_model_dirs]
    missing_gb = 0.0
    for g in manifest["groups"]:
        active = g.get("required", False) or g["id"] in selected_optional
        items = []
        for m in g["models"]:
            r = resolve_model(m, manifest, profile, hw.ram_gb)
            r["found"] = _find_model(model_dirs, r["folder"], r["accepted"])
            r["partial"] = (Path(comfy.models_dir) / r["folder"] / (r["file"] + ".part")).exists()
            items.append(r)
            if active and not r["found"]:
                missing_gb += r["size_gb"]
        report["groups"].append({
            "id": g["id"], "name": g["name"], "required": g.get("required", False),
            "active": active, "models": items,
            "complete": all(i["found"] for i in items),
        })

    report["missing_gb"] = round(missing_gb, 1)
    if hw.disk_free_gb is not None and missing_gb > hw.disk_free_gb - 5:
        report["warnings"].append(
            f"Cần tải khoảng {missing_gb:.0f} GB nhưng ổ chỉ còn {hw.disk_free_gb:.0f} GB trống.")
    report["ready"] = (all(n["installed"] for n in report["nodes"])
                       and all(g["complete"] for g in report["groups"] if g["active"]))
    return report
