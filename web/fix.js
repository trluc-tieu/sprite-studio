// Sửa tạo hình ảnh gốc: nhờ AI sửa theo mô tả, hoặc tẩy / tô bằng tay. Dùng chung api, esc, $, current từ animate.js.
let fixPoll = null, fixJob = null;

function fixRender() {
  const box = $("#fix-box");
  box.hidden = !current;
  if (!current) return;
  api(`/api/characters/${encodeURIComponent(current.slug)}/image/info`)
    .then((i) => { $("#img-undo").hidden = !i.history; }).catch(() => {});
}

function reloadCurrentImage() {
  document.querySelectorAll("#char-info img.src").forEach((im) => {
    im.src = `/api/characters/${encodeURIComponent(current.slug)}/image?t=${Date.now()}`;
  });
  if (typeof poseVer !== "undefined") { poseVer = Date.now(); }
  if (typeof renderPose === "function") renderPose();
  fixRender();
}

// gọi lại mỗi khi chọn nhân vật khác
const _origSelect = select;
select = function (slug) {   // eslint-disable-line no-global-assign
  _origSelect(slug);
  $("#fix-cands").hidden = true; $("#fix-status").textContent = ""; fixJob = null;
  clearInterval(fixPoll);
  fixRender();
};
if (current) fixRender();

$("#fix-tr").addEventListener("click", async () => {
  const b = $("#fix-tr"); b.disabled = true;
  try { await translateField($("#fix-text"), "motion", $("#fix-status"), null); }
  catch (err) { $("#fix-status").textContent = err.message; }
  b.disabled = false;
});

$("#fix-go").addEventListener("click", async () => {
  const text = $("#fix-text").value.trim();
  if (!text) return alert("Hãy mô tả chỗ cần sửa.");
  try {
    fixJob = await api(`/api/characters/${encodeURIComponent(current.slug)}/edit`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction: text, variants: 2 }),
    });
    $("#fix-status").textContent = "Đang chờ ComfyUI vẽ bản sửa…";
    clearInterval(fixPoll);
    fixPoll = setInterval(fixCheck, 2500);
  } catch (err) { alert(err.message); }
});

async function fixCheck() {
  if (!fixJob || !current) return clearInterval(fixPoll);
  const list = await api(`/api/gen/jobs?character=${encodeURIComponent(current.slug)}&kind=edit`).catch(() => []);
  const j = list.find((x) => x.id === fixJob.id);
  if (!j) return;
  const names = (j.outputs && j.outputs.candidates) || [];
  if (names.length) {
    $("#fix-cands").hidden = false;
    $("#fix-cands").innerHTML = names.map((n) => `<button type="button" data-name="${esc(n)}" title="Dùng bản này làm ảnh gốc">` +
      `<img src="/api/gen/jobs/${j.id}/file/${esc(n)}?t=${names.length}" alt=""></button>`).join("");
  }
  if (j.status === "done") {
    clearInterval(fixPoll);
    $("#fix-status").textContent = "Xong. Bấm vào bản ưng ý để dùng làm ảnh gốc (ảnh cũ vẫn được giữ).";
  } else if (j.status === "error" || j.status === "cancelled") {
    clearInterval(fixPoll);
    $("#fix-status").textContent = j.error || "Đã huỷ.";
  } else {
    $("#fix-status").textContent = `Đang vẽ bản sửa… ${names.length}/${j.variants || 2}`;
  }
}

$("#fix-cands").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-name]");
  if (!b || !fixJob) return;
  if (!confirm("Dùng bản này làm ảnh gốc? Các ảnh tư thế cũ sẽ được vẽ lại. Ảnh cũ vẫn quay lại được.")) return;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/image/apply`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job: fixJob.id, name: b.dataset.name }),
    });
    $("#fix-status").textContent = "Đã thay ảnh gốc.";
    reloadCurrentImage();
  } catch (err) { alert(err.message); }
});

$("#img-undo").addEventListener("click", async () => {
  if (!confirm("Quay lại ảnh gốc trước đó?")) return;
  try {
    await api(`/api/characters/${encodeURIComponent(current.slug)}/image/undo`, { method: "POST" });
    reloadCurrentImage();
  } catch (err) { alert(err.message); }
});

// ---------- sửa tay ----------
const fe = { cv: $("#fe-canvas"), tool: "erase", undo: [], drawing: false, last: null };
fe.ctx = fe.cv.getContext("2d", { willReadFrequently: true });

function feZoom() {
  const z = +$("#fe-zoom").value;
  fe.cv.style.width = `${fe.cv.width * z}px`;
  fe.cv.style.height = `${fe.cv.height * z}px`;
}

$("#fix-hand").addEventListener("click", () => {
  const im = new Image();
  im.onload = () => {
    fe.cv.width = im.naturalWidth; fe.cv.height = im.naturalHeight;
    fe.ctx.clearRect(0, 0, fe.cv.width, fe.cv.height);
    fe.ctx.drawImage(im, 0, 0);
    fe.undo = [];
    const fit = Math.max(1, Math.min(12, Math.floor((Math.min(innerWidth, innerHeight) - 160) / Math.max(im.naturalWidth, im.naturalHeight) * 2) / 2));
    $("#fe-zoom").value = fit;
    feZoom();
    $("#fix-editor").hidden = false;
  };
  im.src = `/api/characters/${encodeURIComponent(current.slug)}/image?t=${Date.now()}`;
});
$("#fe-zoom").addEventListener("input", feZoom);
document.querySelectorAll(".fe-bar button[data-tool]").forEach((b) => b.addEventListener("click", () => {
  fe.tool = b.dataset.tool;
  document.querySelectorAll(".fe-bar button[data-tool]").forEach((x) => x.classList.toggle("on", x === b));
}));

function fePos(e) {
  const r = fe.cv.getBoundingClientRect();
  return { x: (e.clientX - r.left) * fe.cv.width / r.width, y: (e.clientY - r.top) * fe.cv.height / r.height };
}
function feDot(p) {
  const size = +$("#fe-size").value;
  fe.ctx.save();
  if (fe.tool === "erase") fe.ctx.globalCompositeOperation = "destination-out";
  fe.ctx.fillStyle = fe.tool === "erase" ? "#000" : $("#fe-color").value;
  fe.ctx.strokeStyle = fe.ctx.fillStyle;
  fe.ctx.lineWidth = size; fe.ctx.lineCap = "round";
  if (fe.last) { fe.ctx.beginPath(); fe.ctx.moveTo(fe.last.x, fe.last.y); fe.ctx.lineTo(p.x, p.y); fe.ctx.stroke(); }
  else if (size <= 2) fe.ctx.fillRect(Math.floor(p.x), Math.floor(p.y), size, size);   // pixel art: tô đúng ô
  else { fe.ctx.beginPath(); fe.ctx.arc(p.x, p.y, size / 2, 0, Math.PI * 2); fe.ctx.fill(); }
  fe.ctx.restore();
  fe.last = p;
}
fe.cv.addEventListener("pointerdown", (e) => {
  const p = fePos(e);
  if (fe.tool === "pick") {
    const d = fe.ctx.getImageData(Math.floor(p.x), Math.floor(p.y), 1, 1).data;
    $("#fe-color").value = "#" + [d[0], d[1], d[2]].map((v) => v.toString(16).padStart(2, "0")).join("");
    document.querySelector('.fe-bar button[data-tool="paint"]').click();
    return;
  }
  fe.undo.push(fe.ctx.getImageData(0, 0, fe.cv.width, fe.cv.height));
  if (fe.undo.length > 40) fe.undo.shift();
  fe.drawing = true; fe.last = null;
  fe.cv.setPointerCapture(e.pointerId);
  feDot(p);
});
fe.cv.addEventListener("pointermove", (e) => { if (fe.drawing) feDot(fePos(e)); });
fe.cv.addEventListener("pointerup", () => { fe.drawing = false; fe.last = null; });
$("#fe-undo").addEventListener("click", () => { const d = fe.undo.pop(); if (d) fe.ctx.putImageData(d, 0, 0); });
$("#fe-cancel").addEventListener("click", () => {
  if (fe.undo.length && !confirm("Bỏ các chỗ đã sửa?")) return;
  $("#fix-editor").hidden = true;
});
$("#fe-save").addEventListener("click", () => {
  fe.cv.toBlob(async (blob) => {
    const fd = new FormData();
    fd.append("image", blob, "edit.png");
    try {
      await api(`/api/characters/${encodeURIComponent(current.slug)}/image/upload`, { method: "POST", body: fd });
      $("#fix-editor").hidden = true;
      reloadCurrentImage();
    } catch (err) { alert(err.message); }
  }, "image/png");
});
