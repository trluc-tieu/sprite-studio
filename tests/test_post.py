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
    assert "holding a wooden sword" in next(n["inputs"]["text"] for n in g.values() if n["class_type"] == "CLIPTextEncode"
                                            and isinstance(n["inputs"].get("text"), str))
    g = w.build(w.load_template("hd", True), image="x", subject="a girl", action="idle", view="side view",
                custom_motion="", style="hd", seed=1, prefix="sprite_studio/a/i", model_files={}, held="a wooden sword")
    assert "holding a wooden sword" in g["5"]["inputs"]["subject"]
    q.delete_character("mai")
    assert not q.lib.char_dir("mai").exists() and not [j for j in q.jobs.values() if j.character == "mai"]
    assert list((tmp_path / "trash").glob("mai_*/jobs.json"))
