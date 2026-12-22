"""Thử luồng tạo model 3D (Pixal3D / TRELLIS.2) với một ComfyUI giả (không cần GPU)."""
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest
from PIL import Image

from app.generate import glb, model3d
from app.generate.jobs import GenQueue, pose3d_path

GLB = b"glTF\x02\x00\x00\x00" + b"\x00" * 64


def png_bytes(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def png(w, h, color=(200, 50, 50, 255), mode="RGBA"):
    buf = io.BytesIO()
    Image.new(mode, (w, h), color).save(buf, "PNG")
    return buf.getvalue()


# ---------- đồ thị ----------

@pytest.mark.parametrize("engine", list(model3d.ENGINES))
@pytest.mark.parametrize("quality", list(model3d.QUALITIES))
@pytest.mark.parametrize("matte", [False, True])
def test_graph_links_are_valid(engine, quality, matte):
    files = {k: model3d.FILES[k][2] for k in model3d.FILES}
    g = model3d.build(image="sprite_studio/a.png", engine=engine, quality=quality, seed=5, prefix="sprite_studio/a/3d_x",
                      files=files, matte=matte)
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
    assert not any(n["class_type"].startswith("MoGe") for n in g.values())   # FOV cố định, không đoán phối cảnh
    if engine == "pixal3d":
        assert g["7"]["inputs"]["camera_angle_x"] == model3d.PIXAL_FOV
    assert g["7"]["class_type"] == ("Pixal3DConditioning" if engine == "pixal3d" else "Trellis2Conditioning")
    assert ("metallic" in g["36"]["inputs"]) == (not matte)
    assert g["30"]["inputs"]["target_face_count"] == model3d.QUALITIES[quality]["faces"]
    assert g["29"]["inputs"]["sign_mode"] == "solid" and "sign_mode.fill" in g["29"]["inputs"]


def test_pick_files_by_keyword():
    options = {
        "UNETLoader": ["wan.gguf", "3d/Pixal3D_int8.safetensors", "trellis_2_int8_convrot.safetensors"],
        "VAELoader": ["ae.safetensors", "trellis_2_shape_vae_bf16.safetensors", "my_texture_vae.safetensors"],
        "CLIPVisionLoader": ["dino_v3_vit_l.safetensors"],
        "LoadMoGeModel": ["moge_2_vitl_normal_fp16.safetensors"],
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

    j = q.submit_model3d("kiem_lua", "pixal3d", "game", src="tpose")
    assert j.src == "source"                              # vật phẩm: luôn dùng ảnh gốc
    wait_done(q, j)
    d = q.result_dir(j)
    assert (d / "model_raw.glb").read_bytes() == GLB
    assert (d / "model.glb").is_file() and "post_error" in j.outputs     # GLB giả không chỉnh màu được: giữ nguyên
    assert Image.open(d / "input.png").size == (1024, 1024)
    assert j.outputs["model"] == "model.glb"
    p = FakeComfy.prompts[j.prompt_id]
    assert any(n["class_type"] == "Pixal3DConditioning" for n in p.values())
    assert "metallic" in p["36"]["inputs"]               # vũ khí giữ ánh kim loại

    k = q.submit_model3d("hiep_si", "trellis2", "game", src="apose")
    wait_done(q, k)
    assert pose3d_path(q.lib.char_dir("hiep_si"), "apose").is_file()
    assert (q.result_dir(k) / "model.glb").is_file()
    assert [x.id for x in q.list("hiep_si", "model3d")] == [k.id]
    assert q.list("hiep_si") == []                # không lẫn vào danh sách animation
    n_prompts = len(FakeComfy.prompts)
    k2 = q.submit_model3d("hiep_si", "trellis2", "game", src="apose")    # dùng lại dáng chữ A đã có
    wait_done(q, k2)
    assert len(FakeComfy.prompts) == n_prompts + 1
    m = q.submit_model3d("hiep_si", "pixal3d", "game", src="tpose")
    wait_done(q, m)
    assert pose3d_path(q.lib.char_dir("hiep_si"), "tpose").is_file()
    assert "metallic" not in FakeComfy.prompts[m.prompt_id]["36"]["inputs"]   # nhân vật: vải không ánh kim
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
    assert submitted[-1] == ("hiep_si", "pixal3d", "game", "source", False, None)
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


def test_upright_fixes_forward_lean():
    """Hình người (thân + đầu) ngả trước 17 độ như Pixal3D dựng từ một ảnh: dựng thẳng lại, giữ chân trên đất."""
    import struct as st
    trimesh = pytest.importorskip("trimesh")
    body = trimesh.creation.cylinder(radius=0.15, height=1.0, sections=24)
    body.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))   # trục Y
    head = trimesh.creation.icosphere(radius=0.2)
    head.apply_translation([0, 0.65, 0])
    m = trimesh.util.concatenate([body, head])
    m.apply_transform(trimesh.transformations.rotation_matrix(np.radians(17), [1, 0, 0]))  # đầu chúi về +Z
    data = m.export(file_type="glb")
    out, fwd, side = glb.upright(data)
    assert 13 < fwd < 21 and abs(side) < 2
    gltf, binary = glb.read(out)
    v = glb._accessor_array(gltf, binary, gltf["meshes"][0]["primitives"][0]["attributes"]["POSITION"])[0]
    f2, s2 = glb.lean_angles(v)
    assert abs(f2) < 2 and abs(s2) < 2
    # lệch nhỏ thì để nguyên
    assert glb.upright(out)[0] == out



def test_glb_straighten_wedge_body():
    """Thân hình nêm (mặt trước phẳng, đáy chìa ra sau) được cân lại trước/sau quanh trục cổ; đầu giữ nguyên."""
    trimesh = pytest.importorskip("trimesh")
    parts = []
    for i in range(10):   # thân: mặt trước ở z=+0.05, mặt sau càng xuống thấp càng chìa ra sau
        back = 0.05 + 0.03 * (9 - i)
        b = trimesh.creation.box(extents=(0.4, 0.1, 0.05 + back))
        b.apply_translation((0, 0.05 + i * 0.1, (0.05 - back) / 2))
        parts.append(b)
    neck = trimesh.creation.box(extents=(0.1, 0.1, 0.05)); neck.apply_translation((0, 1.05, 0))
    head = trimesh.creation.box(extents=(0.5, 0.5, 0.4)); head.apply_translation((0, 1.35, 0))
    data = trimesh.util.concatenate(parts + [neck, head]).export(file_type="glb")
    out, change = glb.straighten(data)
    assert change > 0.3
    v = trimesh.load(io.BytesIO(out), file_type="glb", force="mesh", process=False).vertices
    low = v[v[:, 1] < 0.12]
    assert low[:, 2].max() > 0.1 and low[:, 2].min() > -0.25          # trước: [+0.05, -0.32]
    assert -low[:, 2].min() < 2 * low[:, 2].max()                        # trước/sau gần cân (trước đó 6,4 lần)
    top = v[v[:, 1] > 1.2]
    assert np.allclose(top[:, 2].min(), -0.2, atol=1e-4) and np.allclose(top[:, 2].max(), 0.2, atol=1e-4)
    _, c2 = glb.straighten(trimesh.creation.box(extents=(0.3, 1.5, 0.2)).export(file_type="glb"))
    assert c2 < 0.05


def _textured_box_glb(tex_color=(128, 128, 128)):
    """Hộp có UV + texture màu nền đồng nhất (dùng để thử chiếu ảnh và tô texture)."""
    trimesh = pytest.importorskip("trimesh")
    from trimesh.visual import TextureVisuals
    from trimesh.visual.material import PBRMaterial
    m = trimesh.creation.box(extents=(0.6, 1.0, 0.3))
    m.unmerge_vertices()
    # mỗi mặt hộp một ô UV riêng, xếp trên lưới 3x2 (không chồng nhau)
    uv = np.zeros((len(m.vertices), 2))
    normals = m.face_normals
    for fi, face in enumerate(m.faces):
        n = normals[fi]
        axis = int(np.argmax(np.abs(n)))
        cell = axis * 2 + (0 if n[axis] > 0 else 1)
        cx, cy = cell % 3, cell // 3
        other = [a for a in range(3) if a != axis]
        p = m.vertices[face][:, other]
        p = (p - m.bounds[0][other]) / (m.bounds[1][other] - m.bounds[0][other])
        uv[face] = np.stack([(cx + 0.05 + 0.9 * p[:, 0]) / 3, (cy + 0.05 + 0.9 * p[:, 1]) / 2], 1)
    img = Image.new("RGB", (96, 64), tex_color)
    m.visual = TextureVisuals(uv=uv, material=PBRMaterial(baseColorTexture=img))
    return m.export(file_type="glb")


def test_glb_project_front_paints_front_only():
    data = _textured_box_glb()
    ref = Image.new("RGBA", (60, 100), (220, 20, 20, 255))   # bóng ảnh khớp mặt trước của hộp
    out, fit = glb.project_front(data, png_bytes(ref))
    assert fit > 0.9
    tex = np.asarray(Image.open(io.BytesIO(glb.base_texture(out))).convert("RGB")).astype(int)
    red = (tex[..., 0] > 180) & (tex[..., 1] < 60)
    assert 0.05 < red.mean() < 0.3                     # chỉ ô UV của mặt trước (1/6 texture) bị tô
    assert (tex[..., 0] == 128).mean() > 0.6           # các mặt khác giữ nguyên
    # ảnh không khớp bóng (ngang thay vì đứng) thì giữ nguyên model
    same, fit2 = glb.project_front(data, png_bytes(Image.new("RGBA", (100, 30), (220, 20, 20, 255))))
    assert fit2 < 0.75 and same == data


def test_api_model3d_texture_paint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.generate.jobs import GenJob

    monkeypatch.setattr(main.gen, "lib", type(main.gen.lib)(tmp_path / "lib"))
    monkeypatch.setattr(main.gen, "index", tmp_path / "jobs.json")
    j = GenJob(id="m3test0001", character="hero", action="model3d", view="front view", style="hd", seed=1,
               subject="", kind="model3d", status="done", outputs={"model": "model.glb"})
    main.gen.jobs[j.id] = j
    d = main.gen.result_dir(j)
    d.mkdir(parents=True)
    orig = _textured_box_glb()
    (d / "model.glb").write_bytes(orig)
    c = TestClient(main.app)
    try:
        r = c.get(f"/api/gen/jobs/{j.id}/texture")
        assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (96, 64)
        bad = c.post(f"/api/gen/jobs/{j.id}/texture", files={"image": ("t.png", png_bytes(Image.new("RGB", (10, 10))), "image/png")})
        assert bad.status_code == 400
        green = png_bytes(Image.new("RGB", (96, 64), (0, 255, 0)))
        assert c.post(f"/api/gen/jobs/{j.id}/texture", files={"image": ("t.png", green, "image/png")}).status_code == 200
        assert (d / "model_auto.glb").read_bytes() == orig and j.outputs["painted"]
        tex = Image.open(io.BytesIO(glb.base_texture((d / "model.glb").read_bytes()))).convert("RGB")
        assert tex.getpixel((5, 5)) == (0, 255, 0)
        assert c.post(f"/api/gen/jobs/{j.id}/texture/reset").status_code == 200
        assert (d / "model.glb").read_bytes() == orig and not (d / "model_auto.glb").exists()
    finally:
        main.gen.jobs.pop(j.id, None)
