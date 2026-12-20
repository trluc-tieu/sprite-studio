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
from app.generate.jobs import GenQueue, pose_path, slugify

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
            save = next(v["inputs"] for v in p.values() if v["class_type"] == "SK_SavePixelArt")
            sub, fname = save["filename_prefix"].rsplit("/", 1)
            base = f"{fname}_00001"
            FakeComfy.outputs = getattr(FakeComfy, "outputs", {})
            if not save.get("as_animation", True):
                self.files[(sub, base + ".png")] = png(FW, FH, (10, 200, 10, 255))
                FakeComfy.outputs[pid] = {"32": {"images": [{"filename": base + "_x8.png", "subfolder": sub, "type": "output"}]}}
                return self._json({"prompt_id": pid})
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
    assert workflows.load_template("pixel", True)  # mẫu thật đã ghim trong repo
    g = workflows.build(tpl, image="sprite_studio/hero.png", subject="a knight", action="run", view="front view",
                        custom_motion="", style="hd", seed=42, prefix="sprite_studio/hero/run_1",
                        model_files={"umt5": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                                     "wan_high": "wan/high_Q3.gguf"}, frames=17)
    assert g["2"]["inputs"]["image"] == "sprite_studio/hero.png"
    assert g["5"]["inputs"]["action"] == "custom" and "close to the body" in g["5"]["inputs"]["custom_motion"]
    assert g["5"]["inputs"]["art"].startswith("HD")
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


def test_pose_graph_has_no_dangling_links():
    for style in ("pixel", "hd"):
        g = workflows.build_pose(workflows.load_edit_template(style), image="a.png", view="side view", style=style,
                                 seed=3, prefix="p/x", model_files={"klein4b": "k.safetensors"})
        ids = set(g)
        assert sum(n["class_type"] == "LoadImage" for n in g.values()) == 1
        for n in g.values():
            for v in n["inputs"].values():
                if isinstance(v, list):
                    assert v[0] in ids
        texts = [n["inputs"]["text"] for n in g.values() if n["class_type"] == "CLIPTextEncode" and isinstance(n["inputs"].get("text"), str)]
        assert texts and all("Not a T-pose" in t and "side view" in t for t in texts)
        assert [n for n in g.values() if n["class_type"] == "SK_SavePixelArt"][0]["inputs"]["filename_prefix"] == "p/x"
        assert any(n["inputs"].get("unet_name") == "k.safetensors" for n in g.values())


def test_full_flow_and_exports(tmp_path, comfy):
    FakeComfy.prompts.clear()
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
    # job đầu tự vẽ tư thế side view trước, các job sau dùng lại: 1 lượt tư thế + 4 lượt animation
    assert len(FakeComfy.prompts) == 5
    assert (pose_path(q.lib.char_dir("hiep_si"), "side view")).is_file()
    pose_prompts = [p for p in FakeComfy.prompts.values() if any(n["class_type"] == "ReferenceLatent" for n in p.values())]
    assert len(pose_prompts) == 1
    # vẽ lại tư thế theo yêu cầu
    pj = q.submit_pose("hiep_si", "side view", "pixel", "a knight", seed=9)
    deadline = time.time() + 10
    while time.time() < deadline and pj.status != "done":
        time.sleep(0.05)
    assert pj.status == "done" and (q.result_dir(pj) / "pose.png").is_file()
    assert all(x.kind == "anim" for x in q.list("hiep_si"))
    assert [x.id for x in q.list("hiep_si", "pose")] == [pj.id]
    assert len(pj.outputs["candidates"]) == 3
    # AI sửa tạo hình: ra 2 bản, chưa thay ảnh gốc; chọn bản thì ảnh cũ vào history, hoàn tác được
    before = (q.lib.char_dir("hiep_si") / "source.png").read_bytes()
    ej = q.submit_edit("hiep_si", "remove the extra handle", variants=2)
    deadline = time.time() + 10
    while time.time() < deadline and ej.status != "done":
        time.sleep(0.05)
    assert ej.status == "done" and ej.outputs["candidates"] == ["c0.png", "c1.png"]
    assert (q.lib.char_dir("hiep_si") / "source.png").read_bytes() == before
    edit_prompt = list(FakeComfy.prompts.values())[-1]
    assert any("remove the extra handle" in str(n["inputs"].get("text", "")) for n in edit_prompt.values())
    q.lib.replace_image("hiep_si", (q.result_dir(ej) / "c1.png").read_bytes())
    assert (q.lib.char_dir("hiep_si") / "source.png").read_bytes() != before
    assert q.lib.undo_image("hiep_si")
    assert (q.lib.char_dir("hiep_si") / "source.png").read_bytes() == before
    # đổi ảnh gốc thì xoá ảnh tư thế cũ
    q.lib.save_character("Hiệp sĩ", "a knight", "pixel", png(64, 64))
    assert not (pose_path(q.lib.char_dir("hiep_si"), "side view")).exists()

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


def test_smooth_and_hd_size_real_templates():
    g = workflows.build(workflows.load_template("pixel", True), image="a.png", subject="s", action="idle",
                        view="side view", custom_motion="", style="pixel", seed=1, prefix="p", model_files={},
                        frames=49, smooth="very_smooth")
    fs = [n for n in g.values() if n["class_type"] == "SK_FrameSelect"][0]
    assert fs["inputs"]["count"] == 18                     # idle 6 frame x3
    assert [n for n in g.values() if n["class_type"] == "SK_SavePixelArt"][0]["inputs"]["fps"] == 18.0
    h = workflows.build(workflows.load_template("hd", False), image="a.png", subject="s", action="walk",
                        view="side view", custom_motion="", style="hd", seed=1, prefix="p", model_files={},
                        hd_size=768)
    assert any(n["class_type"] == "PrimitiveInt" and n["inputs"]["value"] == 768 for n in h.values())


def test_viewer_api(tmp_path, comfy):
    from fastapi.testclient import TestClient
    from app import main
    q = GenQueue(tmp_path, lambda: comfy, lambda: {}, poll=0.05)
    q.lib.save_character("Mèo", "a cat", "pixel", png(32, 32))
    js = q.submit("meo", ["idle", "walk"], "side view", "pixel", "a cat", "", 1, 5, smooth="very_smooth")
    assert all(j.frames == 49 for j in js)
    deadline = time.time() + 10
    while time.time() < deadline and any(j.status != "done" for j in js):
        time.sleep(0.05)
    old = main.gen
    main.gen = q
    try:
        c = TestClient(main.app)
        r = c.get("/api/characters/meo/anims").json()
        assert {a["action"] for a in r["anims"]} == {"idle", "walk"}
        assert all(len(a["frames"]) == N_FRAMES for a in r["anims"])
        assert c.get("/viewer").status_code == 200
    finally:
        main.gen = old


class StubComfy:
    def __init__(self, items):
        self.items = items          # [(pid, running, prompt)]
        self.deleted, self.interrupted = [], []

    def queue_items(self):
        return self.items

    def queue_position(self, pid):
        return 0 if any(p == pid and r for p, r, _ in self.items) else 1

    def delete_from_queue(self, pid):
        self.deleted.append(pid)

    def interrupt(self, pid=None):
        self.interrupted.append(pid)


def test_clean_queue_drops_only_orphaned_prompts(tmp_path):
    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    ours = {"9": {"class_type": "SK_SavePixelArt", "inputs": {"filename_prefix": "sprite_studio/a/idle_x"}}}
    other = {"9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "ComfyUI"}}}
    from app.generate.jobs import GenJob
    live = GenJob(id="j1", character="a", action="idle", view="side view", style="hd", seed=1, subject="", status="waiting",
                  prompt_id="live")
    q.jobs[live.id] = live
    c = StubComfy([("old_run", True, ours), ("old_pend", False, ours), ("user", False, other), ("live", False, ours)])
    assert q.clean_comfy_queue(c) == 2
    assert c.deleted == ["old_run", "old_pend"]
    assert c.interrupted == ["old_run"]


def test_cancel_running_job_interrupts_comfy(tmp_path, monkeypatch):
    from app.generate import jobs as jobs_mod
    c = StubComfy([("pid1", True, {})])
    monkeypatch.setattr(jobs_mod, "ComfyClient", lambda url: c)
    q = GenQueue(tmp_path, lambda: "http://x", lambda: {}, poll=0.01)
    j = jobs_mod.GenJob(id="j1", character="a", action="pose", view="side view", style="hd", seed=1, subject="",
                        status="submitting", prompt_id="pid1")   # trạng thái cũ chưa kịp thành "running"
    q.jobs[j.id] = j
    q.cancel("j1")
    assert j.status == "cancelled" and c.deleted == ["pid1"] and c.interrupted == ["pid1"]
