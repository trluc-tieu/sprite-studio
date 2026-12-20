const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
let opts = null, chars = [], trashItems = [], current = null, jobs = [], poseJobs = [];
let timer = null, poseVer = Date.now(), editingChar = false, showExtraEffects = false, motionOpen = false;
const trOrig = new Map();

const STATUS = { queued: "Đang chờ", submitting: "Gửi lên ComfyUI", waiting: "Trong hàng đợi ComfyUI", running: "Đang tạo",
  saving: "Đang lưu", done: "Xong", error: "Lỗi", cancelled: "Đã huỷ" };

// Phát hiện chuỗi có ký tự có dấu tiếng Việt để tự động dịch sang tiếng Anh khi cần
const HAS_VI = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]/i;

async function api(path, reqOpts = {}) {
  const r = await fetch(path, reqOpts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}

const isItem = (c) => c && c.kind === "item";
const pathSep = () => (opts?.library_dir && opts.library_dir.includes("\\") ? "\\" : "/");
const joinPath = (...parts) => parts.filter(Boolean).join(pathSep());

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
    if (btn) {
      const old = btn.textContent;
      btn.textContent = "Đã chép ✓";
      setTimeout(() => { btn.textContent = old; }, 1500);
    }
  } catch (_) {
    prompt("Chép đường dẫn dưới đây:", text);
  }
}

async function openLocalFolder(payload) {
  try {
    await api("/api/open-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    alert(err.message);
  }
}

async function init() {
  opts = await api("/api/gen/options");
  const st = $("#comfy-state");
  const where = opts.host === "colab" ? "Google Colab" : "Máy này";
  st.textContent = (opts.comfy_url ? `ComfyUI đang chạy · ${where}` : `ComfyUI chưa chạy · ${where}`)
    + (opts.gpu ? ` · ${opts.gpu}` : "");
  st.title = opts.host === "colab"
    ? "Đang dùng GPU của Google Colab. Nhân vật và kết quả lưu trên Google Drive (MyDrive/SpriteStudio)."
    : "Đang dùng ComfyUI trên máy này. Nhân vật và kết quả lưu trong thư mục data/library.";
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

  // Khôi phục cài đặt tự dịch
  const savedAutoTr = localStorage.getItem("ss_auto_tr");
  $("#auto-tr").checked = savedAutoTr !== "0";
  $("#auto-tr").addEventListener("change", (e) => localStorage.setItem("ss_auto_tr", e.target.checked ? "1" : "0"));

  $("#view").innerHTML = opts.views.map((v) => `<option>${esc(v)}</option>`).join("");
  $("#grip").innerHTML = (opts.grips || [{ key: "auto", label: "Tự động (một tay)" }])
    .map((g) => `<option value="${esc(g.key)}">${esc(g.label)}</option>`).join("");

  $("#actions").addEventListener("change", (e) => {
    e.target.parentElement.classList.toggle("on", e.target.checked);
    syncMotionVisibility();
    note();
  });
  $("#more-actions").addEventListener("click", () => {
    showExtraEffects = !showExtraEffects;
    renderActions();
  });
  $("#motion-toggle").addEventListener("click", () => {
    motionOpen = !motionOpen;
    syncMotionVisibility();
  });

  ["#variants", "#frames"].forEach((s) => $(s).addEventListener("change", note));
  $("#view").addEventListener("change", renderPose);
  $("#use-source").addEventListener("change", renderPose);
  $("#held").addEventListener("change", onHeldChange);
  $("#grip").addEventListener("change", () => { poseVer = Date.now(); renderPose(); });
  $("#kind-in").addEventListener("change", syncFormKind);
  $("#held-filter").addEventListener("change", () => { syncViewerAndExportLinks(); render(); });

  await Promise.all([loadChars(), loadTrash()]);
  const want = new URLSearchParams(location.search).get("c") || localStorage.getItem("ss_char");
  if (want && chars.some((c) => c.slug === want)) select(want);
  else if (chars.length) select(chars[0].slug);
  else showForm("character", false);
}

function syncFormKind() {
  const item = $("#kind-in").value === "item";
  $("#name-in").placeholder = item ? "Kiếm lửa" : "Hiệp sĩ xanh";
  $("#subject-in").placeholder = item
    ? "a glowing fire sword with golden hilt (hoặc gõ tiếng Việt)"
    : "a knight in blue armor (hoặc gõ tiếng Việt)";
  $("#char-save").textContent = editingChar
    ? `Cập nhật ${item ? "vật phẩm" : "nhân vật"}`
    : `Lưu ${item ? "vật phẩm" : "nhân vật"}`;
  $("#img-label").textContent = editingChar
    ? "Đổi ảnh gốc (để trống nếu giữ nguyên ảnh cũ)"
    : "Ảnh (PNG nền trong hoặc nền trơn)";
}

function syncMotionVisibility() {
  const hasCustom = !!$('#actions input[value="custom"]')?.checked;
  const open = hasCustom || motionOpen || !!$("#custom").value.trim();
  $("#custom-wrap").hidden = !open;
  $("#motion-toggle").hidden = hasCustom;
  $("#motion-toggle").textContent = open
    ? "− Ẩn mô tả chuyển động thêm"
    : "+ Thêm mô tả / tinh chỉnh chuyển động (có dịch Việt → Anh)";
  const lbl = $("#custom-label").firstChild;
  if (lbl) {
    lbl.textContent = hasCustom
      ? "Mô tả chuyển động (bắt buộc cho Tự mô tả — tiếng Anh hoặc tiếng Việt) "
      : "Ghi chú chuyển động thêm (tuỳ chọn — kết hợp vào các hành động đã chọn) ";
  }
}

async function loadChars() {
  chars = await api("/api/characters");
  const people = chars.filter((c) => !isItem(c)), items = chars.filter(isItem);
  const opt = (c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`;
  $("#char-select").innerHTML =
    (people.length ? `<optgroup label="Nhân vật (${people.length})">${people.map(opt).join("")}</optgroup>` : "") +
    (items.length ? `<optgroup label="Vật phẩm (${items.length})">${items.map(opt).join("")}</optgroup>` : "") +
    `<option value="__new_char">+ Thêm nhân vật mới…</option>` +
    `<option value="__new_item">+ Thêm vật phẩm mới…</option>`;
  const prevHeld = $("#held").value;
  $("#held").innerHTML = `<option value="">Không cầm gì</option>` + items.map(opt).join("");
  if (prevHeld && items.some((i) => i.slug === prevHeld)) $("#held").value = prevHeld;
  $("#no-item-hint").hidden = items.length > 0;
}

async function loadTrash() {
  try {
    trashItems = await api("/api/trash");
  } catch (_) {
    trashItems = [];
  }
  const btn = $("#trash-toggle");
  btn.hidden = trashItems.length === 0;
  btn.textContent = `Thùng rác (${trashItems.length})`;
  if (!trashItems.length) $("#trash-box").hidden = true;
  renderTrash();
}

function renderTrash() {
  const ul = $("#trash-list");
  if (!trashItems.length) {
    ul.innerHTML = `<li class="sub">Thùng rác trống.</li>`;
    return;
  }
  const canAct = opts?.is_local !== false;
  ul.innerHTML = trashItems.map((t) => {
    const kindLbl = t.kind === "item" ? "Vật phẩm" : "Nhân vật";
    const animInfo = t.anim_count ? ` · ${t.anim_count} anim` : "";
    const acts = canAct
      ? `<div class="trash-acts">
          <button type="button" class="small" data-tact="restore" data-id="${esc(t.id)}">Khôi phục</button>
          <button type="button" class="small danger" data-tact="purge" data-id="${esc(t.id)}" title="Xoá vĩnh viễn khỏi ổ đĩa">Xoá hẳn</button>
        </div>`
      : `<span class="sub">Chỉ khôi phục trên máy chủ</span>`;
    return `<li><div><b>${esc(t.name)}</b><div class="sub">${kindLbl}${animInfo}</div></div>${acts}</li>`;
  }).join("");
}

$("#trash-toggle").addEventListener("click", () => { $("#trash-box").hidden = !$("#trash-box").hidden; });
$("#trash-close").addEventListener("click", () => { $("#trash-box").hidden = true; });
$("#trash-list").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-tact]");
  if (!b) return;
  const { tact, id } = b.dataset;
  const item = trashItems.find((x) => x.id === id);
  try {
    if (tact === "restore") {
      const r = await api(`/api/trash/${encodeURIComponent(id)}/restore`, { method: "POST" });
      await Promise.all([loadChars(), loadTrash()]);
      if (r.character?.slug) select(r.character.slug);
    } else if (tact === "purge") {
      if (!confirm(`Xoá vĩnh viễn "${item?.name || id}" khỏi thùng rác? Thao tác này không hoàn tác được.`)) return;
      await api(`/api/trash/${encodeURIComponent(id)}`, { method: "DELETE" });
      await loadTrash();
    }
  } catch (err) {
    alert(err.message);
  }
});

function renderActions() {
  const checkedBefore = new Set(picked());
  const item = isItem(current);
  $("#more-actions").hidden = item;
  let keys;
  if (item) {
    keys = opts.item_actions;
  } else if (showExtraEffects) {
    keys = opts.actions.map((a) => a.key);
    $("#more-actions").textContent = "− Ẩn hiệu ứng vật phẩm";
  } else {
    keys = opts.actions.map((a) => a.key).filter((k) => !opts.item_actions.includes(k) || k === "custom");
    $("#more-actions").textContent = "+ Hiệu ứng (lơ lửng, phát sáng…)";
  }
  const list = opts.actions.filter((a) => keys.includes(a.key));
  $("#actions").innerHTML = list.map((a) => {
    const on = checkedBefore.has(a.key);
    return `<label class="${on ? "on" : ""}" title="${esc(a.key)}${a.loop ? " (lặp)" : ""}"><input type="checkbox" value="${esc(a.key)}" ${on ? "checked" : ""}>${esc(a.label)}</label>`;
  }).join("");
  syncMotionVisibility();
}

function showForm(defaultKind = "character", editMode = false) {
  editingChar = editMode && !!current;
  $("#char-form").hidden = false;
  $("#char-error").textContent = "";
  const noteEl = $("#char-form .tr-note");
  if (noteEl) noteEl.textContent = "";
  const undoBtn = $("#char-form .tr-undo");
  if (undoBtn) undoBtn.hidden = true;

  if (editingChar) {
    $("#kind-in").value = current.kind || "character";
    $("#name-in").value = current.name;
    $("#name-in").readOnly = opts?.is_local === false;
    $("#subject-in").value = current.subject || "";
    $("#style-in").value = current.style || "pixel";
    $("#char-preview").src = `/api/characters/${esc(current.slug)}/image?t=${Date.now()}`;
    $("#char-preview").hidden = false;
    $("#char-info").innerHTML = "";
  } else {
    $("#char-form").reset();
    $("#name-in").readOnly = false;
    $("#kind-in").value = defaultKind;
    $("#char-select").value = defaultKind === "item" ? "__new_item" : "__new_char";
    $("#char-preview").hidden = true;
    $("#char-info").innerHTML = "";
    $("#gen-panel").hidden = true;
    $("#char-del").hidden = true;
    $("#char-dup").hidden = true;
    $("#char-edit").hidden = true;
  }
  syncFormKind();
}

function onHeldChange() {
  const held = $("#held").value;
  $("#grip-wrap").hidden = !held;
  const thumb = $("#held-thumb");
  if (held) {
    thumb.src = `/api/characters/${esc(held)}/image?t=${Date.now()}`;
    thumb.title = (chars.find((c) => c.slug === held) || {}).name || held;
    thumb.hidden = false;
  } else {
    thumb.hidden = true;
  }
  poseVer = Date.now();
  renderPose();
}

function renderStorageInfo() {
  const box = $("#store-box");
  if (!current || !opts?.library_dir) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const slug = current.slug;
  const charDir = joinPath(opts.library_dir, slug);
  const resDir = joinPath(charDir, "results");
  const posesDir = joinPath(charDir, "poses");
  const comfyDir = opts.comfy_output ? joinPath(opts.comfy_output, slug) : "";
  const isColab = opts.host === "colab";
  const canOpen = !isColab && opts.is_local !== false;

  const colabHint = isColab
    ? `<div class="sub" style="margin-top:4px">Trên Google Drive của bạn: mở <b>MyDrive → SpriteStudio → data → library → ${esc(slug)} → results</b>.</div>`
    : "";

  box.innerHTML = `
    <div class="store-main">
      <span>📁 <b>Nơi lưu animation của ${esc(current.name)}:</b> <code>${esc(resDir)}</code></span>
      <div class="store-actions">
        <button type="button" class="small" data-copy="${esc(resDir)}">Chép đường dẫn</button>
        ${canOpen ? `<button type="button" class="small" data-open="character">Mở thư mục</button>` : ""}
      </div>
    </div>
    ${colabHint}
    <details class="store-more">
      <summary>Chi tiết cấu trúc tệp & thư mục gốc</summary>
      <ul>
        <li><b>Mỗi lượt tạo xong</b> nằm ở một thư mục con <code>${esc(joinPath(resDir, "<mã_job>"))}</code> gồm:
          <code>sheet.png</code> (sprite sheet), <code>sheet.json</code> (toạ độ frame kiểu Aseprite),
          <code>preview.gif</code> (ảnh động xem nhanh) và <code>f00.png…</code> (từng frame rời).</li>
        <li><b>Ảnh gốc & thông tin:</b> <code>${esc(joinPath(charDir, "source.png"))}</code> · <b>Ảnh tư thế bắt đầu:</b> <code>${esc(posesDir)}</code></li>
        ${comfyDir ? `<li><b>Bản xuất thô từ ComfyUI:</b> <code>${esc(comfyDir)}</code>
          ${canOpen ? `<button type="button" class="link-btn" data-open="comfy">(Mở)</button>` : ""}</li>` : ""}
        ${opts.trash_dir ? `<li><b>Thùng rác khi xoá:</b> <code>${esc(opts.trash_dir)}</code></li>` : ""}
      </ul>
    </details>`;
}

$("#store-box").addEventListener("click", (e) => {
  const cp = e.target.closest("button[data-copy]");
  if (cp) return copyText(cp.dataset.copy, cp);
  const op = e.target.closest("button[data-open]");
  if (op && current) openLocalFolder({ target: op.dataset.open, character: current.slug });
});

function updateHeldFilterOptions() {
  const sel = $("#held-filter");
  if (!current || isItem(current)) {
    sel.hidden = true;
    sel.value = "__all";
    return;
  }
  const sets = [];
  for (const j of jobs) {
    const h = j.held || "";
    if (!sets.includes(h)) sets.push(h);
  }
  if (sets.length <= 1 && (!sets.length || sets[0] === "")) {
    sel.hidden = true;
    sel.innerHTML = `<option value="__all">Mọi trang bị</option>`;
    sel.value = "__all";
    return;
  }
  const prev = sel.value || "__all";
  const labelOf = (h) => h ? `Cầm: ${(chars.find((c) => c.slug === h) || {}).name || h}` : "Không cầm gì";
  sel.innerHTML = `<option value="__all">Tất cả trang bị (${jobs.length})</option>` +
    sets.map((h) => `<option value="${esc(h || "__none")}">${esc(labelOf(h))}</option>`).join("");
  sel.value = [...sel.options].some((o) => o.value === prev) ? prev : "__all";
  sel.hidden = false;
}

function syncViewerAndExportLinks() {
  if (!current) return;
  const hf = $("#held-filter").hidden ? "__all" : ($("#held-filter").value || "__all");
  const heldQuery = hf !== "__all" ? `&held=${encodeURIComponent(hf)}` : "";
  $("#viewer-link").href = `/viewer?c=${encodeURIComponent(current.slug)}${heldQuery}`;
}

function select(slug) {
  current = chars.find((c) => c.slug === slug);
  if (!current) return;
  editingChar = false;
  localStorage.setItem("ss_char", slug);
  $("#char-select").value = slug;
  $("#char-form").hidden = true;
  $("#gen-panel").hidden = false;
  $("#export").hidden = false;
  $("#hd-wrap").hidden = current.style !== "hd";
  $("#char-edit").hidden = false;
  $("#char-dup").hidden = opts?.is_local === false;
  $("#char-del").hidden = opts?.is_local === false;

  const item = isItem(current);
  renderActions();
  // vật phẩm: giữ nguyên hướng ảnh gốc, không vẽ tư thế, không cầm gì
  $("#view-wrap").hidden = item;
  $("#equip-box").hidden = item;
  $("#pose-box").hidden = item;
  if (item) $("#view").value = "keep facing direction";
  else if ($("#view").value === "keep facing direction") $("#view").value = "side view";
  $("#held").value = "";
  onHeldChange();

  renderStorageInfo();
  $("#res-dir").value = localStorage.getItem("ss_res_" + slug) || `res://sprites/${slug}`;
  $("#char-info").innerHTML = `<img class="src" src="/api/characters/${esc(slug)}/image?t=${Date.now()}" alt="">
    <p class="sub">${item ? "<b>Vật phẩm</b> · " : "<b>Nhân vật</b> · "}${esc(current.style === "hd" ? "HD vẽ tay" : "Pixel art")} · ${esc(current.subject || "chưa có mô tả tiếng Anh (nên bấm Sửa để thêm)")}</p>`;
  $("#results-title").textContent = `Kết quả: ${current.name}`;
  syncViewerAndExportLinks();
  note();
  refresh();
  clearInterval(timer);
  timer = setInterval(refresh, 2500);
}

$("#char-edit").addEventListener("click", () => { if (current) showForm(current.kind || "character", true); });
$("#char-dup").addEventListener("click", async () => {
  if (!current) return;
  const newName = prompt(`Đặt tên cho bản sao của "${current.name}" (để trống = tự đặt):`, `${current.name} (bản sao)`);
  if (newName === null) return;
  try {
    const c = await api(`/api/characters/${encodeURIComponent(current.slug)}/duplicate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: newName.trim() }),
    });
    await loadChars();
    select(c.slug);
  } catch (err) { alert(err.message); }
});
$("#add-item-quick").addEventListener("click", () => showForm("item", false));

$("#char-del").addEventListener("click", async () => {
  if (!current) return;
  const kindLbl = isItem(current) ? "vật phẩm" : "nhân vật";
  if (!confirm(`Xoá ${kindLbl} "${current.name}" cùng mọi animation và ảnh tư thế của nó?\nMục này sẽ được chuyển vào Thùng rác (data/trash), bạn có thể bấm nút "Thùng rác" ở trên để khôi phục bất cứ lúc nào.`)) return;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}`, { method: "DELETE" });
    current = null; clearInterval(timer);
    localStorage.removeItem("ss_char");
    await Promise.all([loadChars(), loadTrash()]);
    $("#groups").innerHTML = "";
    $("#store-box").hidden = true;
    $("#export").hidden = true;
    if (chars.length) select(chars[0].slug); else showForm("character", false);
  } catch (err) { alert(err.message); }
});

$("#char-select").addEventListener("change", (e) => {
  if (e.target.value === "__new_char") showForm("character", false);
  else if (e.target.value === "__new_item") showForm("item", false);
  else select(e.target.value);
});

$("#char-cancel").addEventListener("click", () => {
  if (current) select(current.slug);
  else if (chars.length) select(chars[0].slug);
});

$('#char-form input[name="image"]').addEventListener("change", (e) => {
  const f = e.target.files[0];
  const img = $("#char-preview");
  if (f) { img.src = URL.createObjectURL(f); img.hidden = false; }
  else if (!editingChar) img.hidden = true;
});

async function translateField(el, mode, noteEl, undoBtn) {
  const text = el.value.trim();
  if (!text) return text;
  if (noteEl) noteEl.textContent = "Đang dịch sang tiếng Anh…";
  const r = await api("/api/translate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, mode }),
  });
  if (r.text && r.text !== el.value) {
    trOrig.set(el, el.value);
    el.value = r.text;
    if (undoBtn) undoBtn.hidden = false;
    if (noteEl) noteEl.textContent = `Đã dịch${r.offline ? " (từ điển nhanh)" : ""}. Gốc: ${trOrig.get(el)}`;
  } else if (noteEl) {
    noteEl.textContent = "Đã là tiếng Anh.";
  }
  return el.value.trim();
}

$("#char-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#char-error").textContent = "";
  try {
    const subjEl = $("#subject-in");
    if ($("#auto-tr").checked && HAS_VI.test(subjEl.value)) {
      try {
        await translateField(subjEl, "subject", $("#char-form .tr-note"), $("#char-form .tr-undo"));
      } catch (_) { /* không dịch được vẫn cho lưu */ }
    }
    const newName = $("#name-in").value.trim();
    if (editingChar && current && newName && newName !== current.name) {
      current = await api(`/api/characters/${encodeURIComponent(current.slug)}/rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: newName }),
      });
    }
    const fd = new FormData(e.target);
    const imgFile = fd.get("image");
    if (imgFile && !imgFile.size) fd.delete("image");
    const c = await api("/api/characters", { method: "POST", body: fd });
    await loadChars();
    e.target.reset();
    $("#name-in").readOnly = false;
    $("#char-preview").hidden = true;
    editingChar = false;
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
  const customEl = $("#custom");
  if (actions.includes("custom") && !customEl.value.trim()) return alert("Hãy mô tả chuyển động cho mục Tự mô tả.");
  if ($("#auto-tr").checked && customEl.value.trim() && HAS_VI.test(customEl.value)) {
    try {
      $("#go").disabled = true;
      await translateField(customEl, "motion", $("#custom-tr-note"), $('#custom-wrap .tr-undo'));
    } catch (err) {
      if (!confirm(`${err.message}\nBạn có muốn tiếp tục gửi nguyên văn mô tả tiếng Việt không?`)) {
        $("#go").disabled = false;
        return;
      }
    } finally {
      $("#go").disabled = false;
    }
  }
  const held = isItem(current) ? "" : $("#held").value;
  const body = {
    character: current.slug,
    actions,
    view: $("#view").value,
    style: current.style,
    subject: current.subject,
    custom_motion: customEl.value.trim(),
    variants: +$("#variants").value,
    use_pose: !$("#use-source").checked,
    smooth: $("#smooth").value,
    hd_size: +$("#hd-size").value,
    held,
    grip: held ? $("#grip").value : "auto",
    frames: +$("#frames").value,
    seed: $("#seed").value === "" ? null : +$("#seed").value,
  };
  try {
    await api("/api/gen/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    document.querySelectorAll("#actions input:checked").forEach((i) => { i.checked = false; i.parentElement.classList.remove("on"); });
    syncMotionVisibility();
    note();
    refresh();
  } catch (err) { alert(err.message); }
});

function elapsed(j) {
  const end = j.finished || Date.now() / 1000;
  const s = Math.max(0, Math.round(end - (j.started || j.created)));
  return s >= 60 ? `${Math.floor(s / 60)} phút ${s % 60}s` : `${s}s`;
}

function gripLabel(grip) {
  if (!grip || grip === "auto") return "";
  const g = (opts?.grips || []).find((x) => x.key === grip);
  return g ? ` (${g.label.split(" (")[0].toLowerCase()})` : "";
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
  const jobFolder = opts?.library_dir ? joinPath(opts.library_dir, j.character, "results", j.id) : `results/${j.id}`;
  const canOpen = opts?.host !== "colab" && opts?.is_local !== false;
  const acts = [];
  if (j.status === "done") {
    acts.push(`<button data-act="choose" data-id="${j.id}">${j.chosen ? "★ Đã chọn" : "☆ Chọn bản này"}</button>`);
    acts.push(`<a href="/api/gen/jobs/${j.id}/zip">Tải zip</a>`);
    acts.push(`<a href="${f("sheet.png")}" target="_blank">Sheet</a>`);
    if (canOpen) acts.push(`<button data-act="open" data-id="${j.id}" title="Mở thư mục ${esc(jobFolder)}">Thư mục</button>`);
    else acts.push(`<button data-act="copy-path" data-path="${esc(jobFolder)}" title="${esc(jobFolder)}">Chép nơi lưu</button>`);
  }
  if (["queued", "submitting", "waiting", "running"].includes(j.status)) {
    acts.push(`<button data-act="cancel" data-id="${j.id}">Huỷ</button>`);
  } else if (opts?.is_local !== false) {
    acts.push(`<button data-act="delete" data-id="${j.id}">Xoá</button>`);
  }
  const heldName = j.held ? ((chars.find((c) => c.slug === j.held) || {}).name || j.held) : "";
  const heldLine = heldName ? ` · cầm <b>${esc(heldName)}</b>${esc(gripLabel(j.grip))}` : "";
  const motionLine = j.custom_motion ? `<br><span title="${esc(j.custom_motion)}">“${esc(j.custom_motion.slice(0, 55))}${j.custom_motion.length > 55 ? "…" : ""}”</span>` : "";
  const folderLine = j.status === "done" ? `<br><span title="${esc(jobFolder)}">📁 <code>results/${esc(j.id)}</code></span>` : "";
  const err = j.error ? `<div class="err">${esc(j.error)}</div>` : "";
  return `<div class="res ${j.chosen ? "chosen" : ""}"><div class="stage">${stage}</div>
    <div class="meta">${info} · seed ${j.seed}<br>${esc(j.view)}${heldLine}${motionLine}${folderLine}</div>${err}<div class="acts">${acts.join("")}</div></div>`;
}

function render() {
  const labels = Object.fromEntries(opts.actions.map((a) => [a.key, a.label]));
  const hf = $("#held-filter").hidden ? "__all" : ($("#held-filter").value || "__all");
  const visible = jobs.filter((j) => {
    if (hf === "__all") return true;
    const jh = j.held || "__none";
    return jh === hf;
  });
  const by = {};
  for (const j of visible) (by[j.action] ||= []).push(j);
  $("#results-hint").textContent = visible.length
    ? ""
    : (jobs.length ? "Không có animation nào khớp bộ lọc trang bị này." : "Chưa có animation nào. Chọn hành động bên trái rồi bấm Tạo animation.");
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
    updateHeldFilterOptions();
    syncViewerAndExportLinks();
    render();
    renderPose();
  } catch (_) { /* thử lại lần sau */ }
}

const NEEDS_POSE = ["side view", "front view", "three-quarter view", "top-down view", "isometric view"];
function poseBusy() {
  const v = $("#view").value;
  const held = $("#held").value;
  const grip = held ? $("#grip").value : "auto";
  return poseJobs.find((j) => j.view === v && (j.held || "") === held && (j.grip || "auto") === grip
    && ["queued", "submitting", "waiting", "running", "saving"].includes(j.status));
}

function renderPose() {
  if (!current || isItem(current)) return;
  const v = $("#view").value, stage = $("#pose-stage"), btn = $("#pose-btn");
  const held = $("#held").value;
  const grip = held ? $("#grip").value : "auto";
  const canPose = NEEDS_POSE.includes(v) || !!held;
  const useSrc = (!held && $("#use-source").checked) || !canPose;
  $("#use-source").disabled = !!held;      // cầm vật phẩm thì phải vẽ tư thế có vật phẩm
  $("#pose-desc").textContent = held
    ? "Đang chọn vật phẩm cầm trên tay: công cụ sẽ ghép vật phẩm vào tay nhân vật ở đúng góc nhìn đã chọn."
    : "Animation bắt đầu từ ảnh này. Công cụ vẽ lại nhân vật đúng góc nhìn và dáng đứng tự nhiên (bỏ T-pose).";
  $("#pose-desc").textContent += " Mỗi lần vẽ ra 3 bản, bấm vào bản ưng ý để dùng.";
  btn.hidden = useSrc;
  $("#pose-flip").hidden = $("#pose-undo").hidden = true;
  $("#pose-cands").hidden = true;
  if (useSrc) { stage.innerHTML = `<img src="/api/characters/${esc(current.slug)}/image" alt="">`; return; }
  const busy = poseBusy();
  const lastErr = poseJobs.find((j) => j.view === v && (j.held || "") === held && (j.grip || "auto") === grip && j.status === "error");
  if (busy) {
    stage.textContent = `Đang vẽ tư thế ${v}… (${STATUS[busy.status] || busy.status})`;
    btn.disabled = true;
    return;
  }
  btn.disabled = false;
  const qs = `view=${encodeURIComponent(v)}&held=${encodeURIComponent(held)}&grip=${encodeURIComponent(grip)}`;
  const img = new Image();
  img.onload = async () => {
    stage.innerHTML = ""; stage.appendChild(img); btn.textContent = "Vẽ lại tư thế";
    $("#pose-flip").hidden = false;
    try {
      const info = await api(`/api/characters/${encodeURIComponent(current.slug)}/pose/info?${qs}`);
      $("#pose-undo").hidden = !info.has_prev;
      const box = $("#pose-cands"), cands = info.candidates || [];
      box.hidden = cands.length < 2;
      box.innerHTML = cands.map((n) => `<button type="button" data-name="${esc(n)}" title="Dùng bản này">` +
        `<img src="/api/characters/${esc(current.slug)}/pose/candidate/${esc(n)}?${qs}&t=${poseVer}" alt=""></button>`).join("");
    } catch (_) { /* bỏ qua */ }
  };
  img.onerror = () => {
    stage.innerHTML = lastErr
      ? `<span class="error">${esc(lastErr.error)}</span>`
      : "Chưa có. Bấm Tạo tư thế để xem trước, hoặc cứ bấm Tạo animation, công cụ sẽ tự vẽ.";
    btn.textContent = "Tạo tư thế";
  };
  img.src = `/api/characters/${esc(current.slug)}/pose?${qs}&t=${poseVer}`;
}

$("#pose-btn").addEventListener("click", async () => {
  const held = $("#held").value;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/pose`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ view: $("#view").value, held, grip: held ? $("#grip").value : "auto", variants: 3 }),
    });
    refresh();
  } catch (err) { alert(err.message); }
});

async function editPose(op) {
  const held = $("#held").value;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/pose/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ view: $("#view").value, op, held, grip: held ? $("#grip").value : "auto" }),
    });
    poseVer = Date.now(); renderPose();
  } catch (err) { alert(err.message); }
}
$("#pose-flip").addEventListener("click", () => editPose("flip"));
$("#pose-undo").addEventListener("click", () => editPose("undo"));
// chọn một trong các bản tư thế vừa vẽ thử
$("#pose-cands").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-name]");
  if (!b) return;
  const held = $("#held").value;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/pose/pick`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ view: $("#view").value, held, grip: held ? $("#grip").value : "auto", name: b.dataset.name }),
    });
    poseVer = Date.now(); renderPose();
  } catch (err) { alert(err.message); }
});

$("#groups").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const { act, id, path } = b.dataset;
  if (act === "copy-path") return copyText(path, b);
  if (act === "open") return openLocalFolder({ target: "job", job_id: id });
  const j = jobs.find((x) => x.id === id);
  try {
    if (act === "choose") await api(`/api/gen/jobs/${id}/choose`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ chosen: !j.chosen }) });
    if (act === "cancel") await api(`/api/gen/jobs/${id}/cancel`, { method: "POST" });
    if (act === "delete" && confirm("Xoá kết quả này?")) await api(`/api/gen/jobs/${id}`, { method: "DELETE" });
  } catch (err) { alert(err.message); }
  refresh();
});

async function downloadExport(kind) {
  if (!current) return;
  const hf = $("#held-filter").hidden ? "__all" : ($("#held-filter").value || "__all");
  const qs = new URLSearchParams();
  if (kind === "godot") {
    const res = $("#res-dir").value.trim();
    localStorage.setItem("ss_res_" + current.slug, res);
    if (res) qs.set("res_dir", res);
  }
  if (hf !== "__all") qs.set("held", hf);
  const query = qs.toString() ? `?${qs.toString()}` : "";
  const url = `/api/characters/${encodeURIComponent(current.slug)}/${kind}.zip${query}`;
  const r = await fetch(url);
  if (!r.ok) return alert((await r.json().catch(() => ({}))).detail || "Lỗi xuất file");
  const suffix = hf !== "__all" && hf !== "__none" ? `_${hf}` : "";
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await r.blob());
  a.download = `${current.slug}${suffix}_${kind}.zip`;
  a.click();
}

$("#godot").addEventListener("click", () => downloadExport("godot"));
$("#unity").addEventListener("click", () => downloadExport("unity"));
$("#atlas").addEventListener("click", () => downloadExport("atlas"));

// Nút dịch thủ công & nút hoàn tác câu gốc tiếng Việt
document.querySelectorAll(".tr-btn").forEach((b) => b.addEventListener("click", async () => {
  const el = $(b.dataset.target);
  const wrap = b.closest("form, #custom-wrap");
  const noteEl = wrap?.querySelector(".tr-note");
  const undoBtn = wrap?.querySelector(".tr-undo");
  if (!el.value.trim()) return;
  b.disabled = true;
  try {
    await translateField(el, b.dataset.mode || "motion", noteEl, undoBtn);
  } catch (err) {
    if (noteEl) noteEl.textContent = err.message;
  }
  b.disabled = false;
}));

document.querySelectorAll(".tr-undo").forEach((b) => b.addEventListener("click", () => {
  const el = $(b.dataset.target);
  const wrap = b.closest("form, #custom-wrap");
  const noteEl = wrap?.querySelector(".tr-note");
  if (trOrig.has(el)) {
    el.value = trOrig.get(el);
    b.hidden = true;
    if (noteEl) noteEl.textContent = "Đã khôi phục văn bản gốc.";
  }
}));

init();
