const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
let opts = null, chars = [], current = null, jobs = [], poseJobs = [], timer = null, poseVer = Date.now();
const STATUS = { queued: "Đang chờ", submitting: "Gửi lên ComfyUI", waiting: "Trong hàng đợi ComfyUI", running: "Đang tạo",
  saving: "Đang lưu", done: "Xong", error: "Lỗi", cancelled: "Đã huỷ" };

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}

async function init() {
  opts = await api("/api/gen/options");
  const st = $("#comfy-state");
  const where = opts.host === "colab" ? "Google Colab" : "Máy này";
  st.textContent = (opts.comfy_url ? `ComfyUI đang chạy · ${where}` : `ComfyUI chưa chạy · ${where}`)
    + (opts.gpu ? ` · ${opts.gpu}` : "");
  st.title = opts.host === "colab"
    ? "Đang dùng GPU của Google Colab. Nhân vật và kết quả lưu trên Google Drive."
    : "Đang dùng ComfyUI trên máy này. Nhân vật và kết quả lưu trong thư mục data.";
  document.title = `Sprite Studio (${where})`;
  st.className = "pill " + (opts.comfy_url ? "ok" : "bad");
  if (!opts.animation_ok || !opts.ready) {
    const w = document.createElement("div");
    w.className = "warn";
    w.innerHTML = !opts.animation_ok
      ? `Máy này ở mức "${esc(opts.support.label)}", không tạo animation được. ${esc(opts.support.note || "")}`
      : `Còn thiếu node hoặc mô hình. Vào <a href="/">Thiết lập</a> để cài bổ sung.`;
    document.querySelector(".results").prepend(w);
    if (!opts.animation_ok) $("#go").disabled = true;
  }
  $("#actions").addEventListener("change", (e) => {
    e.target.parentElement.classList.toggle("on", e.target.checked);
    $("#custom-wrap").hidden = !$('#actions input[value="custom"]').checked;
    $("#custom-tr").hidden = $("#custom-wrap").hidden;
    note();
  });
  $("#view").innerHTML = opts.views.map((v) => `<option>${esc(v)}</option>`).join("");
  ["#variants", "#frames"].forEach((s) => $(s).addEventListener("change", note));
  $("#view").addEventListener("change", renderPose);
  $("#use-source").addEventListener("change", renderPose);
  $("#held").addEventListener("change", () => { poseVer = Date.now(); renderPose(); });
  await loadChars();
  const want = new URLSearchParams(location.search).get("c") || localStorage.getItem("ss_char");
  if (want && chars.some((c) => c.slug === want)) select(want); else if (chars.length) select(chars[0].slug); else showForm();
}

const isItem = (c) => c && c.kind === "item";

async function loadChars() {
  chars = await api("/api/characters");
  const people = chars.filter((c) => !isItem(c)), items = chars.filter(isItem);
  const opt = (c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`;
  $("#char-select").innerHTML =
    (people.length ? `<optgroup label="Nhân vật">${people.map(opt).join("")}</optgroup>` : "") +
    (items.length ? `<optgroup label="Vật phẩm">${items.map(opt).join("")}</optgroup>` : "") +
    `<option value="__new">+ Thêm nhân vật / vật phẩm…</option>`;
  $("#held").innerHTML = `<option value="">Không cầm gì</option>` + items.map(opt).join("");
}

function renderActions() {
  const keys = isItem(current) ? opts.item_actions : opts.actions.map((a) => a.key).filter((k) => !opts.item_actions.includes(k) || k === "custom");
  const list = opts.actions.filter((a) => keys.includes(a.key));
  $("#actions").innerHTML = list.map((a) =>
    `<label title="${esc(a.key)}${a.loop ? " (lặp)" : ""}"><input type="checkbox" value="${esc(a.key)}">${esc(a.label)}</label>`).join("");
  $("#custom-wrap").hidden = true;
  $("#custom-tr").hidden = true;
}

function showForm() {
  $("#char-select").value = "__new";
  $("#char-form").hidden = false;
  $("#char-info").innerHTML = "";
  $("#gen-panel").hidden = true;
  $("#char-del").hidden = true;
}

function select(slug) {
  current = chars.find((c) => c.slug === slug);
  localStorage.setItem("ss_char", slug);
  $("#char-select").value = slug;
  $("#char-form").hidden = true;
  $("#gen-panel").hidden = false;
  $("#export").hidden = false;
  $("#viewer-link").href = `/viewer?c=${encodeURIComponent(slug)}`;
  $("#hd-wrap").hidden = current.style !== "hd";
  $("#char-del").hidden = false;
  const item = isItem(current);
  renderActions();
  // vật phẩm: giữ nguyên hướng ảnh gốc, không vẽ tư thế, không cầm gì
  $("#view").closest("label").hidden = item;
  $("#held-wrap").hidden = item;
  $("#pose-box").hidden = item;
  if (item) $("#view").value = "keep facing direction";
  else if ($("#view").value === "keep facing direction") $("#view").value = "side view";
  $("#held").value = "";
  const sep = opts.library_dir && opts.library_dir.includes("\\") ? "\\" : "/";
  $("#store-info").innerHTML = opts.library_dir
    ? `Animation của ${esc(current.name)} lưu ở: <code>${esc(opts.library_dir + sep + slug + sep + "results")}</code>` +
      ` (mỗi lượt tạo một thư mục: sheet.png, sheet.json, preview.gif và từng frame).` : "";
  $("#res-dir").value = localStorage.getItem("ss_res_" + slug) || `res://sprites/${slug}`;
  $("#char-info").innerHTML = `<img class="src" src="/api/characters/${esc(slug)}/image?t=${Date.now()}" alt="">
    <p class="sub">${isItem(current) ? "Vật phẩm · " : ""}${esc(current.style === "hd" ? "HD vẽ tay" : "Pixel art")} · ${esc(current.subject || "chưa có mô tả")}</p>`;
  $("#results-title").textContent = `Kết quả: ${current.name}`;
  refresh();
  clearInterval(timer);
  timer = setInterval(refresh, 2500);
}

$("#char-del").addEventListener("click", async () => {
  if (!current) return;
  if (!confirm(`Xoá "${current.name}" cùng mọi animation và ảnh tư thế của nó?\nThư mục sẽ được chuyển vào data/trash, lỡ tay vẫn lấy lại được.`)) return;
  try {
    const r = await api(`/api/characters/${encodeURIComponent(current.slug)}`, { method: "DELETE" });
    if (r.trash) alert(`Đã chuyển vào thùng rác:\n${r.trash}`);
    current = null; clearInterval(timer);
    localStorage.removeItem("ss_char");
    await loadChars();
    $("#groups").innerHTML = ""; $("#store-info").textContent = "";
    if (chars.length) select(chars[0].slug); else showForm();
  } catch (err) { alert(err.message); }
});

$("#char-select").addEventListener("change", (e) => (e.target.value === "__new" ? showForm() : select(e.target.value)));
$("#char-cancel").addEventListener("click", () => (current ? select(current.slug) : null));
$('#char-form input[name="image"]').addEventListener("change", (e) => {
  const f = e.target.files[0];
  const img = $("#char-preview");
  if (f) { img.src = URL.createObjectURL(f); img.hidden = false; } else img.hidden = true;
});
$("#char-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#char-error").textContent = "";
  try {
    const c = await api("/api/characters", { method: "POST", body: new FormData(e.target) });
    await loadChars();
    e.target.reset();
    $("#char-preview").hidden = true;
    select(c.slug);
  } catch (err) { $("#char-error").textContent = err.message; }
});

function picked() { return [...document.querySelectorAll("#actions input:checked")].map((i) => i.value); }

function note() {
  const n = picked().length * +$("#variants").value;
  const per = ({ 17: 2.5, 33: 4, 49: 6 }[$("#frames").value] || 4) + 0.3;
  $("#go-note").textContent = n ? `${n} lượt tạo, ước khoảng ${Math.round(n * per)} phút trên RTX 5070.` : "Chọn ít nhất một hành động.";
}

$("#go").addEventListener("click", async () => {
  const actions = picked();
  if (!actions.length) return note();
  if (actions.includes("custom") && !$("#custom").value.trim()) return alert("Hãy mô tả chuyển động tự chọn.");
  const body = { character: current.slug, actions, view: $("#view").value, style: current.style,
    subject: current.subject, custom_motion: $("#custom").value.trim(), variants: +$("#variants").value,
    use_pose: !$("#use-source").checked, smooth: $("#smooth").value, hd_size: +$("#hd-size").value,
    held: isItem(current) ? "" : $("#held").value,
    frames: +$("#frames").value, seed: $("#seed").value === "" ? null : +$("#seed").value };
  try {
    await api("/api/gen/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    document.querySelectorAll("#actions input:checked").forEach((i) => { i.checked = false; i.parentElement.classList.remove("on"); });
    note();
    refresh();
  } catch (err) { alert(err.message); }
});

function elapsed(j) {
  const end = j.finished || Date.now() / 1000;
  const s = Math.max(0, Math.round(end - (j.started || j.created)));
  return s >= 60 ? `${Math.floor(s / 60)} phút ${s % 60}s` : `${s}s`;
}

function card(j) {
  const f = (n) => `/api/gen/jobs/${j.id}/file/${n}`;
  let stage;
  if (j.status === "done") stage = `<img src="${f(j.outputs.gif ? "preview.gif" : "sheet.png")}" alt="">`;
  else {
    const pos = j.status === "queued" && j.position ? ` · còn ${j.position} lượt trước` : "";
    stage = `<div class="wait">${esc(STATUS[j.status] || j.status)}${pos}<br>${["running", "waiting", "submitting", "saving"].includes(j.status) ? elapsed(j) : ""}</div>`;
  }
  const info = j.status === "done"
    ? `${j.outputs.count} frame · ${j.outputs.w}×${j.outputs.h} · ${j.outputs.fps} fps · ${elapsed(j)}`
    : `${esc(STATUS[j.status] || j.status)}`;
  const acts = [];
  if (j.status === "done") {
    acts.push(`<button data-act="choose" data-id="${j.id}">${j.chosen ? "★ Đã chọn" : "☆ Chọn bản này"}</button>`);
    acts.push(`<a href="/api/gen/jobs/${j.id}/zip">Tải zip</a>`);
    acts.push(`<a href="${f("sheet.png")}" target="_blank">Sheet</a>`);
  }
  if (["queued", "submitting", "waiting", "running"].includes(j.status)) acts.push(`<button data-act="cancel" data-id="${j.id}">Huỷ</button>`);
  else acts.push(`<button data-act="delete" data-id="${j.id}">Xoá</button>`);
  const err = j.error ? `<div class="err">${esc(j.error)}</div>` : "";
  return `<div class="res ${j.chosen ? "chosen" : ""}"><div class="stage">${stage}</div>
    <div class="meta">${info} · seed ${j.seed}<br>${esc(j.view)}${j.held ? " · cầm " + esc((chars.find((c) => c.slug === j.held) || {}).name || j.held) : ""}</div>${err}<div class="acts">${acts.join("")}</div></div>`;
}

function render() {
  const labels = Object.fromEntries(opts.actions.map((a) => [a.key, a.label]));
  const by = {};
  for (const j of jobs) (by[j.action] ||= []).push(j);
  $("#results-hint").textContent = jobs.length ? "" : "Chưa có animation nào. Chọn hành động bên trái rồi bấm Tạo.";
  $("#groups").innerHTML = Object.entries(by).map(([a, list]) =>
    `<div class="group"><h3>${esc(labels[a] || a)}</h3><div class="cards">${list.map(card).join("")}</div></div>`).join("");
}

async function refresh() {
  if (!current) return;
  try {
    const q = encodeURIComponent(current.slug);
    const [a, p] = await Promise.all([api(`/api/gen/jobs?character=${q}`), api(`/api/gen/jobs?character=${q}&kind=pose`)]);
    const wasBusy = poseBusy();
    jobs = a; poseJobs = p;
    if (wasBusy && !poseBusy()) poseVer = Date.now();
    render(); renderPose();
  } catch (e) { /* thử lại lần sau */ }
}

const NEEDS_POSE = ["side view", "front view", "three-quarter view", "top-down view", "isometric view"];
function poseBusy() {
  const v = $("#view").value;
  const held = $("#held").value;
  return poseJobs.find((j) => j.view === v && (j.held || "") === held && ["queued", "submitting", "waiting", "running", "saving"].includes(j.status));
}

function renderPose() {
  if (!current) return;
  const v = $("#view").value, stage = $("#pose-stage"), btn = $("#pose-btn");
  const held = $("#held").value;
  const useSrc = (!held && $("#use-source").checked) || !NEEDS_POSE.includes(v);
  $("#use-source").disabled = !!held;      // cầm vật phẩm thì phải vẽ tư thế
  btn.hidden = useSrc;
  $("#pose-flip").hidden = $("#pose-undo").hidden = true;
  if (useSrc) { stage.innerHTML = `<img src="/api/characters/${esc(current.slug)}/image" alt="">`; return; }
  const busy = poseBusy();
  const lastErr = poseJobs.find((j) => j.view === v && (j.held || "") === held && j.status === "error");
  if (busy) {
    stage.textContent = `Đang vẽ tư thế ${v}… (${STATUS[busy.status] || busy.status})`;
    btn.disabled = true;
    return;
  }
  btn.disabled = false;
  const img = new Image();
  img.onload = async () => {
    stage.innerHTML = ""; stage.appendChild(img); btn.textContent = "Vẽ lại tư thế";
    $("#pose-flip").hidden = false;
    try {
      const info = await api(`/api/characters/${encodeURIComponent(current.slug)}/pose/info?view=${encodeURIComponent(v)}&held=${encodeURIComponent(held)}`);
      $("#pose-undo").hidden = !info.has_prev;
    } catch (_) { /* bỏ qua */ }
  };
  img.onerror = () => {
    stage.innerHTML = lastErr ? `<span class="error">${esc(lastErr.error)}</span>` : "Chưa có. Bấm Tạo tư thế để xem trước, hoặc cứ tạo animation, công cụ sẽ tự vẽ.";
    btn.textContent = "Tạo tư thế";
  };
  img.src = `/api/characters/${esc(current.slug)}/pose?view=${encodeURIComponent(v)}&held=${encodeURIComponent(held)}&t=${poseVer}`;
}

$("#pose-btn").addEventListener("click", async () => {
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/pose`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ view: $("#view").value, held: $("#held").value }) });
    refresh();
  } catch (err) { alert(err.message); }
});

async function editPose(op) {
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/pose/edit`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ view: $("#view").value, op, held: $("#held").value }) });
    poseVer = Date.now(); renderPose();
  } catch (err) { alert(err.message); }
}
$("#pose-flip").addEventListener("click", () => editPose("flip"));
$("#pose-undo").addEventListener("click", () => editPose("undo"));

$("#groups").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const { act, id } = b.dataset;
  const j = jobs.find((x) => x.id === id);
  try {
    if (act === "choose") await api(`/api/gen/jobs/${id}/choose`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ chosen: !j.chosen }) });
    if (act === "cancel") await api(`/api/gen/jobs/${id}/cancel`, { method: "POST" });
    if (act === "delete" && confirm("Xoá kết quả này?")) await api(`/api/gen/jobs/${id}`, { method: "DELETE" });
  } catch (err) { alert(err.message); }
  refresh();
});

$("#godot").addEventListener("click", async () => {
  const res = $("#res-dir").value.trim();
  localStorage.setItem("ss_res_" + current.slug, res);
  const url = `/api/characters/${encodeURIComponent(current.slug)}/godot.zip?res_dir=${encodeURIComponent(res)}`;
  const r = await fetch(url);
  if (!r.ok) return alert((await r.json().catch(() => ({}))).detail || "Lỗi xuất file");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await r.blob());
  a.download = `${current.slug}_godot.zip`;
  a.click();
});

init();

// dịch mô tả sang tiếng Anh (Google Dịch, cần mạng)
document.querySelectorAll(".tr-btn").forEach((b) => b.addEventListener("click", async () => {
  const el = $(b.dataset.target), note = b.parentElement.querySelector(".tr-note");
  if (!el.value.trim()) return;
  b.disabled = true; note.textContent = "Đang dịch…";
  try {
    const r = await api("/api/translate", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: el.value }) });
    const old = el.value;
    el.value = r.text;
    note.textContent = r.source_lang === "en" ? "Đã là tiếng Anh." : `Đã dịch. Gốc: ${old}`;
  } catch (err) { note.textContent = err.message; }
  b.disabled = false;
}));
