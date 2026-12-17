const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const slug = new URLSearchParams(location.search).get("c") || localStorage.getItem("ss_char");
const cv = $("#cv"), ctx = cv.getContext("2d");

let data = null;          // {character, anims}
let anims = [];           // + images[]
let mode = "single";
let cur = 0;              // animation đang xem (chế độ từng animation)
let frame = 0, playing = true, acc = 0, last = performance.now();
let seqOn = new Set(), seqIdx = 0, seqLoop = 0;
const keys = new Set();
let cam = 0;          // vị trí camera (chế độ sân thử)
const player = { x: 0, dir: 1, anim: null, frame: 0, acc: 0, oneShot: false, vy: 0, y: 0, dead: false };

// ---------- nạp dữ liệu ----------
async function load() {
  if (!slug) { $("#empty").hidden = false; $("#empty").textContent = "Chưa chọn nhân vật."; return; }
  $("#back").href = `/animate?c=${encodeURIComponent(slug)}`;
  const r = await fetch(`/api/characters/${encodeURIComponent(slug)}/anims`);
  if (!r.ok) { $("#empty").hidden = false; return; }
  data = await r.json();
  $("#title").textContent = data.character.name;
  const order = ["idle", "walk", "run", "jump", "sword slash", "attack combo (3 hits)", "attack (thrust / stab)",
    "attack (ranged)", "kick", "cast spell", "hurt", "death"];
  anims = data.anims.sort((a, b) => (order.indexOf(a.action) + 1 || 99) - (order.indexOf(b.action) + 1 || 99));
  $("#empty").hidden = anims.length > 0;
  await Promise.all(anims.map((a) => Promise.all(a.frames.map((f) => new Promise((res) => {
    const im = new Image();
    im.onload = im.onerror = () => res(im);
    im.src = `/api/gen/jobs/${a.job}/file/${f}`;
  }))).then((ims) => { a.images = ims.filter((im) => im.naturalWidth); })));
  anims = anims.filter((a) => a.images.length);
  anims.forEach((a) => seqOn.add(a.action));
  anims.forEach((a) => { a.footPad = bottomPad(a.images); });
  fitZoom();
  renderList();
  resetPlayer();
}

// số hàng trong suốt dưới chân (lấy frame có chân thấp nhất), để chân chạm đúng mặt đất
function bottomPad(images) {
  let pad = Infinity;
  const c = document.createElement("canvas"), g = c.getContext("2d", { willReadFrequently: true });
  for (const im of images) {
    c.width = im.naturalWidth; c.height = im.naturalHeight;
    g.clearRect(0, 0, c.width, c.height); g.drawImage(im, 0, 0);
    let px;
    try { px = g.getImageData(0, 0, c.width, c.height).data; } catch (_) { return 0; }
    let y = c.height - 1;
    for (; y >= 0; y--) {
      let hit = false;
      for (let x = 0; x < c.width; x++) if (px[(y * c.width + x) * 4 + 3] > 40) { hit = true; break; }
      if (hit) break;
    }
    pad = Math.min(pad, c.height - 1 - y);
  }
  return Number.isFinite(pad) ? Math.max(0, pad) : 0;
}

// phóng to vừa khung: nhân vật cao nhất chiếm khoảng 85% phần trời
function fitZoom() {
  const maxH = Math.max(1, ...anims.flatMap((a) => a.images.map((im) => im.naturalHeight - (a.footPad || 0))));
  const avail = (cv.height / (window.devicePixelRatio || 1)) * 0.78 * 0.85;
  const want = data.character.style === "hd" ? 1 : 2;
  const z = Math.max(0.2, Math.min(want, Math.floor((avail / maxH) * 20) / 20));
  $("#zoom").value = z;
}
let userZoom = false;   // người dùng kéo thanh phóng to thì thôi tự canh
$("#zoom").addEventListener("input", () => { userZoom = true; });
window.addEventListener("resize", () => setTimeout(() => { if (!userZoom && anims.length) fitZoom(); }, 0));

function find(...names) { return anims.find((a) => names.includes(a.action)); }

function renderList() {
  $("#anim-list").innerHTML = anims.map((a, i) => {
    const cls = mode === "single" ? (i === cur ? "on" : "") : mode === "sequence" ? (seqOn.has(a.action) ? "" : "off") : "";
    return `<li data-i="${i}" class="${cls}"><span>${a.chosen ? "★ " : ""}${esc(a.label)}</span>
      <span class="sub">${a.images.length}f · ${a.fps}fps${a.loop ? " · lặp" : ""}</span></li>`;
  }).join("");
  const keymap = [["Đứng", find("idle")], ["Đi", find("walk")], ["Chạy", find("run")], ["Nhảy", find("jump")],
    ["Tấn công", attackAnim()], ["Phép", find("cast spell")], ["Bị đánh", find("hurt")], ["Gục", find("death")]]
    .map(([k, a]) => `${k}: ${a ? esc(a.label) : "chưa có"}`).join(" · ");
  $("#key-map").textContent = keymap;
}

function attackAnim() {
  return find("sword slash", "attack combo (3 hits)", "attack (thrust / stab)", "attack (ranged)", "kick", "monster attack (bite / claw)");
}

$("#anim-list").addEventListener("click", (e) => {
  const li = e.target.closest("li");
  if (!li) return;
  const i = +li.dataset.i;
  if (mode === "single") { cur = i; frame = 0; }
  else if (mode === "sequence") {
    const a = anims[i].action;
    seqOn.has(a) ? seqOn.delete(a) : seqOn.add(a);
  } else if (mode === "play") { setPlayerAnim(anims[i], !anims[i].loop); }
  renderList();
});

document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
  mode = b.dataset.mode;
  $("#seq-opts").hidden = mode !== "sequence";
  $("#play-help").hidden = mode !== "play";
  frame = 0; seqIdx = 0; seqLoop = 0;
  resetPlayer();
  renderList();
  cv.focus();
}));

// ---------- điều khiển ----------
$("#play").addEventListener("click", () => { playing = !playing; $("#play").textContent = playing ? "⏸" : "▶"; });
$("#prev").addEventListener("click", () => step(-1));
$("#next").addEventListener("click", () => step(1));
$("#speed").addEventListener("input", (e) => { $("#speed-v").textContent = e.target.value + "x"; });
function step(d) {
  playing = false; $("#play").textContent = "▶";
  const a = currentAnim();
  if (a) frame = (frame + d + a.images.length) % a.images.length;
  if (mode === "play" && player.anim) player.frame = (player.frame + d + player.anim.images.length) % player.anim.images.length;
}

function currentAnim() {
  if (mode === "single") return anims[cur];
  if (mode === "sequence") { const list = anims.filter((a) => seqOn.has(a.action)); return list[seqIdx % Math.max(1, list.length)]; }
  return player.anim;
}

// ---------- sân thử ----------
function resetPlayer() {
  cam = 0;
  Object.assign(player, { x: 0, dir: 1, frame: 0, acc: 0, oneShot: false, y: 0, vy: 0, dead: false });
  player.anim = find("idle") || anims[0] || null;
}

function setPlayerAnim(a, oneShot = false) {
  if (!a || (player.anim === a && !oneShot)) return;
  player.anim = a; player.frame = 0; player.acc = 0; player.oneShot = oneShot;
  if (a.action === "jump") player.vy = 0;
}

const KEYMAP = { j: attackAnim, k: () => find("cast spell"), h: () => find("hurt"), l: () => find("death"),
  w: () => find("jump"), " ": () => find("jump") };
window.addEventListener("keydown", (e) => {
  if (mode !== "play" || e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  const k = e.key.toLowerCase();
  if (["arrowleft", "arrowright", " ", "arrowup"].includes(k)) e.preventDefault();
  keys.add(k);
  const fn = KEYMAP[k === "arrowup" ? "w" : k];
  if (fn && !e.repeat) {
    const a = fn();
    if (a) { if (player.dead && a.action !== "death") player.dead = false; setPlayerAnim(a, true); player.dead = a.action === "death"; }
  }
});
window.addEventListener("keyup", (e) => keys.delete(e.key.toLowerCase()));

function updatePlayer(dt, speed) {
  const left = keys.has("arrowleft") || keys.has("a"), right = keys.has("arrowright") || keys.has("d");
  const runKey = keys.has("shift");
  const moving = left !== right;
  if (moving) player.dir = right ? 1 : -1;
  if (!player.oneShot && !player.dead) {
    if (moving) setPlayerAnim((runKey && find("run")) || find("walk") || find("run") || player.anim);
    else setPlayerAnim(find("idle") || player.anim);
  }
  const busy = player.oneShot && player.anim && !["jump", "dash", "dodge roll", "slide"].includes(player.anim.action);
  if (moving && !busy && !player.dead) {
    // tốc độ theo chiều cao nhân vật: đi ~0,7 thân/giây, chạy ~1,8 thân/giây (để bước chân không bị trượt)
    const z = +$("#zoom").value * (window.devicePixelRatio || 1);
    const a0 = player.anim, im = a0 && a0.images[0];
    const body = im ? (im.naturalHeight - (a0.footPad || 0)) * z : 200;
    const v = (a0 && a0.action === "run" ? 1.8 : 0.7) * body * speed;
    player.x += player.dir * v * dt;
    const world = cv.width * 6;            // map dài 12 màn hình, camera cuộn theo nhân vật
    player.x = Math.max(-world, Math.min(world, player.x));
  }
  const a = player.anim;
  if (!a) return;
  player.acc += dt * a.fps * speed;
  while (player.acc >= 1) {
    player.acc -= 1;
    player.frame++;
    if (player.frame >= a.images.length) {
      if (player.oneShot) {
        if (player.dead) { player.frame = a.images.length - 1; break; }   // nằm yên ở frame cuối
        player.oneShot = false;
        player.frame = 0;
        setPlayerAnim(find("idle") || a);
        return;
      }
      player.frame = 0;
    }
  }
}

// ---------- vẽ ----------
function resize() {
  const r = cv.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
}
window.addEventListener("resize", resize);

let pattern = null;
function drawBg(camX = 0) {
  const bg = $("#bg").value, W = cv.width, H = cv.height, ground = H * 0.78;
  if (bg === "checker") {
    if (!pattern) {
      const p = document.createElement("canvas"); p.width = p.height = 32;
      const c = p.getContext("2d"); c.fillStyle = "#f2f2f2"; c.fillRect(0, 0, 32, 32);
      c.fillStyle = "#d6d6d6"; c.fillRect(0, 0, 16, 16); c.fillRect(16, 16, 16, 16);
      pattern = ctx.createPattern(p, "repeat");
    }
    ctx.fillStyle = pattern; ctx.fillRect(0, 0, W, H);
  } else if (bg === "scene") {
    const sky = ctx.createLinearGradient(0, 0, 0, ground);
    sky.addColorStop(0, "#9fd3f0"); sky.addColorStop(1, "#e3f3fb");
    ctx.fillStyle = sky; ctx.fillRect(0, 0, W, ground);
    ctx.fillStyle = "#6aa864";
    const step = W / 8, far = camX * 0.3;  // rặng cây phía xa trôi chậm hơn (thị sai)
    for (let i = Math.floor(far / step) - 1; i <= Math.floor((far + W) / step) + 1; i++) {
      const x = i * step - far, r = H * (0.12 + 0.05 * (((i % 3) + 3) % 3));
      ctx.beginPath(); ctx.arc(x, ground, r, Math.PI, 0); ctx.fill();
    }
    ctx.fillStyle = "#7cbf55"; ctx.fillRect(0, ground, W, H * 0.04);
    ctx.fillStyle = "#8b5a3c"; ctx.fillRect(0, ground + H * 0.04, W, H);
    // mốc trên mặt đất cuộn đúng tốc độ nhân vật: nhìn là biết đang đi nhanh hay chậm
    const tile = H * 0.25;
    ctx.fillStyle = "#5f9a43";
    for (let i = Math.floor(camX / tile) - 1; i <= Math.floor((camX + W) / tile) + 1; i++) {
      const x = i * tile - camX;
      ctx.fillRect(x, ground - H * 0.012, H * 0.01, H * 0.012);
      ctx.fillRect(x + H * 0.02, ground - H * 0.018, H * 0.01, H * 0.018);
    }
    ctx.fillStyle = "#74492f";
    for (let i = Math.floor(camX / (tile * 4)) - 1; i <= Math.floor((camX + W) / (tile * 4)) + 1; i++) {
      const x = i * tile * 4 - camX;
      ctx.fillRect(x, ground - H * 0.09, H * 0.015, H * 0.09);                 // cọc mốc
      ctx.fillRect(x - H * 0.03, ground - H * 0.075, H * 0.075, H * 0.012);
    }
  } else {
    ctx.fillStyle = { dark: "#1d2027", light: "#fafafa", green: "#00b140" }[bg] || "#222";
    ctx.fillRect(0, 0, W, H);
  }
  return ground;
}

function drawSprite(a, idx, cx, groundY, dir = 1, alpha = 1) {
  const im = a.images[idx];
  if (!im) return;
  const z = +$("#zoom").value * (window.devicePixelRatio || 1);
  const w = im.naturalWidth * z, h = im.naturalHeight * z;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.imageSmoothingEnabled = data.character.style === "hd";
  ctx.translate(Math.round(cx), Math.round(groundY));
  if (dir < 0) ctx.scale(-1, 1);
  const pad = (a.footPad || 0) * z;
  ctx.drawImage(im, Math.round(-w / 2), Math.round(-h + pad), Math.round(w), Math.round(h));   // căn giữa đáy: chân chạm đất
  ctx.restore();
}

function tick(now) {
  const dt = Math.min(0.1, (now - last) / 1000); last = now;
  const speed = +$("#speed").value;
  if (!cv.width) resize();
  const W = cv.width;
  if (mode === "play") {
    if (playing) updatePlayer(dt, speed);
    cam += (player.x - cam) * Math.min(1, dt * 4);     // camera bám theo nhân vật
  } else cam = 0;
  const ground = drawBg(cam);

  if (mode === "play") {
    const sx = W / 2 + player.x - cam;
    if (player.anim) {
      if ($("#onion").checked && player.frame > 0) drawSprite(player.anim, player.frame - 1, sx, ground, player.dir, 0.3);
      drawSprite(player.anim, player.frame, sx, ground, player.dir);
      $("#frame-info").textContent = `${player.anim.label} · frame ${player.frame + 1}/${player.anim.images.length}`;
    }
  } else {
    const a = currentAnim();
    if (a) {
      if (playing) {
        acc += dt * a.fps * speed;
        while (acc >= 1) {
          acc -= 1; frame++;
          if (frame >= a.images.length) {
            frame = 0;
            if (mode === "sequence") {
              seqLoop++;
              const loops = a.loop ? +$("#seq-loops").value : 1;
              if (seqLoop >= loops) { seqLoop = 0; seqIdx++; }
            }
          }
        }
      }
      const b = currentAnim() || a;
      frame = Math.min(frame, b.images.length - 1);
      if ($("#onion").checked) drawSprite(b, (frame - 1 + b.images.length) % b.images.length, W / 2, ground, 1, 0.3);
      drawSprite(b, frame, W / 2, ground);
      $("#frame-info").textContent = `${b.label} · frame ${frame + 1}/${b.images.length} · ${b.images[0].naturalWidth}×${b.images[0].naturalHeight}`;
    } else {
      $("#frame-info").textContent = mode === "sequence" ? "Chưa bật animation nào trong chuỗi" : "";
    }
  }
  if ($("#guide").checked) {
    ctx.strokeStyle = "rgba(255,0,80,.8)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, ground + 0.5); ctx.lineTo(W, ground + 0.5); ctx.stroke();
  }
  requestAnimationFrame(tick);
}

cv.tabIndex = 0;
resize();
load().then(() => requestAnimationFrame(tick));

// nhãn nơi đang chạy: Máy này / Google Colab, kèm tên GPU
fetch("/api/gen/options").then((r) => r.json()).then((o) => {
  const where = o.host === "colab" ? "Google Colab" : "Máy này";
  const pill = document.createElement("span");
  pill.className = "pill ok";
  pill.textContent = where + (o.gpu ? ` · ${o.gpu}` : "");
  document.querySelector("header")?.appendChild(pill);
  document.title = `Sprite Studio (${where})`;
}).catch(() => {});
