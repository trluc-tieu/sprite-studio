"""Thử luồng tạo animation với một ComfyUI giả (không cần GPU)."""
import io
import json
import shutil
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

from app.generate import export, workflows
from app.generate.jobs import GenQueue, slugify

N_FRAMES, FW, FH = 4, 32, 40


def png(w, h, color=(200, 50, 50, 255)):
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def make_template(cache: Path):
    """Mẫu workflow tối giản có đủ các node mà workflows.build cần thay."""
    tpl = {
        "2": {"class_type": "LoadImage", "inputs": {"image": "x.png"}},
        "5": {"class_type": "SK_AnimationPreset", "inputs": {"subject": "", "action": "walk", "view": "side view",
                                                              "custom_motion": "", "background": "gray", "art": "pixel art"}},
        "6": {"class_type": "PrimitiveInt", "inputs": {"value": 33}},
        "7": {"class_type": "CLIPLoader", "inputs": {"clip_name": "umt5_xxl_fp16.safetensors"}},
        "9": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "wan2.2_i2v_high_noise_14B_Q4_K_M.gguf"}},
        "13": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "wan2.2_i2v_low_noise_14B_Q4_K_M.gguf"}},
        "20": {"class_type": "KSamplerAdvanced", "inputs": {"noise_seed": 1}},
        "21": {"class_type": "KSamplerAdvanced", "inputs": {"noise_seed": 1}},
        "23": {"class_type": "SaveAnimatedWEBP", "inputs": {"filename_prefix": "a"}},
        "32": {"class_type": "SK_SavePixelArt", "inputs": {"filename_prefix": "spritekiln/anim"}},
    }
    d = cache / "brunocpf__spritekiln" / "workflows" / "api"
    d.mkdir(parents=True)
    for f in set(workflows.TEMPLATES.values()):
        (d / f).write_text(json.dumps(tpl))
    return tpl


class FakeComfy(BaseHTTPRequestHandler):
    prompts: dict = {}
    files: dict = {}

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        if self.path == "/upload/image":
            return self._json({"name": "hero.png", "subfolder": "sprite_studio", "type": "input"})
        if self.path == "/prompt":
            p = json.loads(raw)["prompt"]
            pid = f"p{len(self.prompts)}"
            self.prompts[pid] = p
            prefix = next(v["inputs"]["filename_prefix"] for v in p.values() if v["class_type"] == "SK_SavePixelArt")
            sub, fname = prefix.rsplit("/", 1)
            base = f"{fname}_00001"
            meta = {"frames": {f"{fname} {i}.png": {"frame": {"x": i * FW, "y": 0, "w": FW, "h": FH}, "duration": 100}
                               for i in range(N_FRAMES)}, "meta": {"image": base + "_sheet.png"}}
            self.files[(sub, base + "_sheet.png")] = png(FW * N_FRAMES, FH)
            self.files[(sub, base + "_sheet_x8.png")] = png(FW * N_FRAMES * 8, FH * 8)
            self.files[(sub, base + "_sheet.json")] = json.dumps(meta).encode()
            self.files[(sub, base + ".gif")] = b"GIF89a"
            for i in range(N_FRAMES):
                self.files[(sub, f"{base}_f{i:02d}.png")] = png(FW, FH)
            FakeComfy.outputs = getattr(FakeComfy, "outputs", {})
            FakeComfy.outputs[pid] = {"32": {"images": [{"filename": base + "_sheet_x8.png", "subfolder": sub, "type": "output"}]}}
            return self._json({"prompt_id": pid})
        self._json({})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/system_stats":
            return self._json({"system": {}})
        if u.path == "/queue":
            return self._json({"queue_running": [], "queue_pending": []})
        if u.path.startswith("/history/"):
            pid = u.path.split("/")[-1]
            return self._json({pid: {"status": {"status_str": "success", "completed": True},
                                     "outputs": FakeComfy.outputs[pid]}})
        if u.path == "/view":
            q = parse_qs(u.query)
            key = (q.get("subfolder", [""])[0], q["filename"][0])
            if key in self.files:
                body = self.files[key]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()
            return
        self._json({}, 404)


@pytest.fixture
def comfy():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_slugify_vietnamese():
    assert slugify("Hiệp sĩ Đỏ") == "hiep_si_do"
    assert slugify("!!!") == "nhan_vat"


def test_build_fills_everything(tmp_path):
    tpl = make_template(tmp_path)
    g = workflows.build(tpl, image="sprite_studio/hero.png", subject="a knight", action="run", view="front view",
                        custom_motion="", style="hd", seed=42, prefix="sprite_studio/hero/run_1",
                        model_files={"umt5": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                                     "wan_high": "wan/high_Q3.gguf"}, frames=17)
    assert g["2"]["inputs"]["image"] == "sprite_studio/hero.png"
    assert g["5"]["inputs"]["action"] == "run" and g["5"]["inputs"]["art"].startswith("HD")
    assert g["6"]["inputs"]["value"] == 17
    assert g["7"]["inputs"]["clip_name"] == "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
    assert g["9"]["inputs"]["unet_name"] == "wan/high_Q3.gguf"
    assert g["13"]["inputs"]["unet_name"] == "wan2.2_i2v_low_noise_14B_Q4_K_M.gguf"   # không có file thay: giữ nguyên
    assert g["20"]["inputs"]["noise_seed"] == 42 == g["21"]["inputs"]["noise_seed"]
    assert g["32"]["inputs"]["filename_prefix"] == "sprite_studio/hero/run_1"
    assert tpl["2"]["inputs"]["image"] == "x.png"      # mẫu gốc không bị sửa
    with pytest.raises(ValueError):
        workflows.build(tpl, image="a", subject="", action="fly away", view="side view", custom_motion="",
                        style="pixel", seed=1, prefix="p", model_files={})


def test_full_flow_and_exports(tmp_path, comfy):
    make_template(tmp_path / "cache")
    q = GenQueue(tmp_path, lambda: comfy, lambda: {"umt5": "umt5_xxl_fp8_e4m3fn_scaled.safetensors"}, poll=0.05)
    q.lib.save_character("Hiệp sĩ", "a knight", "pixel", png(64, 64))
    with pytest.raises(ValueError):
        q.submit("hiep_si", ["walk"], "side view", "pixel", "a knight", "", 1, 1, frames=30)
    js = q.submit("hiep_si", ["walk", "sword slash"], "side view", "pixel", "a knight", "", 2, 100)
    assert len(js) == 4 and len({j.seed for j in js if j.action == 'walk'}) == 2
    deadline = time.time() + 20
    while time.time() < deadline and any(j.status != "done" for j in js):
        time.sleep(0.1)
    assert all(j.status == "done" for j in js), [(j.status, j.error) for j in js]
    j = js[0]
    assert j.outputs["count"] == N_FRAMES and j.outputs["w"] == FW and j.outputs["fps"] == 10
    assert (q.result_dir(j) / "sheet.png").is_file() and (q.result_dir(j) / "f03.png").is_file()
    assert j.loop is True and js[2].loop is False

    # chọn bản thứ hai của walk: bản đầu tự bỏ chọn
    q.set_chosen(js[0].id, True)
    q.set_chosen(js[1].id, True)
    assert not js[0].chosen and js[1].chosen

    char = q.lib.get_character("hiep_si")
    data = export.godot_zip(char, q.list("hiep_si"), q.result_dir, "res://art/hiep_si")
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    assert {"hiep_si/hiep_si.tres", "hiep_si/hiep_si_walk.png", "hiep_si/hiep_si_sword_slash.png"} <= names
    tres = z.read("hiep_si/hiep_si.tres").decode()
    assert tres.startswith('[gd_resource type="SpriteFrames"')
    assert 'path="res://art/hiep_si/hiep_si_walk.png"' in tres
    assert '&"walk"' in tres and '"loop": true' in tres and '"loop": false' in tres
    assert tres.count('type="AtlasTexture"') == 2 * N_FRAMES
    assert f"region = Rect2({FW * 3}, 0, {FW}, {FH})" in tres
    assert f"load_steps={2 + 2 * N_FRAMES + 1}" in tres
    with pytest.raises(ValueError):
        export.godot_zip(char, q.list("hiep_si"), q.result_dir, "C:/bad path")

    g = zipfile.ZipFile(io.BytesIO(export.generic_zip(j, q.result_dir(j))))
    assert "walk/walk_sheet.png" in g.namelist() and "walk/frames/walk_00.png" in g.namelist()
    meta = json.loads(g.read("walk/walk_sheet.json"))
    assert meta["meta"]["image"] == "walk_sheet.png" and "walk_03.png" in meta["frames"]

    # lưu và nạp lại danh sách job
    q2 = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.05)
    assert len(q2.list("hiep_si")) == 4 and q2.jobs[js[1].id].chosen

    q.delete(js[0].id)
    assert not q.result_dir(js[0]).exists()


def test_api_character_and_jobs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main.gen, "lib", type(main.gen.lib)(tmp_path / "lib"))
    c = TestClient(main.app)
    r = c.post("/api/characters", data={"name": "Slime Xanh", "subject": "a green slime", "style": "pixel"},
               files={"image": ("s.jpg", png(20, 20), "image/png")})
    assert r.status_code == 200, r.text
    assert r.json()["slug"] == "slime_xanh"
    assert c.get("/api/characters/slime_xanh/image").status_code == 200
    assert c.post("/api/characters", data={"name": "Không ảnh"}).status_code == 400
    assert c.post("/api/characters", data={"name": "x"}, files={"image": ("a.png", b"not an image", "image/png")}).status_code == 400
    assert c.post("/api/gen/jobs", json={"character": "slime_xanh", "actions": ["walk"], "view": "nope"}).status_code == 400
    assert c.get("/api/gen/jobs/zzz/file/..%2Fcharacter.json").status_code == 404
    opts = c.get("/api/gen/options").json()
    assert any(a["key"] == "walk" for a in opts["actions"])
    assert c.get("/animate").status_code == 200
    lan = TestClient(main.app, client=("192.168.1.20", 5000))
    assert lan.delete("/api/gen/jobs/abc").status_code == 403
