const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const gb = (b) => (b / 1024 ** 3).toFixed(1);
let report = null;
let jobTimer = null;

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}

function card(k, v) {
  return `<div class="card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`;
}

function render() {
  const r = report;
  const hw = r.hardware;
  const gpu = hw.gpus.length ? `${hw.gpus[0].name} · ${hw.vram_gb} GB` : "Không thấy GPU NVIDIA";
  $("#cards").innerHTML =
    card("ComfyUI", r.comfy ? `${r.comfy.version || "?"} · ${r.comfy.root}` : "Chưa tìm thấy") +
    card("ComfyUI đang chạy", r.server.running ? r.server.url : "Không") +
    card("GPU", gpu) +
    card("RAM", `${hw.ram_gb} GB`) +
    card("Ổ trống", hw.disk_free_gb == null ? "?" : `${hw.disk_free_gb} GB`) +
    card("Cấu hình chọn", r.profile.name);

  const sp = r.support;
  $("#support").innerHTML = `<div class="support ${sp.blocked ? "bad" : sp.experimental ? "exp" : "ok"}">
    <b>Mức phần cứng: ${esc(sp.label)}</b>${sp.reasons.length ? "<ul>" + sp.reasons.map((x) => `<li>${esc(x)}</li>`).join("") + "</ul>" : ""}
    ${sp.blocked && sp.note ? `<div class="sub">${esc(sp.note)}</div>` : ""}</div>`;
  $("#warnings").innerHTML = r.warnings.map((w) => `<div class="warn">${esc(w)}</div>`).join("");

  const sum = $("#summary");
  if (!r.comfy) {
    sum.className = "banner bad";
    sum.textContent = "Chưa tìm thấy ComfyUI trên máy.";
  } else if (r.ready) {
    sum.className = "banner ok";
    sum.textContent = r.server.running ? "Máy đã sẵn sàng." : "Đã đủ node và mô hình. Hãy mở ComfyUI để bắt đầu.";
  } else {
    sum.className = "banner bad";
    sum.textContent = `Còn thiếu thành phần, cần tải khoảng ${r.missing_gb} GB.`;
  }

  $("#pick-root").hidden = !!r.comfy;
  $("#nodes-sec").hidden = $("#groups-sec").hidden = $("#action").hidden = !r.comfy;
  if (!r.comfy) return;

  $("#nodes").innerHTML = r.nodes.map((n) => {
    const cls = n.installed ? (n.loaded === false ? "part" : "ok") : "";
    const state = !n.installed ? "Chưa cài" : n.loaded === false ? "Đã cài, chưa nạp (khởi động lại ComfyUI)" : n.loaded ? "Đã nạp" : "Đã cài";
    return `<li><span class="dot ${cls}"></span><div>${esc(n.name)}<div class="sub">${esc(n.why)}</div></div><span class="size">${state}</span></li>`;
  }).join("");

  $("#groups").innerHTML = r.groups.map((g) => {
    const toggle = g.disabled ? `<span class="sub">tắt ở mức phần cứng này</span>` : g.required ? `<span class="sub">bắt buộc</span>`
      : `<label class="sub"><input type="checkbox" data-group="${g.id}" ${g.active ? "checked" : ""}> cài nhóm này</label>`;
    const rows = g.models.map((m) => {
      const cls = m.found ? "ok" : m.partial ? "part" : g.active ? "" : "off";
      if (g.disabled && !m.found) return `<li><span class="dot off"></span><div>${esc(m.name)}</div><span class="size">Không cần</span></li>`;
      const state = m.found ? "Đã có" : m.partial ? "Tải dở" : `${m.size_gb} GB`;
      const where = m.found ? `<div class="sub">${esc(m.found)}</div>` : `<div class="sub">${esc(m.folder)}/${esc(m.file)}</div>`;
      return `<li><span class="dot ${cls}"></span><div>${esc(m.name)}${where}</div><span class="size">${state}</span></li>`;
    }).join("");
    return `<div class="group"><h3>${esc(g.name)} ${toggle}</h3><ul class="items">${rows}</ul></div>`;
  }).join("");

  document.querySelectorAll("input[data-group]").forEach((el) => el.addEventListener("change", saveOptional));

  const missingNodes = r.nodes.some((n) => !n.installed);
  const btn = $("#install");
  btn.disabled = sp.blocked || r.ready || !!r.active_job || (!missingNodes && r.missing_gb === 0);
  $("#action-note").textContent = sp.blocked ? "Máy chưa đủ điều kiện để cài." : r.ready ? "Không cần cài thêm." : `Sẽ cài ${r.nodes.filter((n) => !n.installed).length} node và tải ${r.missing_gb} GB.`;
  if (r.active_job && !jobTimer) watchJob(r.active_job);
}

async function scan() {
  $("#summary").textContent = "Đang kiểm tra máy…";
  try {
    report = await api("/api/setup/scan");
    render();
  } catch (e) {
    $("#summary").className = "banner bad";
    $("#summary").textContent = "Lỗi khi kiểm tra: " + e.message;
  }
}

async function saveOptional() {
  const groups = [...document.querySelectorAll("input[data-group]:checked")].map((el) => el.dataset.group);
  try { await api("/api/setup/optional", { method: "POST", body: JSON.stringify({ groups }) }); }
  catch (e) { alert(e.message); }
  scan();
}

function renderJob(job) {
  $("#job").hidden = false;
  $("#steps").innerHTML = job.steps.map((s) => {
    const cls = { done: "ok", running: "part", error: "", skipped: "off", pending: "off" }[s.status];
    const pct = s.total_bytes ? Math.min(100, (100 * s.done_bytes) / s.total_bytes) : (s.status === "done" ? 100 : 0);
    const bar = s.kind === "model" && s.status === "running"
      ? `<div class="bar"><i style="width:${pct.toFixed(1)}%"></i></div><div class="sub">${gb(s.done_bytes)} / ${gb(s.total_bytes)} GB</div>` : "";
    const msg = s.message ? `<div class="sub ${s.status === "error" ? "error" : ""}">${esc(s.message)}</div>` : "";
    const label = { done: "Xong", running: "Đang chạy", error: "Lỗi", skipped: "Bỏ qua", pending: "Chờ" }[s.status];
    return `<li><span class="dot ${cls}"></span><div>${esc(s.label)}${bar}${msg}</div><span class="size">${label}</span></li>`;
  }).join("");
  $("#log").textContent = job.log.join("\n");
  $("#cancel").hidden = job.status !== "running";
  $("#job h2").firstChild.textContent = job.status === "running" ? "Đang cài đặt " : job.status === "done" ? "Cài đặt xong " : "Cài đặt dừng lại ";
}

function watchJob(id) {
  clearInterval(jobTimer);
  const tick = async () => {
    try {
      const job = await api(`/api/setup/jobs/${id}`);
      renderJob(job);
      if (job.status !== "running") { clearInterval(jobTimer); jobTimer = null; scan(); }
    } catch (e) { clearInterval(jobTimer); jobTimer = null; }
  };
  tick();
  jobTimer = setInterval(tick, 1000);
}

$("#install").addEventListener("click", async () => {
  if (!confirm(`Cài node còn thiếu và tải khoảng ${report.missing_gb} GB mô hình?`)) return;
  try {
    const job = await api("/api/setup/install", { method: "POST" });
    $("#install").disabled = true;
    watchJob(job.id);
  } catch (e) { alert(e.message); }
});
$("#rescan").addEventListener("click", scan);
$("#cancel").addEventListener("click", async () => {
  const id = report?.active_job || null;
  const running = id || (await api("/api/setup/scan")).active_job;
  if (running) await api(`/api/setup/jobs/${running}/cancel`, { method: "POST" });
});
$("#root-save").addEventListener("click", async () => {
  $("#root-error").textContent = "";
  try {
    await api("/api/setup/comfy-root", { method: "POST", body: JSON.stringify({ path: $("#root-input").value }) });
    scan();
  } catch (e) { $("#root-error").textContent = e.message; }
});

scan();

// nhãn nơi đang chạy: Máy này / Google Colab, kèm tên GPU
fetch("/api/gen/options").then((r) => r.json()).then((o) => {
  const where = o.host === "colab" ? "Google Colab" : "Máy này";
  const pill = document.createElement("span");
  pill.className = "pill ok";
  pill.textContent = where + (o.gpu ? ` · ${o.gpu}` : "");
  document.querySelector("header")?.appendChild(pill);
  document.title = `Sprite Studio (${where})`;
}).catch(() => {});
