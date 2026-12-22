import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const STATUS = { queued: "Đang chờ", submitting: "Chuẩn bị ảnh", waiting: "Trong hàng đợi ComfyUI", running: "Đang dựng 3D",
  saving: "Đang lưu", done: "Xong", error: "Lỗi", cancelled: "Đã huỷ" };
const ACTIVE = ["queued", "submitting", "waiting", "running", "saving"];

let opts = null, chars = [], current = null, jobs = [], shownJob = null, timer = null, imgVer = Date.now();

async function api(path, reqOpts = {}) {
  const r = await fetch(path, reqOpts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}

// ---------------- khung xem 3D ----------------
const canvas = $("#view");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.NoToneMapping;
const scene = new THREE.Scene();
// ánh sáng môi trường trung tính (phòng studio) + một đèn chính nhẹ: màu không bị cháy sáng, bệch
scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.9;
const camera = new THREE.PerspectiveCamera(35, 4 / 3, 0.01, 100);
camera.position.set(0, 1, 3);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
const sun = new THREE.DirectionalLight(0xffffff, 0.9);
sun.position.set(2, 4, 3);
scene.add(sun);
const grid = new THREE.GridHelper(4, 20, 0x667085, 0x3a4050);
scene.add(grid);
let model = null, home = null;

function resize() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(canvas);

function frame() {
  if (model && $("#spin").checked) model.rotation.y += 0.006;
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

function fitCamera() {
  if (!home) return;
  camera.position.copy(home.pos);
  controls.target.copy(home.target);
  controls.update();
}

function setWire(on) {
  model?.traverse((o) => { if (o.isMesh) [].concat(o.material).forEach((m) => { m.wireframe = on; }); });
}

// "Màu gốc": thay vật liệu bằng loại không đổ bóng để thấy đúng màu texture
function setUnlit(on) {
  model?.traverse((o) => {
    if (!o.isMesh) return;
    if (!o.userData.pbr) {
      o.userData.pbr = o.material;
      const m = o.material;
      o.userData.flat = new THREE.MeshBasicMaterial({ map: m.map || null, color: m.map ? 0xffffff : m.color, vertexColors: !!m.vertexColors });
    }
    o.material = on ? o.userData.flat : o.userData.pbr;
  });
  setWire($("#wire").checked);
}

async function showModel(j) {
  if (paint.on) stopPaint(false);
  shownJob = j.id;
  renderJobs();
  $("#view-empty").hidden = false;
  $("#view-empty").textContent = "Đang tải model…";
  const raw = $("#raw").checked && j.outputs.raw;
  const url = `/api/gen/jobs/${j.id}/file/${raw ? "model_raw.glb" : "model.glb"}?v=${j.outputs.bytes || 0}`;
  try {
    const gltf = await new GLTFLoader().loadAsync(url);
    if (shownJob !== j.id) return;
    if (model) scene.remove(model);
    const root = new THREE.Group();
    const obj = gltf.scene;
    // đặt model đứng trên mặt lưới, cao 1,8 đơn vị (cỡ người), tâm ở giữa
    const box = new THREE.Box3().setFromObject(obj);
    const size = box.getSize(new THREE.Vector3());
    const s = 1.8 / Math.max(size.y, size.x, size.z, 1e-6);
    obj.scale.setScalar(s);
    const b2 = new THREE.Box3().setFromObject(obj);
    const c = b2.getCenter(new THREE.Vector3());
    obj.position.sub(new THREE.Vector3(c.x, b2.min.y, c.z));
    root.add(obj);
    scene.add(root);
    model = root;
    setUnlit($("#unlit").checked);
    let tris = 0, verts = 0;
    obj.traverse((o) => {
      if (o.isMesh && o.geometry) {
        const g = o.geometry;
        verts += g.attributes.position?.count || 0;
        tris += g.index ? g.index.count / 3 : (g.attributes.position?.count || 0) / 3;
      }
    });
    const h = b2.max.y - b2.min.y;
    home = { pos: new THREE.Vector3(0, h * 0.6, h * 2.2), target: new THREE.Vector3(0, h * 0.5, 0) };
    fitCamera();
    $("#view-empty").hidden = true;
    const mb = (j.outputs.bytes || 0) / 1048576;
    $("#view-info").hidden = false;
    $("#view-info").textContent = `${Math.round(tris).toLocaleString("vi-VN")} mặt · ${verts.toLocaleString("vi-VN")} đỉnh · ${mb.toFixed(1)} MB`;
    const dl = $("#dl");
    dl.hidden = false;
    dl.href = url;
    dl.download = `${j.character}_3d_${j.id}.glb`;
    $("#paint-on").hidden = !!raw;
    $("#p-reset").hidden = !j.outputs.painted;
  } catch (e) {
    $("#view-empty").textContent = "Không mở được model: " + e.message;
  }
}

$("#wire").addEventListener("change", (e) => setWire(e.target.checked));
$("#unlit").addEventListener("change", (e) => setUnlit(e.target.checked));
$("#raw").addEventListener("change", () => { const j = jobs.find((x) => x.id === shownJob); if (j) showModel(j); });
$("#grid").addEventListener("change", (e) => { grid.visible = e.target.checked; });
$("#reset-cam").addEventListener("click", () => { if (model) model.rotation.y = 0; fitCamera(); });

// ---------------- tô sửa texture ----------------
// Tô thẳng lên texture màu của model: chuột trái tô, chuột phải xoay. Cỡ cọ tính theo điểm ảnh màn hình
// rồi đổi sang texel theo mật độ texture của tam giác đang trỏ, nên cọ trông đều dù phóng to hay thu nhỏ.
const paint = { on: false, cvs: null, ctx: null, tex: null, undo: [], dirty: false, down: false, last: null };
const ray = new THREE.Raycaster();

async function startPaint() {
  const j = jobs.find((x) => x.id === shownJob);
  if (!j || !model) return;
  $("#p-msg").textContent = "Đang mở texture…";
  try {
    const r = await fetch(`/api/gen/jobs/${j.id}/texture`);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const bmp = await createImageBitmap(await r.blob());
    const cvs = document.createElement("canvas");
    cvs.width = bmp.width; cvs.height = bmp.height;
    const ctx = cvs.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(bmp, 0, 0);
    const tex = new THREE.CanvasTexture(cvs);
    tex.flipY = false;
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
    tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
    model.traverse((o) => {
      if (!o.isMesh) return;
      for (const m of [o.userData.pbr || o.material, o.userData.flat].filter(Boolean)) {
        if (m.map) { m.map = tex; m.needsUpdate = true; }
      }
    });
    Object.assign(paint, { on: true, cvs, ctx, tex, undo: [], dirty: false, job: j.id });
    $("#spin").checked = false;
    model.rotation.y = 0;
    controls.mouseButtons = { LEFT: null, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.ROTATE };
    $("#paint-bar").hidden = false;
    $("#paint-on").hidden = true;
    $(".m3-view-wrap").classList.add("painting");
    $("#p-msg").textContent = "";
  } catch (e) {
    $("#p-msg").textContent = "Không mở được texture: " + e.message;
    $("#paint-bar").hidden = false;
  }
}

function stopPaint(reload = true) {
  if (paint.on && paint.dirty && reload && !confirm("Bỏ các nét tô chưa lưu?")) return false;
  paint.on = false;
  paint.down = false;
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
  $("#paint-bar").hidden = true;
  $(".m3-view-wrap").classList.remove("painting");
  const j = jobs.find((x) => x.id === shownJob);
  if (reload && j) showModel(j);
  return true;
}

function hitAt(ev) {
  const r = canvas.getBoundingClientRect();
  const ndc = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const hit = ray.intersectObject(model, true).find((h) => h.uv && h.face);
  if (!hit) return null;
  // mật độ texel quanh điểm trỏ: diện tích tam giác trên texture / trên màn hình
  const g = hit.object.geometry, uv = g.attributes.uv, f = hit.face;
  const W = paint.cvs.width, H = paint.cvs.height;
  const scr = [f.a, f.b, f.c].map((i) => {
    const p = new THREE.Vector3().fromBufferAttribute(g.attributes.position, i).applyMatrix4(hit.object.matrixWorld).project(camera);
    return [(p.x + 1) / 2 * r.width, (1 - p.y) / 2 * r.height];
  });
  const tx = [f.a, f.b, f.c].map((i) => [uv.getX(i) * W, uv.getY(i) * H]);
  const area = (q) => Math.abs((q[1][0] - q[0][0]) * (q[2][1] - q[0][1]) - (q[2][0] - q[0][0]) * (q[1][1] - q[0][1])) / 2;
  const ratio = Math.sqrt(area(tx) / Math.max(area(scr), 1e-6));
  const u = ((hit.uv.x % 1) + 1) % 1, v = ((hit.uv.y % 1) + 1) % 1;
  return { x: u * W, y: v * H, ratio: Math.min(Math.max(ratio, 0.05), 50) };
}

function dab(h) {
  const size = +$("#p-size").value / 2;
  const rad = Math.max(1, size * h.ratio);
  const a = +$("#p-alpha").value / 100;
  const col = $("#p-color").value;
  const rgb = [1, 3, 5].map((i) => parseInt(col.slice(i, i + 2), 16)).join(",");
  const grad = paint.ctx.createRadialGradient(h.x, h.y, 0, h.x, h.y, rad);
  grad.addColorStop(0, `rgba(${rgb},${a})`);
  grad.addColorStop(0.6, `rgba(${rgb},${a * 0.8})`);
  grad.addColorStop(1, `rgba(${rgb},0)`);
  paint.ctx.fillStyle = grad;
  paint.ctx.beginPath();
  paint.ctx.arc(h.x, h.y, rad, 0, Math.PI * 2);
  paint.ctx.fill();
  paint.tex.needsUpdate = true;
  paint.dirty = true;
}

function pickColor(h) {
  const d = paint.ctx.getImageData(Math.floor(h.x), Math.floor(h.y), 1, 1).data;
  $("#p-color").value = "#" + [d[0], d[1], d[2]].map((x) => x.toString(16).padStart(2, "0")).join("");
  $("#p-pick").checked = false;
}

canvas.addEventListener("pointerdown", (ev) => {
  if (!paint.on || ev.button !== 0) return;
  const h = hitAt(ev);
  if (!h) return;
  if ($("#p-pick").checked || ev.altKey) { pickColor(h); return; }
  paint.undo.push(paint.ctx.getImageData(0, 0, paint.cvs.width, paint.cvs.height));
  if (paint.undo.length > 12) paint.undo.shift();
  paint.down = true;
  paint.last = [ev.clientX, ev.clientY];
  canvas.setPointerCapture(ev.pointerId);
  dab(h);
});
canvas.addEventListener("pointermove", (ev) => {
  if (!paint.on || !paint.down) return;
  // nội suy theo màn hình để nét không đứt khi kéo nhanh
  const [x0, y0] = paint.last;
  const dist = Math.hypot(ev.clientX - x0, ev.clientY - y0);
  const step = Math.max(1, +$("#p-size").value / 4);
  for (let t = step; t <= dist; t += step) {
    const h = hitAt({ clientX: x0 + (ev.clientX - x0) * t / dist, clientY: y0 + (ev.clientY - y0) * t / dist });
    if (h) dab(h);
  }
  if (dist >= step) paint.last = [ev.clientX, ev.clientY];
});
canvas.addEventListener("pointerup", () => { paint.down = false; });
canvas.addEventListener("pointercancel", () => { paint.down = false; });

$("#paint-on").addEventListener("click", startPaint);
$("#p-off").addEventListener("click", () => stopPaint(true));
$("#p-undo").addEventListener("click", () => {
  const img = paint.undo.pop();
  if (!img) return;
  paint.ctx.putImageData(img, 0, 0);
  paint.tex.needsUpdate = true;
  paint.dirty = paint.undo.length > 0;
});
$("#p-save").addEventListener("click", async () => {
  if (!paint.on) return;
  const btn = $("#p-save");
  btn.disabled = true;
  $("#p-msg").textContent = "Đang lưu…";
  try {
    const blob = await new Promise((ok) => paint.cvs.toBlob(ok, "image/png"));
    const fd = new FormData();
    fd.append("image", blob, "texture.png");
    await api(`/api/gen/jobs/${paint.job}/texture`, { method: "POST", body: fd });
    paint.dirty = false;
    paint.undo = [];
    $("#p-msg").textContent = "Đã lưu vào model.glb";
    await refreshJobs();
    $("#p-reset").hidden = false;
  } catch (e) {
    $("#p-msg").textContent = e.message;
  } finally {
    btn.disabled = false;
  }
});
$("#p-reset").addEventListener("click", async () => {
  if (!confirm("Bỏ hết phần đã tô, quay về model tự động?")) return;
  try {
    await api(`/api/gen/jobs/${shownJob}/texture/reset`, { method: "POST" });
    paint.dirty = false;
    await refreshJobs();
    stopPaint(true);
  } catch (e) { $("#p-msg").textContent = e.message; }
});
window.addEventListener("beforeunload", (e) => { if (paint.on && paint.dirty) e.preventDefault(); });

// ---------------- dữ liệu ----------------
function fillSelect(sel, items, value) {
  sel.innerHTML = items.map((it) =>
    `<option value="${esc(it.key)}" ${it.disabled ? "disabled" : ""}>${esc(it.label)}</option>`).join("");
  const ok = items.find((it) => it.key === value && !it.disabled) || items.find((it) => !it.disabled) || items[0];
  if (ok) sel.value = ok.key;
}

async function loadOptions() {
  opts = await api("/api/model3d/options");
  const st = $("#comfy-state");
  st.textContent = opts.comfy_url ? `ComfyUI đang chạy · ${opts.gpu || "GPU"} ${opts.vram} GB` : "ComfyUI chưa chạy";
  st.className = "pill" + (opts.comfy_url ? " ok" : "");
  fillSelect($("#engine"), opts.engines, "pixal3d");
  fillSelect($("#quality"), opts.qualities.map((q) => ({ key: q.key,
    label: q.allowed ? q.label : `${q.label} · cần ${q.min_vram} GB VRAM`, disabled: !q.allowed })), "game");
  fillSelect($("#src"), opts.sources, "source");
  const notes = [];
  if (opts.message) notes.push(esc(opts.message));
  if (!opts.models_ready && opts.missing_models.length) {
    notes.push(`Còn thiếu mô hình: ${opts.missing_models.map(esc).join(", ")}. Vào <a href="/">Thiết lập</a>, chọn nhóm “Model 3D” rồi bấm cài.`);
  }
  const box = $("#limit-note");
  box.hidden = !notes.length;
  box.className = "note" + (opts.blocked ? " bad" : "");
  box.innerHTML = notes.join("<br>");
  $("#go").disabled = opts.blocked;
}

async function loadChars() {
  chars = await api("/api/characters");
  const sel = $("#char-select");
  if (!chars.length) {
    sel.innerHTML = `<option>Chưa có nhân vật: thêm ở trang Tạo animation</option>`;
    sel.disabled = true;
    $("#go").disabled = true;
    return;
  }
  const want = new URLSearchParams(location.search).get("c") || localStorage.getItem("m3char");
  sel.innerHTML = ["character", "item"].map((kind) => {
    const list = chars.filter((c) => (c.kind || "character") === kind);
    if (!list.length) return "";
    return `<optgroup label="${kind === "item" ? "Vật phẩm" : "Nhân vật"}">` +
      list.map((c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`).join("") + "</optgroup>";
  }).join("");
  if (want && chars.some((c) => c.slug === want)) sel.value = want;
  await pickChar(sel.value);
}

async function pickChar(slug) {
  current = chars.find((c) => c.slug === slug) || null;
  if (!current) return;
  localStorage.setItem("m3char", slug);
  const item = current.kind === "item";
  syncForm();
  shownJob = null;
  await renderSrc();
  await refreshJobs();
  const done = jobs.find((j) => j.status === "done");
  if (done) showModel(done);
  else {
    if (model) { scene.remove(model); model = null; }
    $("#view-info").hidden = true;
    $("#dl").hidden = true;
    $("#view-empty").hidden = false;
    $("#view-empty").textContent = "Chưa có model 3D cho mục này";
  }
}

function syncForm() {
  const item = current?.kind === "item";
  $("#src-wrap").hidden = item;
  $("#redo-wrap").hidden = item || $("#src").value === "source";
}

const POSE_NAME = { tpose: "Chữ T", apose: "Chữ A", source: "Ảnh gốc" };

async function renderSrc() {
  const s = encodeURIComponent(current.slug);
  let html = `<figure><img src="/api/characters/${s}/image?v=${imgVer}" alt=""><figcaption>Ảnh gốc</figcaption></figure>`;
  if (current.kind !== "item") {
    const list = await api(`/api/characters/${s}/pose3d`).catch(() => []);
    html += list.map((p) => `<figure><img src="/api/characters/${s}/pose3d/${p.pose}/${p.side}?v=${imgVer}" alt="">
      <figcaption>Dáng ${esc(POSE_NAME[p.pose]).toLowerCase()}</figcaption></figure>`).join("");
  }
  $("#src-imgs").innerHTML = html;
}

async function refreshJobs() {
  if (!current) return;
  jobs = await api(`/api/gen/jobs?character=${encodeURIComponent(current.slug)}&kind=model3d`);
  renderJobs();
  const busy = jobs.some((j) => ACTIVE.includes(j.status));
  clearTimeout(timer);
  if (busy) timer = setTimeout(async () => {
    const before = new Map(jobs.map((j) => [j.id, j.status]));
    await refreshJobs().catch(() => {});
    const fresh = jobs.find((j) => j.status === "done" && before.get(j.id) && before.get(j.id) !== "done");
    if (fresh) { imgVer = Date.now(); renderSrc(); showModel(fresh); }
  }, 3000);
}

function renderJobs() {
  const ul = $("#jobs");
  if (!jobs.length) { ul.innerHTML = `<li class="sub" style="display:block">Chưa có bản nào</li>`; return; }
  const engine = Object.fromEntries((opts?.engines || []).map((e) => [e.key, e.label.split(" (")[0]]));
  const qual = Object.fromEntries((opts?.qualities || []).map((q) => [q.key, q.label.split(" (")[0]]));
  ul.innerHTML = jobs.map((j) => {
    const thumb = j.outputs?.input ? `<img src="/api/gen/jobs/${j.id}/file/input.png" alt="">` : `<img alt="">`;
    const when = new Date(j.created * 1000).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" });
    const active = ACTIVE.includes(j.status);
    let st = STATUS[j.status] || j.status;
    if (j.status === "waiting" && j.position) st += ` (còn ${j.position} lượt trước)`;
    if (active && j.started) st += ` · ${Math.round((Date.now() / 1000 - j.started) / 60)} phút`;
    const acts = [];
    if (j.status === "done") acts.push(`<button class="small" data-act="show" data-id="${j.id}">Xem</button>`,
      `<a class="btn" href="/api/gen/jobs/${j.id}/file/model.glb" download="${esc(j.character)}_3d_${j.id}.glb">Tải .glb</a>`);
    if (active) acts.push(`<button class="small" data-act="cancel" data-id="${j.id}">Huỷ</button>`);
    else acts.push(`<button class="small" data-act="del" data-id="${j.id}">Xoá</button>`);
    return `<li class="${j.id === shownJob ? "sel" : ""}">${thumb}<div>
      <div class="st"><b>${esc(st)}</b> · ${esc(engine[j.engine] || j.engine)} · ${esc(qual[j.quality] || j.quality)}</div>
      <div class="sub">${when}${j.src && j.src !== "source" ? " · dáng " + esc(POSE_NAME[j.src] || j.src).toLowerCase() : ""}</div>
      ${j.error ? `<div class="error sub">${esc(j.error)}</div>` : ""}
      <div class="acts">${acts.join("")}</div></div></li>`;
  }).join("");
}

$("#jobs").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const j = jobs.find((x) => x.id === b.dataset.id);
  if (!j) return;
  try {
    if (b.dataset.act === "show") showModel(j);
    else if (b.dataset.act === "cancel") await api(`/api/gen/jobs/${j.id}/cancel`, { method: "POST" });
    else if (b.dataset.act === "del") {
      if (!confirm("Xoá bản model 3D này?")) return;
      await api(`/api/gen/jobs/${j.id}`, { method: "DELETE" });
      if (shownJob === j.id && model) { scene.remove(model); model = null; $("#view-info").hidden = true; $("#dl").hidden = true; }
    }
  } catch (err) { alert(err.message); }
  refreshJobs();
});

$("#char-select").addEventListener("change", (e) => pickChar(e.target.value));
["#src", "#engine"].forEach((id) => $(id).addEventListener("change", syncForm));

$("#go").addEventListener("click", async () => {
  if (!current) return;
  const btn = $("#go");
  btn.disabled = true;
  $("#go-msg").textContent = "";
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/model3d`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine: $("#engine").value, quality: $("#quality").value, src: $("#src").value,
        redo_pose: $("#redo").checked }),
    });
    $("#redo").checked = false;
    $("#go-msg").textContent = "Đã xếp hàng. Mỗi model mất vài phút, xong sẽ tự hiện bên phải.";
    await refreshJobs();
  } catch (err) {
    $("#go-msg").textContent = err.message;
  } finally {
    btn.disabled = !!opts?.blocked;
  }
});

(async () => {
  try {
    await loadOptions();
  } catch (e) {
    $("#limit-note").hidden = false;
    $("#limit-note").textContent = "Không đọc được cấu hình: " + e.message;
  }
  await loadChars();
})();
