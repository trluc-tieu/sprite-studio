"""Thử luồng tạo model 3D (Pixal3D / TRELLIS.2) với một ComfyUI giả (không cần GPU)."""
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

from app.generate import glb, model3d
from app.generate.jobs import GenQueue, pose3d_path

GLB = b"glTF\x02\x00\x00\x00" + b"\x00" * 64


def png(w, h, color=(200, 50, 50, 255), mode="RGBA"):
    buf = io.BytesIO()
    Image.new(mode, (w, h), color).save(buf, "PNG")
    return buf.getvalue()


# ---------- đồ thị ----------

@pytest.mark.parametrize("engine", list(model3d.ENGINES))
@pytest.mark.parametrize("quality", list(model3d.QUALITIES))
@pytest.mark.parametrize("multi", [False, True])
def test_graph_links_are_valid(engine, quality, multi):
    files = {k: model3d.FILES[k][2] for k in model3d.FILES}
    views = {"left": "l.png", "back": "b.png", "right": "r.png"} if multi else None
    g = model3d.build(image="sprite_studio/a.png", engine=engine, quality=quality, seed=5, prefix="sprite_studio/a/3d_x",
                      files=files, views=views if engine == "pixal3d" else None, matte=multi)
    for nid, n in g.items():
        for key, v in n["inputs"].items():
            if isinstance(v, list):
                assert v[0] in g, f"{nid}.{key} trỏ tới node không có: {v}"
    # mọi node đều dẫn tới node lưu .glb (không chạy thừa)
    used, stack = set(), ["38"]
    while stack:
        k = stack.pop()
        if k in used:
            continue
        used.add(k)
        stack += [v[0] for v in g[k]["inputs"].values() if isinstance(v, list)]
    assert used == set(g)
    assert g["38"]["class_type"] == "SaveGLB" and g["38"]["inputs"]["filename_prefix"] == "sprite_studio/a/3d_x"
    assert g["6"]["inputs"]["unet_name"] == files[engine]
    if engine == "pixal3d":   # nhiều góc, camera ngang tầm mắt: model đứng thẳng
        cond = g["7"]
        assert cond["class_type"] == "Pixal3DMultiViewConditioning" and cond["inputs"]["front"] == ["4", 0]
        assert {"left", "back", "right"} <= set(cond["inputs"]) if multi else "back" not in cond["inputs"]
    assert not any(n["class_type"].startswith("MoGe") for n in g.values())
    assert ("metallic" in g["36"]["inputs"]) == (not multi)
    assert g["30"]["inputs"]["target_face_count"] == model3d.QUALITIES[quality]["faces"]
    assert g["29"]["inputs"]["sign_mode"] == "solid" and "sign_mode.fill" in g["29"]["inputs"]


def test_pick_files_by_keyword():
    options = {
        "UNETLoader": ["wan.gguf", "3d/Pixal3D_int8.safetensors", "trellis_2_int8_convrot.safetensors"],
        "VAELoader": ["ae.safetensors", "trellis_2_shape_vae_bf16.safetensors", "my_texture_vae.safetensors"],
        "CLIPVisionLoader": ["dino_v3_vit_l.safetensors"],
        "LoadBackgroundRemovalModel": ["birefnet.safetensors"],
    }
    files, missing = model3d.pick_files("pixal3d", options)
    assert not missing
    assert files["pixal3d"] == "3d/Pixal3D_int8.safetensors"
    assert files["texture_vae"] == "my_texture_vae.safetensors"
    assert files["dino"] == "dino_v3_vit_l.safetensors"
    files, missing = model3d.pick_files("trellis2", {**options, "VAELoader": ["ae.safetensors"]})
    assert set(missing) == {"shape_vae", "texture_vae"}
    files, missing = model3d.pick_files("trellis2", {})   # không hỏi được ComfyUI: dùng tên mặc định
    assert not missing and files["trellis2"] == "trellis_2_int8_convrot.safetensors"


def test_prepare_image_upscales_pixel_art_and_trims():
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    im.paste((255, 0, 0, 255), (20, 10, 36, 58))      # nhân vật 16x48 giữa nền trong suốt
    buf = io.BytesIO()
    im.save(buf, "PNG")
    out = Image.open(io.BytesIO(model3d.prepare_image(buf.getvalue(), "pixel")))
    assert out.size == (1024, 1024) and out.mode == "RGB"
    assert out.getpixel((0, 0)) == (128, 128, 128)
    assert out.getpixel((512, 512)) == (255, 0, 0)
    red = Image.eval(out.convert("L"), lambda v: 255 if v == 76 else 0).getbbox()   # 76 = độ sáng của đỏ
    assert red and (red[3] - red[1]) >= 800            # phóng to gần kín khung
    # ảnh không có nền trong suốt vẫn dùng được
    assert Image.open(io.BytesIO(model3d.prepare_image(png(300, 200, (9, 9, 9), "RGB"), "hd"))).size == (1024, 1024)


# ---------- ComfyUI giả ----------

class FakeComfy(BaseHTTPRequestHandler):
    prompts: dict = {}
    outputs: dict = {}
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
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/upload/image":
            return self._json({"name": "x.png", "subfolder": "sprite_studio", "type": "input"})
        if self.path == "/prompt":
            p = json.loads(raw)["prompt"]
            pid = f"p{len(self.prompts)}"
            self.prompts[pid] = p
            glb = next((v for v in p.values() if v["class_type"] == "SaveGLB"), None)
            if glb:
                sub, name = glb["inputs"]["filename_prefix"].rsplit("/", 1)
                fname = f"{name}_00001_.glb"
                self.files[(sub, fname)] = GLB
                self.outputs[pid] = {"38": {"3d": [{"filename": fname, "subfolder": sub, "type": "output"}],
                                            "camera_info": [None], "model_3d_info": []}}
            else:   # vẽ dáng chữ A (FLUX.2 klein)
                save = next(v["inputs"] for v in p.values() if v["class_type"] == "SK_SavePixelArt")
                sub, name = save["filename_prefix"].rsplit("/", 1)
                self.files[(sub, f"{name}_00001.png")] = png(40, 80, (10, 200, 10, 255))
                self.outputs[pid] = {"32": {"images": [{"filename": f"{name}_00001.png", "subfolder": sub}]}}
            return self._json({"prompt_id": pid})
        self._json({})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/queue":
            return self._json({"queue_running": [], "queue_pending": []})
        if u.path.startswith("/object_info/"):
            cls = u.path.rsplit("/", 1)[-1]
            choices = {"UNETLoader": ["pixal3d_int8_convrot.safetensors", "trellis_2_int8_convrot.safetensors"],
                       "VAELoader": ["trellis_2_shape_vae_bf16.safetensors", "trellis_2_texture_vae_bf16.safetensors"],
                       "CLIPVisionLoader": ["dino_v3_L_naf_fp32.safetensors"]}.get(cls)
            if choices is None:      # node kiểu mới: COMBO
                return self._json({cls: {"input": {"required": {"model_name": ["COMBO", {"options": [
                    "moge_2_vitl_normal_fp16.safetensors", "birefnet.safetensors"]}]}}}})
            return self._json({cls: {"input": {"required": {"name": [choices, {}]}}}})
        if u.path.startswith("/history/"):
            pid = u.path.split("/")[-1]
            return self._json({pid: {"status": {"status_str": "success", "completed": True},
                                     "outputs": self.outputs[pid]}})
        if u.path == "/view":
            q = parse_qs(u.query)
            body = self.files.get((q.get("subfolder", [""])[0], q["filename"][0]))
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({}, 404)


@pytest.fixture
def comfy():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def wait_done(q, j, timeout=20):
    t = time.time()
    while j.status not in ("done", "error", "cancelled"):
        assert time.time() - t < timeout, f"quá lâu: {j.status} {j.error}"
        time.sleep(0.1)
    assert j.status == "done", j.error


def test_model3d_flow_item_and_apose(tmp_path, comfy):
    q = GenQueue(tmp_path, lambda: comfy, lambda: {}, poll=0.05)
    q.lib.save_character("Kiếm Lửa", "a flaming sword", "pixel", png(16, 48), kind="item")
    q.lib.save_character("Hiệp Sĩ", "a knight", "hd", png(64, 96))

    j = q.submit_model3d("kiem_lua", "pixal3d", "game", src="tpose", views="four")
    assert j.src == "source" and j.views == "front"     # vật phẩm: luôn dùng ảnh gốc, một góc
    wait_done(q, j)
    d = q.result_dir(j)
    assert (d / "model_raw.glb").read_bytes() == GLB
    assert (d / "model.glb").is_file() and "post_error" in j.outputs     # GLB giả không chỉnh màu được: giữ nguyên
    assert Image.open(d / "input.png").size == (1024, 1024)
    assert j.outputs["model"] == "model.glb"
    p = FakeComfy.prompts[j.prompt_id]
    assert any(n["class_type"] == "Pixal3DMultiViewConditioning" for n in p.values())
    assert "metallic" in p["36"]["inputs"]               # vũ khí giữ ánh kim loại

    k = q.submit_model3d("hiep_si", "trellis2", "game", src="apose", views="four")
    assert k.views == "front"                             # TRELLIS.2 chỉ một ảnh
    wait_done(q, k)
    assert pose3d_path(q.lib.char_dir("hiep_si"), "apose").is_file()
    assert (q.result_dir(k) / "model.glb").is_file()
    assert [x.id for x in q.list("hiep_si", "model3d")] == [k.id]
    assert q.list("hiep_si") == []                # không lẫn vào danh sách animation
    n_prompts = len(FakeComfy.prompts)
    k2 = q.submit_model3d("hiep_si", "trellis2", "game", src="apose")    # dùng lại dáng chữ A đã có
    wait_done(q, k2)
    assert len(FakeComfy.prompts) == n_prompts + 1
    # 4 góc: vẽ chữ T mặt trước, mặt bên, mặt sau (3 lượt klein) rồi dựng
    n_prompts = len(FakeComfy.prompts)
    m = q.submit_model3d("hiep_si", "pixal3d", "game", src="tpose", views="four")
    wait_done(q, m)
    assert len(FakeComfy.prompts) == n_prompts + 4
    cd = q.lib.char_dir("hiep_si")
    assert all(pose3d_path(cd, "tpose", s).is_file() for s in ("front", "side", "back"))
    cond = next(n for n in FakeComfy.prompts[m.prompt_id].values() if n["class_type"] == "Pixal3DMultiViewConditioning")
    assert {"front", "left", "right", "back"} <= set(cond["inputs"])
    assert "metallic" not in FakeComfy.prompts[m.prompt_id]["36"]["inputs"]   # nhân vật: vải không ánh kim
    assert m.outputs["back"] == "input_back.png" and (q.result_dir(m) / "input_side.png").is_file()
    with pytest.raises(ValueError):
        q.submit_model3d("hiep_si", "nope")


def test_api_model3d_limits(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.setup.detect import Hardware

    monkeypatch.setattr(main.gen, "lib", type(main.gen.lib)(tmp_path / "lib"))
    main.gen.lib.save_character("Hiệp Sĩ", "a knight", "hd", png(20, 20))
    submitted = []
    monkeypatch.setattr(main.gen, "submit_model3d", lambda *a: (submitted.append(a), _FakeJob())[1])

    def fake_scan(vram):
        hw = Hardware(os="Windows", gpus=[{"name": "RTX", "vram_gb": vram}], vram_gb=vram, ram_gb=32, disk_free_gb=500)
        return lambda comfy: (hw, {"groups": [], "support": {}})

    c = TestClient(main.app)
    monkeypatch.setattr(main, "_cached_scan", fake_scan(12))
    o = c.get("/api/model3d/options").json()
    allowed = {q["key"]: q["allowed"] for q in o["qualities"]}
    assert allowed == {"game": True, "balanced": True, "detail": False}
    assert not o["blocked"] and "Colab" in o["message"]
    assert c.post("/api/characters/hiep_si/model3d", json={"quality": "detail"}).status_code == 400
    assert c.post("/api/characters/hiep_si/model3d", json={"quality": "game"}).status_code == 200
    assert submitted[-1] == ("hiep_si", "pixal3d", "game", "tpose", False, None, "front")
    monkeypatch.setattr(main, "_cached_scan", fake_scan(6))
    o = c.get("/api/model3d/options").json()
    assert o["blocked"] and "Colab" in o["message"]
    assert c.post("/api/characters/hiep_si/model3d", json={"quality": "game"}).status_code == 400
    monkeypatch.setattr(main, "_cached_scan", fake_scan(24))
    assert all(q["allowed"] for q in c.get("/api/model3d/options").json()["qualities"])
    assert c.get("/model3d").status_code == 200
    assert c.get("/static/vendor/three/build/three.module.min.js").status_code == 200


class _FakeJob:
    def to_dict(self):
        return {"id": "x"}


def _textured_glb(color):
    """GLB một tam giác có texture màu nền (PNG nhúng), như SaveGLB của ComfyUI xuất."""
    import struct as st
    tex = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(tex, "PNG")
    tex = tex.getvalue()
    pos = st.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    pad = b"\x00" * (-len(tex) % 4)
    binary = pos + tex + pad
    gltf = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binary)}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(pos)},
                            {"buffer": 0, "byteOffset": len(pos), "byteLength": len(tex)}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
            "images": [{"bufferView": 1, "mimeType": "image/png"}], "textures": [{"source": 0}],
            "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}]}
    return glb.write(gltf, binary)


def test_glb_recolor_pulls_texture_toward_reference():
    washed = _textured_glb((200, 170, 175))          # hồng nhạt, bệch
    ref = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ref.paste((220, 80, 110, 255), (5, 5, 35, 35))     # hồng đậm trong ảnh gốc
    buf = io.BytesIO()
    ref.save(buf, "PNG")
    out = glb.recolor(washed, buf.getvalue(), strength=1.0)
    gltf, binary = glb.read(out)
    bv = gltf["bufferViews"][1]
    tex = Image.open(io.BytesIO(binary[bv["byteOffset"]: bv["byteOffset"] + bv["byteLength"]])).convert("RGB")
    r, g, b = tex.getpixel((3, 3))
    assert abs(r - 220) < 25 and abs(g - 80) < 25 and abs(b - 110) < 25
    # vị trí đỉnh giữ nguyên
    pv = gltf["bufferViews"][0]
    assert binary[pv["byteOffset"]: pv["byteOffset"] + 36] == glb.read(washed)[1][:36]
