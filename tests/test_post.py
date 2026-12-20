import json

import numpy as np
from PIL import Image

from app.generate import post


def _figure(w=64, h=96, x=20, hem_shift=0, dy=0, color=(230, 140, 160), skirt=(240, 238, 240)):
    a = np.zeros((h, w, 4), np.uint8)
    a[10 + dy:60 + dy, x:x + 16] = (*color, 255)                 # thân
    a[60 + dy:90 + dy, x - 4 + hem_shift:x + 20 + hem_shift] = (*skirt, 255)   # váy đung đưa
    a[80 + dy:90 + dy, x + hem_shift:x + 12 + hem_shift] = (120, 118, 122, 255)  # bóng xám ở gấu váy
    return Image.fromarray(a, "RGBA")


def test_pick_backdrop_avoids_gray_shadowed_skirt(tmp_path):
    p = tmp_path / "c.png"
    _figure().save(p)
    assert post.pick_backdrop(p) == "green"


def test_pick_backdrop_keeps_gray_when_no_conflict(tmp_path):
    p = tmp_path / "c.png"
    _figure(skirt=(200, 40, 40)).save(p)
    a = np.asarray(Image.open(p)).copy()
    a[80:90, 16:36, :3] = (200, 40, 40)
    Image.fromarray(a).save(p)
    assert post.pick_backdrop(p) == "gray"


def test_swaying_hem_does_not_shift_body(tmp_path):
    hems = [0, 3, -3, 4, -2, 3, -3, 1]
    names = []
    for i, s in enumerate(hems):
        names.append(f"f{i:02d}.png")
        _figure(hem_shift=s).save(tmp_path / names[-1])
    (tmp_path / "sheet.json").write_text(json.dumps({"frames": {f"a {i}.png": {"frame": {}, "duration": 125}
                                                                for i in range(8)}, "meta": {}}))
    st = post.stabilize_result(tmp_path, names, loop=True)
    assert all(o == (0, 0) for o in st["offsets"])


def test_slow_drift_is_removed(tmp_path):
    names = []
    for i in range(8):
        names.append(f"f{i:02d}.png")
        _figure(x=12 + i, hem_shift=(-1) ** i * 2).save(tmp_path / names[-1])
    (tmp_path / "sheet.json").write_text(json.dumps({"frames": {f"a {i}.png": {"frame": {}, "duration": 125}
                                                                for i in range(8)}, "meta": {}}))
    st = post.stabilize_result(tmp_path, names, loop=True)
    xs = []
    for n in names:
        a = np.asarray(Image.open(tmp_path / n))[..., 3]
        ys, x = np.nonzero(a[:40] > 0)
        xs.append(x.min())
    assert max(xs) - min(xs) <= 1
    meta = json.loads((tmp_path / "sheet.json").read_text())
    assert meta["meta"]["size"]["w"] == st["w"] * 8
    assert Image.open(tmp_path / "sheet.png").size == (st["w"] * 8, st["h"])
    assert (tmp_path / "preview.gif").is_file()


def test_fill_small_holes_keeps_real_gaps(tmp_path):
    a = np.zeros((100, 100, 4), np.uint8)
    a[10:90, 20:80] = (200, 150, 160, 255)
    a[30:33, 40:43, 3] = 0          # lỗ nhỏ (mắt bị khoét)
    a[50:80, 45:55, 3] = 0          # khe hở thật, lớn
    p = tmp_path / "pose.png"
    Image.fromarray(a, "RGBA").save(p)
    assert post.fill_small_holes(p) == 9
    b = np.asarray(Image.open(p))
    assert b[31, 41, 3] == 255 and b[60, 50, 3] == 0


def test_merge_pose_restores_missed_skirt_but_not_gaps(tmp_path):
    green = (0, 177, 64)
    raw = np.zeros((120, 100, 3), np.uint8)
    raw[:] = green
    raw[10:70, 30:70] = (220, 130, 150)      # thân hồng
    raw[30:60, 45:55] = green                # khe hở thật giữa tay và thân (màu nền)
    raw[70:110, 25:75] = (245, 245, 248)     # váy trắng
    cut = np.zeros((120, 100, 4), np.uint8)
    cut[..., :3] = raw
    cut[10:70, 30:70, 3] = 255
    cut[30:60, 45:55, 3] = 0
    cut[70:85, 25:75, 3] = 255               # BiRefNet chỉ giữ nửa trên váy
    Image.fromarray(raw).save(tmp_path / "raw.png")
    Image.fromarray(cut, "RGBA").save(tmp_path / "cut.png")
    assert post.merge_pose(tmp_path / "cut.png", tmp_path / "raw.png") == 25 * 50
    out = np.asarray(Image.open(tmp_path / "cut.png"))
    assert out[100, 50, 3] == 255 and out[45, 50, 3] == 0 and out[5, 5, 3] == 0
    post.trim_resize(tmp_path / "cut.png", long_side=64, margin=2)
    assert max(Image.open(tmp_path / "cut.png").size) == 64


def test_edit_pose_flip_and_undo(tmp_path):
    from app.generate.jobs import edit_pose, pose_path, prev_pose_path
    p = pose_path(tmp_path, "side view")
    p.parent.mkdir(parents=True)
    a = np.zeros((4, 4, 4), np.uint8)
    a[:, 0] = 255
    Image.fromarray(a, "RGBA").save(p)
    edit_pose(tmp_path, "side view", "flip")
    assert np.asarray(Image.open(p))[0, 3, 3] == 255
    prev_pose_path(p).write_bytes(b"old")
    cur = p.read_bytes()
    edit_pose(tmp_path, "side view", "undo")
    assert p.read_bytes() == b"old" and prev_pose_path(p).read_bytes() == cur


def test_recover_keeps_dangling_ornament_drops_shadow():
    green = (0, 177, 64)
    raw = np.zeros((100, 100, 3), np.uint8)
    raw[:] = green
    raw[20:80, 40:60] = (220, 130, 150)          # nhân vật
    raw[30:34, 30:33] = (230, 190, 60)            # trâm vàng lủng lẳng, tách rời 7 điểm
    raw[80:84, 30:70] = (0, 90, 30)               # bóng đổ xanh đậm dưới chân
    cut = np.zeros((100, 100, 4), np.uint8)
    cut[..., :3] = raw
    cut[20:80, 40:60, 3] = 255                    # mặt nạ bỏ mất trâm
    n = post.recover(cut, raw, reach=25)
    assert cut[32, 31, 3] == 255 and cut[82, 50, 3] == 0 and n == 12


def test_finish_hd_recovers_trims_and_resizes(tmp_path):
    green = (0, 177, 64)
    frames, raws = [], []
    for i in range(6):
        raw = np.zeros((200, 200, 3), np.uint8)
        raw[:] = green
        raw[40:160, 80:120] = (220, 130, 150)
        raw[60:64, 70:73] = (230, 190, 60)
        cut = np.zeros((200, 200, 4), np.uint8)
        cut[..., :3] = raw
        cut[40:160, 80:120, 3] = 255
        if i % 2:
            cut[60:64, 70:73, 3] = 255            # khung có, khung không: chớp tắt
        frames.append(f"f{i:02d}.png")
        raws.append(f"raw{i:02d}.png")
        Image.fromarray(cut, "RGBA").save(tmp_path / frames[-1])
        Image.fromarray(raw).save(tmp_path / raws[-1])
    (tmp_path / "sheet.json").write_text(json.dumps({"frames": {f"a {i}.png": {"frame": {}, "duration": 100}
                                                                for i in range(6)}, "meta": {}}))
    st = post.finish_hd(tmp_path, frames, raws, loop=True, long_side=64)
    assert max(st["w"], st["h"]) == 64
    alphas = [np.asarray(Image.open(tmp_path / f))[..., 3] for f in frames]
    counts = [int((a > 128).sum()) for a in alphas]
    assert max(counts) - min(counts) <= 2       # trâm có đủ ở mọi khung


def test_real_fps_matches_source_video():
    from app.generate.workflows import real_fps
    info = "32 source frames, loop closes at frame 20 (diff 0.0100), picked [0, 2, 5, 7, 10, 12, 15, 17]"
    assert real_fps(info, "idle", 6) == 6.4          # cách 2,5 khung video 16 fps
    assert real_fps(info, "run", 12) == 8.0
    assert real_fps("", "idle", 6) == 6


def test_item_held_and_delete(tmp_path):
    from app.generate import workflows as w
    from app.generate.jobs import GenQueue, pose_path
    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    q.lib.save_character("Mai", "a girl", "hd", b"png")
    q.lib.save_character("Kiem go", "a wooden sword", "hd", b"png", kind="item")
    js = q.submit("kiem_go", ["coin / item spin"], "side view", "hd", "", "", 1, 1)
    assert js[0].view == "keep facing direction" and not js[0].use_pose and js[0].held == ""
    js = q.submit("mai", ["walk"], "side view", "hd", "", "", 1, 1, use_pose=False, held="kiem_go")
    assert js[0].use_pose and js[0].held == "kiem_go"
    assert pose_path(q.lib.char_dir("mai"), "side view", "kiem_go").name.startswith("side_view__cam_kiem_go")
    try:
        q.submit("mai", ["walk"], "side view", "hd", "", "", 1, 1, held="mai")
        raise AssertionError("phải từ chối")
    except ValueError:
        pass
    g = w.build_pose(w.load_edit_template("hd"), image="a.png", view="side view", style="hd", seed=1, prefix="p",
                     model_files={}, item_image="sword.png", item_desc="a wooden sword")
    loads = [n["inputs"]["image"] for n in g.values() if n["class_type"] == "LoadImage"]
    assert loads == ["a.png", "sword.png"]
    assert "holds a wooden sword" in next(n["inputs"]["text"] for n in g.values() if n["class_type"] == "CLIPTextEncode"
                                            and isinstance(n["inputs"].get("text"), str))
    g = w.build(w.load_template("hd", True), image="x", subject="a girl", action="idle", view="side view",
                custom_motion="", style="hd", seed=1, prefix="sprite_studio/a/i", model_files={}, held="a wooden sword")
    assert "holding a wooden sword" in g["5"]["inputs"]["subject"]
    q.delete_character("mai")
    assert not q.lib.char_dir("mai").exists() and not [j for j in q.jobs.values() if j.character == "mai"]
    assert list((tmp_path / "trash").glob("mai_*/jobs.json"))


def test_pixel_held_item_uses_free_palette_and_grip():
    from app.generate import workflows as w
    # Không cầm vật phẩm: khoá chặt bảng màu theo nhân vật gốc (palette_image)
    g_plain = w.build_pose(w.load_edit_template("pixel"), image="c.png", view="side view", style="pixel",
                           seed=1, prefix="p", model_files={})
    pal_plain = [n for n in g_plain.values() if n["class_type"] == "SK_Palette"]
    assert len(pal_plain) == 1 and pal_plain[0]["inputs"]["source"] == "palette_image"

    # Có vật phẩm cầm tay: dùng bảng màu auto (edit_free) để không làm mất màu riêng của vật phẩm
    g_held = w.build_pose(w.load_edit_template("pixel"), image="c.png", view="keep facing direction", style="pixel",
                          seed=1, prefix="p", model_files={}, item_image="fire_sword.png",
                          item_desc="a red fire sword", grip="two_hands")
    pal_held = [n for n in g_held.values() if n["class_type"] == "SK_Palette"]
    assert len(pal_held) == 1 and pal_held[0]["inputs"]["source"] == "auto"
    prompt = next(n["inputs"]["text"] for n in g_held.values() if n["class_type"] == "CLIPTextEncode"
                  and isinstance(n["inputs"].get("text"), str))
    assert "both hands hold a red fire sword" in prompt
    assert "exact same camera angle and facing direction" in prompt

    anim = w.build(w.load_template("pixel", True), image="x.png", subject="a knight", action="idle",
                   view="keep facing direction", custom_motion="", style="pixel", seed=1,
                   prefix="sprite_studio/a/i", model_files={}, held="a red fire sword", grip="two_hands")
    assert "holding a red fire sword with both hands" in anim["5"]["inputs"]["subject"]


def test_item_center_stabilization_and_pose_cache_invalidation(tmp_path):
    from app.generate.jobs import Library, pose_path
    # Vật phẩm co giãn đối xứng quanh tâm (chiều cao đáy thay đổi từng khung): center_y=True giữ tâm đứng yên
    imgs = []
    for r in (6, 12, 8, 12, 6, 10):
        a = np.zeros((48, 48, 4), np.uint8)
        a[24 - r:24 + r, 24 - r:24 + r] = (255, 200, 30, 255)
        imgs.append(Image.fromarray(a, "RGBA"))
    _, offs_feet = post.stabilize_frames(imgs, loop=True, center_y=False)
    _, offs_center = post.stabilize_frames(imgs, loop=True, center_y=True)
    assert all(o == (0, 0) for o in offs_center)
    assert any(o[1] != 0 for o in offs_feet)

    # Đổi ảnh vật phẩm thì cache tư thế của nhân vật đang cầm vật phẩm đó tự bị xoá
    lib = Library(tmp_path / "lib")
    lib.save_character("Hiep si", "a knight", "pixel", b"png")
    lib.save_character("Kiem lua", "a fire sword", "pixel", b"png1", kind="item")
    p_plain = pose_path(lib.char_dir("hiep_si"), "side view")
    p_held = pose_path(lib.char_dir("hiep_si"), "side view", "kiem_lua", "two_hands")
    p_held.parent.mkdir(parents=True, exist_ok=True)
    p_plain.write_bytes(b"plain")
    p_held.write_bytes(b"held")
    lib.save_character("Kiem lua", "a fire sword", "pixel", b"png2", kind="item")
    assert p_plain.is_file() and not p_held.exists()


def test_multi_held_selection_godot_export_and_trash_restore(tmp_path):
    import io
    import zipfile
    from app.generate import export
    from app.generate.jobs import GenJob, GenQueue

    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    q.lib.save_character("Hiep si", "a knight", "pixel", b"png")
    q.lib.save_character("Kiem lua", "a fire sword", "pixel", b"png", kind="item")

    # Giữ nguyên hướng nhìn nhưng có cầm vật phẩm vẫn bật use_pose và giữ held
    sub = q.submit("hiep_si", ["walk"], "keep facing direction", "pixel", "a knight", "", 1, 1,
                   held="kiem_lua", grip="two_hands")
    assert sub[0].use_pose and sub[0].held == "kiem_lua" and sub[0].grip == "two_hands"
    q.delete(sub[0].id)

    # Tạo 2 job đã xong: 1 walk tay không, 1 walk cầm kiếm lửa
    for jid, held in (("j_plain", ""), ("j_sword", "kiem_lua")):
        j = GenJob(id=jid, character="hiep_si", action="walk", view="side view", style="pixel", seed=1,
                   subject="a knight", status="done", held=held,
                   outputs={"sheet": "sheet.png", "frames": ["f00.png"], "count": 1, "fps": 10, "w": 16, "h": 16})
        d = q.result_dir(j)
        d.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (16, 16), (255, 0, 0, 255)).save(d / "sheet.png")
        q.jobs[jid] = j

    # Chọn bản cầm kiếm không làm mất chọn của bản tay không
    q.set_chosen("j_plain", True)
    q.set_chosen("j_sword", True)
    assert q.jobs["j_plain"].chosen and q.jobs["j_sword"].chosen
    assert set(q.held_sets("hiep_si")) == {"", "kiem_lua"}

    char = q.lib.get_character("hiep_si")
    # Xuất tất cả: có đủ cả walk và walk__kiem_lua trong cùng .tres
    z_all = zipfile.ZipFile(io.BytesIO(export.godot_zip(char, q.list("hiep_si"), q.result_dir)))
    tres_all = z_all.read("hiep_si/hiep_si.tres").decode()
    assert '&"walk"' in tres_all and '&"walk__kiem_lua"' in tres_all

    # Xuất riêng bộ cầm kiếm: đặt tên chuẩn &"walk"
    z_sword = zipfile.ZipFile(io.BytesIO(export.godot_zip(char, q.list("hiep_si"), q.result_dir, held="kiem_lua")))
    tres_sword = z_sword.read("hiep_si/hiep_si.tres").decode()
    assert '&"walk"' in tres_sword and "walk__kiem_lua" not in tres_sword

    # Xoá vào thùng rác rồi khôi phục lại nguyên vẹn cả nhân vật lẫn các job đã tạo
    trash = q.delete_character("hiep_si")
    assert trash and len(q.lib.list_trash()) == 1
    assert q.lib.list_trash()[0]["anim_count"] == 2
    restored = q.restore_character(trash.name)
    assert restored["slug"] == "hiep_si" and len(q.lib.list_trash()) == 0
    assert {"j_plain", "j_sword"} <= set(q.jobs)
    assert (q.result_dir(q.jobs["j_sword"]) / "sheet.png").is_file()


def test_translate_offline_fallback_and_trash_api(tmp_path, monkeypatch):
    import httpx
    from fastapi.testclient import TestClient
    from app import main
    from app.generate.jobs import GenQueue

    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    monkeypatch.setattr(main, "gen", q)

    # Giả lập mất mạng + MyMemory trả về cảnh báo hết quota (responseStatus 429)
    def fake_get(url, **kw):
        if "googleapis" in url:
            raise httpx.ConnectError("offline")
        class Resp:
            def raise_for_status(self): pass
            def json(self):
                return {"responseStatus": 429, "responseData": {"translatedText": "MYMEMORY WARNING: QUOTA EXCEEDED"}}
        return Resp()

    monkeypatch.setattr(httpx, "get", fake_get)
    c = TestClient(main.app)
    r = c.post("/api/translate", json={"text": "nhảy lên chém xuống đất", "mode": "motion"})
    assert r.status_code == 200
    assert "slams" in r.json()["text"] and "MYMEMORY" not in r.json()["text"]

    # Tạo vật phẩm, xoá vào thùng rác, kiểm tra API khôi phục và chặn xoá từ LAN
    buf = np.zeros((16, 16, 4), np.uint8)
    buf[:] = (200, 100, 50, 255)
    import io
    raw = io.BytesIO()
    Image.fromarray(buf, "RGBA").save(raw, "PNG")
    res = c.post("/api/characters", data={"name": "Rương Báu", "subject": "a chest", "style": "pixel", "kind": "item"},
                 files={"image": ("c.png", raw.getvalue(), "image/png")})
    assert res.status_code == 200 and res.json()["kind"] == "item"
    del_res = c.delete("/api/characters/ruong_bau").json()
    tid = del_res["trash_id"]
    assert any(t["id"] == tid for t in c.get("/api/trash").json())
    lan = TestClient(main.app, client=("192.168.1.50", 5000))
    assert lan.post(f"/api/trash/{tid}/restore").status_code == 403
    assert lan.post("/api/open-folder", json={"target": "library"}).status_code == 403
    assert c.post(f"/api/trash/{tid}/restore").status_code == 200
    assert q.lib.get_character("ruong_bau")["name"] == "Rương Báu"


def test_unity_and_atlas_exports(tmp_path, monkeypatch):
    import io
    import zipfile
    from fastapi.testclient import TestClient
    from app import main
    from app.generate import export
    from app.generate.jobs import GenJob, GenQueue

    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    monkeypatch.setattr(main, "gen", q)
    q.lib.save_character("Hiep si", "a knight", "pixel", b"png")
    q.lib.save_character("Kiem lua", "a fire sword", "pixel", b"png", kind="item")

    # 2 animation với kích thước khác nhau: walk (tay không, 2 frame 16x24) và sword slash (cầm kiếm, 3 frame 20x24)
    specs = [
        ("j1", "walk", "", 2, 16, 24, 10.0),
        ("j2", "sword slash", "kiem_lua", 3, 20, 24, 12.0),
    ]
    for jid, action, held, count, fw, fh, fps in specs:
        j = GenJob(id=jid, character="hiep_si", action=action, view="side view", style="pixel", seed=1,
                   subject="a knight", status="done", held=held, loop=(action == "walk"),
                   outputs={"sheet": "sheet.png", "frames": [f"f{i:02d}.png" for i in range(count)],
                            "count": count, "fps": fps, "w": fw, "h": fh})
        d = q.result_dir(j)
        d.mkdir(parents=True, exist_ok=True)
        imgs = [Image.new("RGBA", (fw, fh), (40 * (i + 1), 100, 200, 255)) for i in range(count)]
        post.rebuild_result(d, imgs, fps, gif_scale=1)
        q.jobs[jid] = j

    c = TestClient(main.app)
    r_u = c.get("/api/characters/hiep_si/unity.zip")
    assert r_u.status_code == 200
    zu = zipfile.ZipFile(io.BytesIO(r_u.content))
    unames = set(zu.namelist())
    assert "hiep_si/hiep_si_walk.png" in unames
    assert "hiep_si/hiep_si_walk.png.meta" in unames
    assert "hiep_si/hiep_si_sword_slash__kiem_lua.png.meta" in unames
    meta_txt = zu.read("hiep_si/hiep_si_walk.png.meta").decode()
    assert "spriteMode: 2" in meta_txt and "filterMode: 0" in meta_txt and "name: walk_01" in meta_txt
    manifest = json.loads(zu.read("hiep_si/hiep_si_animations.json").decode())
    assert {a["name"] for a in manifest["animations"]} == {"walk", "sword_slash__kiem_lua"}

    # Atlas gộp cả 2 animation thành 1 ảnh duy nhất 60x48 (max(32, 60) x (24 + 24))
    r_a = c.get("/api/characters/hiep_si/atlas.zip")
    assert r_a.status_code == 200
    za = zipfile.ZipFile(io.BytesIO(r_a.content))
    atlas_im = Image.open(io.BytesIO(za.read("hiep_si_atlas/hiep_si_atlas.png")))
    assert atlas_im.size == (60, 48)
    atlas_json = json.loads(za.read("hiep_si_atlas/hiep_si_atlas.json").decode())
    tags = {t["name"]: t for t in atlas_json["meta"]["frameTags"]}
    assert tags["walk"]["from"] == 0 and tags["walk"]["to"] == 1
    assert tags["sword_slash__kiem_lua"]["from"] == 2 and tags["sword_slash__kiem_lua"]["to"] == 4

    # Lọc riêng bộ cầm kiếm: tên chuẩn sword_slash
    za_sword = zipfile.ZipFile(io.BytesIO(export.atlas_zip(
        q.lib.get_character("hiep_si"), q.list("hiep_si"), q.result_dir, held="kiem_lua"
    )))
    tags_sword = json.loads(za_sword.read("hiep_si_atlas/hiep_si_atlas.json").decode())["meta"]["frameTags"]
    assert len(tags_sword) == 1 and tags_sword[0]["name"] == "sword_slash"


def test_edit_job_anim_frames_fps_and_reset(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.generate.jobs import GenJob, GenQueue

    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    monkeypatch.setattr(main, "gen", q)
    q.lib.save_character("Meo", "a cat", "pixel", b"png")
    j = GenJob(id="j_edit", character="meo", action="idle", view="side view", style="pixel", seed=1,
               subject="a cat", status="done",
               outputs={"sheet": "sheet.png", "frames": ["f00.png", "f01.png", "f02.png", "f03.png"],
                        "count": 4, "fps": 8.0, "w": 16, "h": 16})
    d = q.result_dir(j)
    d.mkdir(parents=True, exist_ok=True)
    imgs = [Image.new("RGBA", (16, 16), (i * 60, 50, 50, 255)) for i in range(4)]
    post.rebuild_result(d, imgs, 8.0, gif_scale=1)
    q.jobs[j.id] = j

    c = TestClient(main.app)
    # Bỏ frame f01.png và đổi FPS lên 15
    r = c.post("/api/gen/jobs/j_edit/edit", json={"fps": 15, "keep_frames": ["f00.png", "f02.png", "f03.png"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 3 and body["fps"] == 15.0 and body["edited"] and body["has_backup"]
    assert Image.open(d / "sheet.png").size == (48, 16)
    assert not (d / "f03.png").exists()

    # LAN không được sửa
    lan = TestClient(main.app, client=("192.168.1.99", 5000))
    assert lan.post("/api/gen/jobs/j_edit/edit", json={"fps": 12}).status_code == 403

    # Khôi phục lại bản gốc 4 frame, 8 fps
    r_reset = c.post("/api/gen/jobs/j_edit/edit", json={"reset": True})
    assert r_reset.status_code == 200
    assert r_reset.json()["count"] == 4 and r_reset.json()["fps"] == 8.0 and not r_reset.json()["has_backup"]
    assert Image.open(d / "sheet.png").size == (64, 16)

    # Xoá job có thư mục con _backup không bị lỗi rmdir
    q.edit_job_anim("j_edit", fps=12)
    assert (d / "_backup").is_dir()
    q.delete("j_edit")
    assert not d.exists()


def test_rename_and_duplicate_character(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.generate.jobs import GenJob, GenQueue, pose_path

    q = GenQueue(tmp_path, lambda: None, lambda: {}, poll=0.01)
    monkeypatch.setattr(main, "gen", q)
    q.lib.save_character("Hiep si", "a knight", "pixel", b"png_hero")
    q.lib.save_character("Kiem cu", "an old sword", "pixel", b"png_sword", kind="item")
    p_held = pose_path(q.lib.char_dir("hiep_si"), "side view", "kiem_cu")
    p_held.parent.mkdir(parents=True, exist_ok=True)
    p_held.write_bytes(b"pose_data")

    j = GenJob(id="j_k", character="hiep_si", action="walk", view="side view", style="pixel", seed=1,
               subject="a knight", status="done", held="kiem_cu")
    q.jobs[j.id] = j

    c = TestClient(main.app)
    # Đổi tên vật phẩm: tự cập nhật job.held và đổi tên file pose __cam_kiem_cu -> __cam_kiem_thanh
    r_ren_item = c.post("/api/characters/kiem_cu/rename", json={"name": "Kiếm Thánh"})
    assert r_ren_item.status_code == 200 and r_ren_item.json()["slug"] == "kiem_thanh"
    assert q.jobs["j_k"].held == "kiem_thanh"
    assert pose_path(q.lib.char_dir("hiep_si"), "side view", "kiem_thanh").is_file()

    # Đổi tên nhân vật: di chuyển thư mục và cập nhật job.character
    r_ren_char = c.post("/api/characters/hiep_si/rename", json={"name": "Kỵ Sĩ Rồng"})
    assert r_ren_char.status_code == 200 and r_ren_char.json()["slug"] == "ky_si_rong"
    assert q.jobs["j_k"].character == "ky_si_rong"
    assert not q.lib.char_dir("hiep_si").exists()

    # Nhân bản nhân vật: sao chép ảnh gốc và ảnh tư thế
    r_dup = c.post("/api/characters/ky_si_rong/duplicate", json={"name": ""})
    assert r_dup.status_code == 200
    dup = r_dup.json()
    assert dup["slug"] == "ky_si_rong_ban_sao"
    assert (q.lib.char_dir(dup["slug"]) / "source.png").read_bytes() == b"png_hero"
    assert pose_path(q.lib.char_dir(dup["slug"]), "side view", "kiem_thanh").is_file()




def test_pose_candidates_pick(tmp_path):
    from app.generate.jobs import pick_pose, pose_candidates_dir, pose_path, prev_pose_path
    d = pose_candidates_dir(tmp_path, "side view", "du", "right_hand")
    d.mkdir(parents=True)
    (d / "c0.png").write_bytes(b"a")
    (d / "c1.png").write_bytes(b"b")
    p = pose_path(tmp_path, "side view", "du", "right_hand")
    p.write_bytes(b"a")
    pick_pose(tmp_path, "side view", "du", "right_hand", "c1.png")
    assert p.read_bytes() == b"b" and prev_pose_path(p).read_bytes() == b"a"
    try:
        pick_pose(tmp_path, "side view", "du", "right_hand", "../x.png")
        raise AssertionError
    except ValueError:
        pass
