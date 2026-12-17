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
