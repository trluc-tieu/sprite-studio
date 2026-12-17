import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.setup import detect, scan as scanner
from app.setup.installer import Job, Step, download


def make_comfy(tmp: Path) -> Path:
    root = tmp / "Comfy" / "ComfyUI" / "ComfyUI"
    (root / "comfy").mkdir(parents=True)
    (root / "main.py").write_text("")
    (root / "comfyui_version.py").write_text('__version__ = "0.44.2"\n')
    (root / "custom_nodes").mkdir()
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text("")
    (root / ".venv" / "Scripts").mkdir(parents=True)
    (root / ".venv" / "Scripts" / "python.exe").write_text("")
    return root


def hw(vram=12.0, ram=31.7, disk=500.0):
    return detect.Hardware(os="test", gpus=[{"name": "RTX 5070", "vram_gb": vram}], vram_gb=vram, ram_gb=ram, disk_free_gb=disk)


def test_finds_nested_desktop_layout(tmp_path):
    make_comfy(tmp_path)
    found = detect.inspect_root(tmp_path)
    assert found and found.root.endswith("ComfyUI")
    assert found.version == "0.44.2"
    assert found.python


def test_profile_and_low_ram_choice(tmp_path):
    m = scanner.load_manifest()
    assert scanner.pick_profile(m, 11.9)["wan_quant"] == "Q4_K_M"
    assert scanner.pick_profile(m, 24)["wan_quant"] == "Q8_0"
    assert scanner.pick_profile(m, 8)["id"] == "vram8"
    assert scanner.pick_profile(m, 6)["id"] == "vram6"
    assert scanner.pick_profile(m, 4)["blocked"]
    umt5 = next(x for g in m["groups"] for x in g["models"] if x["id"] == "umt5")
    prof = scanner.pick_profile(m, 12)
    assert scanner.resolve_model(umt5, m, prof, 31.7)["file"] == "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
    assert scanner.resolve_model(umt5, m, prof, 64)["file"] == "umt5_xxl_fp16.safetensors"


def test_scan_reports_existing_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "_min_sizes", lambda m: {})  # file giả chỉ 1 byte
    root = make_comfy(tmp_path)
    models = root / "models"
    (models / "background_removal").mkdir(parents=True)
    (models / "background_removal" / "birefnet.safetensors").write_bytes(b"x")
    (models / "text_encoders").mkdir()
    (models / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors").write_bytes(b"x")
    # bản Wan khác mức nén, nằm trong diffusion_models: vẫn tính là có
    (models / "diffusion_models").mkdir()
    (models / "diffusion_models" / "wan2.2_i2v_high_noise_14B_Q3_K_M.gguf").write_bytes(b"x")
    # tải dở thì không tính
    (models / "vae").mkdir()
    (models / "vae" / "wan_2.1_vae.safetensors.part").write_bytes(b"x")
    (root / "custom_nodes" / "ComfyUI-GGUF").mkdir()

    comfy = detect.inspect_root(tmp_path)
    rep = scanner.scan(comfy, hw(), server_classes={"UnetLoaderGGUF"})
    items = {m["id"]: m for g in rep["groups"] for m in g["models"]}
    assert items["birefnet"]["found"]
    assert items["umt5"]["found"]
    assert items["wan_high"]["found"]
    assert not items["wan_low"]["found"]
    assert not items["wan21_vae"]["found"] and items["wan21_vae"]["partial"]
    nodes = {n["id"]: n for n in rep["nodes"]}
    assert nodes["gguf"]["installed"] and nodes["gguf"]["loaded"]
    assert not nodes["spritekiln"]["installed"]
    assert not rep["ready"]
    # nhóm tuỳ chọn không tính vào dung lượng khi chưa chọn
    opt = next(g for g in rep["groups"] if g["id"] == "hq_rotate")
    assert not opt["active"]
    rep2 = scanner.scan(comfy, hw(), selected_optional=["hq_rotate"])
    assert rep2["missing_gb"] > rep["missing_gb"]


class RangeHandler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = Path(self.translate_path(self.path))
        data = path.read_bytes()
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            if start >= len(data):
                self.send_response(416); self.end_headers(); return
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(tmp_path):
    srv_dir = tmp_path / "srv"
    srv_dir.mkdir()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(RangeHandler, directory=str(srv_dir)))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield srv_dir, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_download_resumes_and_checks_sha(tmp_path, server):
    import hashlib
    srv_dir, base = server
    payload = bytes(range(256)) * 20000
    (srv_dir / "m.bin").write_bytes(payload)
    dest = tmp_path / "models" / "vae" / "m.bin"
    dest.parent.mkdir(parents=True)
    # giả lập lần trước tải dở một nửa
    dest.with_name("m.bin.part").write_bytes(payload[: len(payload) // 2])
    job = Job("t", [])
    step = Step("m", "m", "model")
    download(f"{base}/m.bin", dest, step, job, hashlib.sha256(payload).hexdigest())
    assert dest.read_bytes() == payload
    assert not dest.with_name("m.bin.part").exists()

    bad = tmp_path / "models" / "vae" / "bad.bin"
    with pytest.raises(RuntimeError):
        download(f"{base}/m.bin", bad, Step("b", "b", "model"), job, "0" * 64)
    assert not bad.exists()


def test_api_scan_and_local_only(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import config, main
    root = make_comfy(tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(detect, "read_hardware", lambda d: hw())
    monkeypatch.setattr(detect, "probe_server", lambda urls: None)
    c = TestClient(main.app)
    r = c.post("/api/setup/comfy-root", json={"path": str(tmp_path)})
    assert r.status_code == 200, r.text
    rep = c.get("/api/setup/scan").json()
    assert rep["comfy"]["root"] == str(root.resolve())
    assert rep["server"]["running"] is False
    assert c.get("/").status_code == 200
    # máy khác trong LAN không được bấm cài
    c2 = TestClient(main.app, client=("192.168.1.20", 5000))
    assert c2.post("/api/setup/install").status_code == 403


def test_truncated_download_is_not_counted(tmp_path):
    root = make_comfy(tmp_path)
    unet = root / "models" / "unet"
    unet.mkdir(parents=True)
    # file tải dở: còn .part rỗng bên cạnh, và nhỏ hơn nhiều so với 9,7 GB
    f = unet / "wan2.2_i2v_high_noise_14B_Q4_K_M.gguf"
    f.write_bytes(b"x" * 1000)
    (unet / (f.name + ".part")).write_bytes(b"")
    comfy = detect.inspect_root(tmp_path)
    items = {m["id"]: m for g in scanner.scan(comfy, hw())["groups"] for m in g["models"]}
    assert not items["wan_high"]["found"] and items["wan_high"]["partial"]
    # bỏ .part đi nhưng file vẫn quá nhỏ: vẫn chưa tính là có
    (unet / (f.name + ".part")).unlink()
    items = {m["id"]: m for g in scanner.scan(comfy, hw())["groups"] for m in g["models"]}
    assert not items["wan_high"]["found"]


def test_ram_31_7_no_warning(tmp_path):
    make_comfy(tmp_path)
    rep = scanner.scan(detect.inspect_root(tmp_path), hw(ram=31.7))
    assert not any("RAM" in w for w in rep["warnings"])


def test_tiers_block_and_disable(tmp_path):
    make_comfy(tmp_path)
    comfy = detect.inspect_root(tmp_path)
    full = scanner.scan(comfy, hw())
    assert not full["support"]["blocked"] and full["animation_ok"]
    # 6 GB: chỉ ảnh tĩnh, không tính Wan vào dung lượng cần tải
    still = scanner.scan(comfy, hw(vram=6))
    anim = next(g for g in still["groups"] if g["id"] == "anim")
    assert anim["disabled"] and not anim["active"] and not still["animation_ok"]
    assert still["missing_gb"] < full["missing_gb"]
    # 4 GB hoặc không có GPU NVIDIA: khoá
    assert scanner.scan(comfy, hw(vram=4))["support"]["blocked"]
    nogpu = detect.Hardware(os="t", gpus=[], vram_gb=0, ram_gb=32, disk_free_gb=500)
    rep = scanner.scan(comfy, nogpu)
    assert rep["support"]["blocked"] and rep["missing_gb"] == 0
    # RAM quá ít hoặc ổ không đủ chỗ: khoá
    assert scanner.scan(comfy, hw(ram=8))["support"]["blocked"]
    assert not scanner.scan(comfy, hw(ram=15.7))["support"]["blocked"]
    assert scanner.scan(comfy, hw(disk=20))["support"]["blocked"]
    # 8 GB: thử nghiệm, có cảnh báo
    light = scanner.scan(comfy, hw(vram=8))
    assert light["support"]["experimental"] and not light["support"]["blocked"]


def test_installer_refuses_blocked(tmp_path):
    from app.setup.installer import JobManager
    make_comfy(tmp_path)
    comfy = detect.inspect_root(tmp_path)
    rep = scanner.scan(comfy, hw(vram=4))
    with pytest.raises(RuntimeError):
        JobManager(tmp_path / "cache").start(rep, comfy)


def test_cli_scan_and_env_overrides(tmp_path, monkeypatch, capsys):
    from app import cli, config
    root = make_comfy(tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(detect, "read_hardware", lambda d: hw())
    monkeypatch.setenv("SPRITE_STUDIO_COMFY_PYTHON", "/usr/bin/python3")
    assert detect.inspect_root(tmp_path).python == "/usr/bin/python3"
    code = cli.main(["scan", "--comfy-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1 and str(root.resolve()) in out and "Cần tải" in out


def test_no_disk_check_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SPRITE_STUDIO_NO_DISK_CHECK", "1")
    assert detect.read_hardware(str(tmp_path)).disk_free_gb is None


def test_protected_requirements_exact_names():
    from app.setup.installer import _is_protected
    assert _is_protected("torch") and _is_protected("torchvision>=0.20") and _is_protected("torchaudio ; sys_platform")
    assert not _is_protected("torchsde") and not _is_protected("torchdiffeq>=0.2") and not _is_protected("numpy")
