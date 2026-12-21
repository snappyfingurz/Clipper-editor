// Shorts editor page (redesign 2a; see ../DESIGN.md).
// The preview is drawn live from the original video with the same geometry make_shorts.py uses,
// so it plays/pauses/seeks instantly. "Export" renders the real thing on the server with ffmpeg.
'use strict';
const W = 1080, H = 1920, FPS = 30;
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const enc = encodeURIComponent;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const uid = () => Math.random().toString(36).slice(2, 9);
const r3 = (v) => Math.round(v * 1000) / 1000;
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
const isPro = () => document.body.dataset.mode === 'pro';

// times: M:SS.f, or M:SS:FF (frames) in Pro mode
function fmt(t, frames = isPro()) {
  t = Math.max(0, t || 0);
  if (frames) { const f = Math.round(t * FPS), m = Math.floor(f / (60 * FPS)), s = Math.floor(f / FPS) % 60; return `${m}:${String(s).padStart(2, '0')}:${String(f % FPS).padStart(2, '0')}`; }
  const m = Math.floor(t / 60), s = t - m * 60; return `${m}:${s.toFixed(1).padStart(4, '0')}`;
}
const fmtShort = (t) => fmt(t, false).replace(/\.\d$/, '');

async function api(url, opt = {}) {
  try {
    const r = await fetch(url, { method: opt.method || 'GET', headers: { 'Content-Type': 'application/json' },
                                 body: opt.body ? JSON.stringify(opt.body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok && !j.error) j.error = `${r.status} ${r.statusText}`;
    return j;
  } catch (e) {
    return { error: "Can't reach the editor. Is its window (start editor.bat) still open?", offline: true };
  }
}

// small DOM helpers
function h(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k === 'html') e.innerHTML = v;
    else if (k.startsWith('on')) e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) if (c != null && c !== false) e.append(c instanceof Node ? c : document.createTextNode(c));
  return e;
}
const icon = (name, cls = '') => { const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); s.setAttribute('class', `ic ${cls}`); s.innerHTML = `<use href="#i-${name}"/>`; return s; };
function btn(label, onclick, { cls = 'btn sm', ic, hint, key, title, disabled } = {}) {
  const b = h('button', { class: cls, onclick, 'data-hint': hint, 'data-key': key, title, disabled }, ic ? icon(ic) : null, label);
  if (!label && title) b.setAttribute('aria-label', title);
  return b;
}
const BANNER_IC = { err: 'alert', warn: 'alert', ok: 'check', info: 'info' };
function banner(kind, text, actions = []) {
  const b = h('div', { class: `banner ${kind}`, role: kind === 'err' ? 'alert' : 'status' }, icon(BANNER_IC[kind]));
  const t = h('div', { class: 'b-text' }, text);
  if (actions.length) t.append(h('div', { class: 'b-acts' }, actions.map(([l, f, o = {}]) => btn(l, f, o))));
  b.append(t);
  return b;
}
function setMsg(box, kind, text, actions) { box.replaceChildren(text ? banner(kind, text, actions) : ''); }
const copyText = async (t) => { try { await navigator.clipboard.writeText(t); return true; } catch { return false; } };

const st = { videos: [], name: null, info: null, s: null, caps: [], hookImg: null, hookBox: null,
             seed: 0, ideas: null, renderJob: null, media: [], audio: [], audioDur: {} };
const sel = { kind: null, ids: [] };          // kind: piece | sound | hook | cap
const view = { frame: 'clean', peek: false, hoverStage: null, guides: [], capBox: null };
const video = $('#src'), insEl = $('#ins');

// ---------------------------------------------------------------- geometry ----
// the same maths as make_shorts.game_crop / layout_filter
const camHeight = (s) => Math.round(H * s.cam_share / 2) * 2;
function gameCrop(s) {
  const camH = camHeight(s);
  const gw = (W / (H - camH)) * 9 / 16;
  const z = Math.max(0.1, s.game_zoom);
  const cw = Math.min(1, gw / z), ch = Math.min(1, 1 / z);
  let gx;
  if (s.game_x == null) {
    const [x, , w] = s.cam;
    gx = 0.5 - cw / 2;
    if (x < gx + cw && x + w > gx) gx = (x + w / 2) < 0.5 ? x + w : x - cw;
  } else gx = s.game_x - cw / 2;
  const gy = s.game_y - ch / 2;
  return { x: clamp(gx, 0, 1 - cw), y: clamp(gy, 0, 1 - ch), w: cw, h: ch };
}
const autoHookY = (s) => s.layout === 'split' ? camHeight(s) : Math.floor(H * 0.2);
const hookCentre = (s) => s.hook_y != null ? s.hook_y : autoHookY(s);
// where TikTok / Reels / Shorts put their own buttons and text (approximate, in 1080x1920 units)
const SAFE = { top: 220, bottom: 330, right: 150, rightFrom: 760 };

// ------------------------------------------------------------- live preview ----
const pv = $('#preview'), pc = pv.getContext('2d');
const tiny = document.createElement('canvas'), tc = tiny.getContext('2d');

function cover(sx, sy, sw, sh, dw, dh) {           // centred part of the source with the dest's shape
  const a = dw / dh;
  if (sw / sh > a) { const n = sh * a; return [sx + (sw - n) / 2, sy, n, sh]; }
  const n = sw / a; return [sx, sy + (sh - n) / 2, sw, n];
}
let SRC = null;                                     // what blurred()/fitted() draw from
function blurred(sx, sy, sw, sh, dx, dy, dw, dh, dark) {   // cheap blur: shrink a lot, then stretch back
  tiny.width = 36; tiny.height = Math.max(1, Math.round(36 * dh / dw));
  tc.drawImage(SRC || video, sx, sy, sw, sh, 0, 0, tiny.width, tiny.height);
  pc.imageSmoothingEnabled = true;
  pc.drawImage(tiny, dx, dy, dw, dh);
  pc.fillStyle = `rgba(0,0,0,${dark})`; pc.fillRect(dx, dy, dw, dh);
}
function fitted(sx, sy, sw, sh, dx, dy, dw, dh) {
  const k = Math.min(dw / sw, dh / sh), w = sw * k, hh = sh * k;
  pc.drawImage(SRC || video, sx, sy, sw, sh, dx + (dw - w) / 2, dy + (dh - hh) / 2, w, hh);
}
function drawInsert(src, sw, sh, fit) {             // a video or photo put in between
  SRC = src;
  if (fit === 'fill') pc.drawImage(src, ...cover(0, 0, sw, sh, W, H), 0, 0, W, H);
  else { blurred(...cover(0, 0, sw, sh, W, H), 0, 0, W, H, 0.1); fitted(0, 0, sw, sh, 0, 0, W, H); }
  SRC = null;
}
function drawOriginal(src, sw, sh) {                // the untouched frame, letterboxed (compare)
  const k = Math.min(W / sw, H / sh), w = sw * k, hh = sh * k;
  pc.drawImage(src, 0, 0, sw, sh, (W - w) / 2, (H - hh) / 2, w, hh);
}

function drawPreview() {
  const s = st.s; if (!s) return;
  pc.setTransform(pv.width / W, 0, 0, pv.height / H, 0, 0);
  pc.fillStyle = '#000'; pc.fillRect(0, 0, W, H);
  const loc = locate(play.T), it = loc && loc.it;
  const orig = view.frame === 'orig' || view.peek;
  $('#compareTag').hidden = !orig;
  $('#bigPlay').style.display = play.on ? 'none' : 'flex';
  view.capBox = null;
  if (it && (it.type === 'video' || (it.type === 'freeze' && !freezeOfMain(it)))) {
    if (insEl.readyState >= 2 && insEl.videoWidth) orig ? drawOriginal(insEl, insEl.videoWidth, insEl.videoHeight) : drawInsert(insEl, insEl.videoWidth, insEl.videoHeight, it.fit);
    if (!orig) drawHook(s);
    return drawStageUi();
  }
  if (it && it.type === 'gap') { if (!orig) drawHook(s); return drawStageUi(); }
  if (it && it.type === 'image') {
    const im = imgFor(it);
    if (im.complete && im.naturalWidth) orig ? drawOriginal(im, im.naturalWidth, im.naturalHeight) : drawInsert(im, im.naturalWidth, im.naturalHeight, it.fit);
    if (!orig) drawHook(s);
    return drawStageUi();
  }
  const vw = video.videoWidth, vh = video.videoHeight;
  if (vw && video.readyState >= 2) {
    if (orig) drawOriginal(video, vw, vh);
    else if (s.layout === 'full') {
      blurred(...cover(0, 0, vw, vh, W, H), 0, 0, W, H, 0.1);
      fitted(0, 0, vw, vh, 0, 0, W, H);
    } else {
      const [x, y, w, hh] = s.cam, camH = camHeight(s), gameH = H - camH, arC = W / camH;
      const cx = x * vw, cy = y * vh, cw = w * vw, ch = hh * vh;
      if ((w * 16) / (hh * 9) >= arC * 0.85) {        // wide webcam: fill the top, trim the sides
        const ww = Math.min(cw, ch * arC), h2 = Math.min(ch, cw / arC);
        pc.drawImage(video, cx + (cw - ww) * 0.5, cy + (ch - h2) * 0.3, ww, h2, 0, 0, W, camH);
      } else {                                          // square-ish: all of it over a blurred copy
        blurred(cx, cy, cw, ch, 0, 0, W, camH, 0.08);
        const fw = cw * camH / ch;
        pc.drawImage(video, cx, cy, cw, ch, (W - fw) / 2, 0, fw, camH);
      }
      const g = gameCrop(s), gx = g.x * vw, gy = g.y * vh, gw = g.w * vw, gh = g.h * vh;
      pc.save(); pc.beginPath(); pc.rect(0, camH, W, gameH); pc.clip();
      if (s.game_zoom < 1) {
        blurred(...cover(gx, gy, gw, gh, W, gameH), 0, camH, W, gameH, 0.1);
        fitted(gx, gy, gw, gh, 0, camH, W, gameH);
      } else pc.drawImage(video, gx, gy, gw, gh, 0, camH, W, gameH);
      pc.restore();
    }
  }
  if (!orig) { drawHook(s); if (s.show_caps && !freezeOfMain(it)) drawCaptions(s, video.currentTime); }
  drawStageUi();
}

// the hook PNG is drawn by the server (Edge) so colour emoji work. While its size is being
// changed, the old image is scaled so the preview still follows the mouse instantly.
function hookRect(s) {                              // where the hook's visible text is, in short pixels
  const y0 = hookCentre(s);
  if (st.hookImg instanceof Image && st.hookImg.naturalWidth && st.hookBox) {
    const k = s.hook_size / (+st.hookImg.dataset.size || s.hook_size), b = st.hookBox;
    const cx = W / 2, x0 = cx + (b.x0 - cx) * k, x1 = cx + (b.x1 - cx) * k;
    const y1 = y0 + (b.y0 - 300) * k, y2 = y0 + (b.y1 - 300) * k;
    return { x: x0, y: y1, w: x1 - x0, h: y2 - y1, k };
  }
  if (s.hook && st.hookImg === 'failed') {
    pc.font = `74px "Arial Black", Arial`; const w = pc.measureText(s.hook).width;
    return { x: (W - w) / 2, y: y0 - 45, w, h: 90, k: 1 };
  }
  return null;
}
// When the hook shows: st.s.hook_spans = null (the whole short) or [{id, start, end}] in short time.
// Cutting it on the Text lane (split, delete, delete left/right, drag) makes the list real.
const ALL_ID = 'hook-all';
const hookSpans = () => st.s.hook_spans == null ? [{ id: ALL_ID, start: 0, end: total(), all: true }] : st.s.hook_spans;
function ownSpans() {
  if (st.s.hook_spans == null) {
    const sp = { id: uid(), start: 0, end: +total().toFixed(3) };
    st.s.hook_spans = [sp];
    sel.ids = sel.ids.map((id) => id === ALL_ID ? sp.id : id);
  }
  return st.s.hook_spans;
}
const hookOnAt = (T) => !st.s || st.s.hook_spans == null || st.s.hook_spans.some((sp) => T >= sp.start - 1e-3 && T < sp.end);
const spanAt = (T) => hookSpans().find((sp) => T >= sp.start - 1e-3 && T < sp.end + 1e-3);
const selSpans = () => hookSpans().filter((sp) => sel.ids.includes(sp.id));
function drawHook(s) {
  if (!hookOnAt(play.T)) return;
  if (!s.hook || !s.hook.trim()) return;
  const y0 = hookCentre(s);
  if (st.hookImg instanceof Image && st.hookImg.naturalWidth) {
    const k = s.hook_size / (+st.hookImg.dataset.size || s.hook_size);
    pc.drawImage(st.hookImg, W / 2 - (W / 2) * k, y0 - 300 * k, W * k, 600 * k);
  } else if (st.hookImg === 'failed') {             // no Edge: the same plain text the render falls back to
    pc.font = `74px "Arial Black", Arial`; pc.textAlign = 'center'; pc.textBaseline = 'middle';
    pc.lineJoin = 'round'; pc.lineWidth = 12; pc.strokeStyle = '#000'; pc.strokeText(s.hook, W / 2, y0);
    pc.fillStyle = '#fff'; pc.fillText(s.hook, W / 2, y0);
  }
}
function wrap(text, maxW) {
  const words = text.split(/\s+/), lines = []; let cur = '';
  for (const w of words) {
    const t = cur ? cur + ' ' + w : w;
    if (pc.measureText(t).width > maxW && cur) { lines.push(cur); cur = w; } else cur = t;
  }
  if (cur) lines.push(cur);
  return lines;
}
function drawCaptions(s, t) {
  const now = st.caps.filter((c) => c.start <= t && t < c.end);
  if (!now.length) return;
  const cs = s.caption_size;
  pc.font = `bold ${cs}px Arial`; pc.textAlign = 'center'; pc.textBaseline = 'alphabetic'; pc.lineJoin = 'round';
  let bottom = H - s.caption_margin, maxW = 0;
  for (const c of now.slice().reverse()) {
    const lines = wrap(c.text, W - 180);
    for (let i = lines.length - 1; i >= 0; i--) {
      const y = bottom - cs * 0.22;
      maxW = Math.max(maxW, pc.measureText(lines[i]).width);
      pc.fillStyle = 'rgba(0,0,0,.6)'; pc.fillText(lines[i], W / 2 + 2, y + 2);
      pc.lineWidth = 8; pc.strokeStyle = '#000'; pc.strokeText(lines[i], W / 2, y);
      pc.fillStyle = s.caption_color; pc.fillText(lines[i], W / 2, y);
      bottom -= cs * 1.18;
    }
  }
  view.capBox = { x: (W - maxW) / 2 - 10, y: bottom + cs * 0.1, w: maxW + 20, h: H - s.caption_margin - bottom };
}
function captionRect(s) {                           // the captions' box (an empty placeholder when none is showing)
  if (view.capBox) return view.capBox;
  const cs = s.caption_size, b = H - s.caption_margin;
  return { x: 200, y: b - cs * 1.2, w: W - 400, h: cs * 1.25, ghost: true };
}

const hookKey = (s) => `${s.hook}|${s.emoji}|${s.hook_size}`;
let hookTimer = null;
function refreshHook(now = false) {
  clearTimeout(hookTimer);
  hookTimer = setTimeout(() => {
    const s = st.s; if (!s) return;
    if (!s.hook.trim()) { st.hookImg = null; st.hookBox = null; drawAll(); return; }
    const key = hookKey(s);
    if (st.hookImg instanceof Image && st.hookImg.dataset.key === key) return;
    const img = new Image();
    img.dataset.key = key; img.dataset.size = s.hook_size;
    img.onload = () => { if (st.s && hookKey(st.s) === key) { st.hookImg = img; st.hookBox = inkBox(img); drawAll(); } };
    img.onerror = () => { st.hookImg = 'failed'; drawAll(); };
    img.src = `/api/hook.png?text=${enc(s.hook)}&emoji=${enc(s.emoji)}&size=${s.hook_size}`;
  }, now ? 0 : 350);
}
function inkBox(img) {                              // the drawn part of the hook PNG, in 1080x600 units
  const c = document.createElement('canvas'), w = 270, hh = 150; c.width = w; c.height = hh;
  const x = c.getContext('2d', { willReadFrequently: true }); x.drawImage(img, 0, 0, w, hh);
  const d = x.getImageData(0, 0, w, hh).data;
  let x0 = w, y0 = hh, x1 = -1, y1 = -1;
  for (let y = 0; y < hh; y++) for (let i = 0; i < w; i++) if (d[(y * w + i) * 4 + 3] > 24) { if (i < x0) x0 = i; if (i > x1) x1 = i; if (y < y0) y0 = y; if (y > y1) y1 = y; }
  if (x1 < 0) return { x0: 340, x1: 740, y0: 250, y1: 350 };
  return { x0: x0 * 4, x1: (x1 + 1) * 4, y0: y0 * 4, y1: (y1 + 1) * 4 };
}

// --------------------------------------------- stage overlay: handles, guides, safe zones ----
const su = $('#stageUi'), sx = su.getContext('2d');
function drawStageUi() {
  sx.setTransform(su.width / W, 0, 0, su.height / H, 0, 0);
  sx.clearRect(0, 0, W, H);
  const s = st.s; if (!s || view.frame === 'orig' || view.peek) return;
  if (view.frame === 'safe') {
    sx.fillStyle = 'rgba(0,0,0,.45)';
    sx.fillRect(0, 0, W, SAFE.top); sx.fillRect(0, H - SAFE.bottom, W, SAFE.bottom);
    sx.fillRect(W - SAFE.right, SAFE.rightFrom, SAFE.right, H - SAFE.bottom - SAFE.rightFrom);
    sx.strokeStyle = 'rgba(242,193,78,.8)'; sx.lineWidth = 3; sx.setLineDash([14, 10]);
    sx.beginPath(); sx.moveTo(0, SAFE.top); sx.lineTo(W, SAFE.top); sx.moveTo(0, H - SAFE.bottom); sx.lineTo(W, H - SAFE.bottom); sx.stroke();
    sx.setLineDash([]);
    sx.font = '600 26px "Segoe UI", sans-serif'; sx.fillStyle = 'rgba(255,255,255,.85)'; sx.textAlign = 'left';
    sx.fillText('App buttons + post text (approx.)', 24, H - SAFE.bottom + 44);
  }
  const box = (r, on, label, handles) => {
    if (!r) return;
    sx.lineWidth = on ? 4 : 3; sx.strokeStyle = on ? '#6CB0FF' : 'rgba(255,255,255,.7)';
    sx.setLineDash(on ? [] : [12, 8]); sx.strokeRect(r.x, r.y, r.w, r.h); sx.setLineDash([]);
    if (label) {
      sx.font = '600 24px "Segoe UI", sans-serif'; const tw = sx.measureText(label).width + 20;
      const ty = r.y > 44 ? r.y - 40 : r.y + r.h + 6;
      sx.fillStyle = on ? '#1F6FD1' : 'rgba(0,0,0,.7)'; sx.fillRect(r.x, ty, tw, 34);
      sx.fillStyle = '#fff'; sx.textAlign = 'left'; sx.textBaseline = 'middle'; sx.fillText(label, r.x + 10, ty + 17);
    }
    if (handles) for (const [hx, hy] of corners(r)) {
      sx.beginPath(); sx.arc(hx, hy, 11, 0, Math.PI * 2); sx.fillStyle = '#fff'; sx.fill(); sx.lineWidth = 4; sx.strokeStyle = '#1F6FD1'; sx.stroke();
    }
  };
  {
    const hr = s.hook && hookOnAt(play.T) && hookRect(s), cr = s.show_caps ? captionRect(s) : null;
    const hookOn = sel.kind === 'hook', capOn = sel.kind === 'cap';
    if (hr && (hookOn || view.hoverStage === 'hook' || stageDrag?.what === 'hook')) box(pad(hr, 12), hookOn, hookOn ? 'Hook' : null, hookOn);
    if (cr && (capOn || view.hoverStage === 'cap' || stageDrag?.what === 'cap')) box(pad(cr, 8), capOn, capOn ? (cr.ghost ? 'Captions go here' : 'Captions') : null, false);
  }
  for (const g of view.guides) {
    sx.strokeStyle = '#F2C14E'; sx.lineWidth = 3; sx.beginPath(); sx.moveTo(0, g.y); sx.lineTo(W, g.y); sx.stroke();
    sx.font = '600 24px "Segoe UI", sans-serif'; sx.fillStyle = '#F2C14E'; sx.textAlign = 'right'; sx.textBaseline = 'bottom';
    sx.fillText(g.label, W - 16, g.y - 6);
  }
}
const pad = (r, p) => ({ x: r.x - p, y: r.y - p, w: r.w + 2 * p, h: r.h + 2 * p });
const corners = (r) => [[r.x, r.y], [r.x + r.w, r.y], [r.x, r.y + r.h], [r.x + r.w, r.y + r.h]];
const inR = (p, r) => r && p.x >= r.x && p.x <= r.x + r.w && p.y >= r.y && p.y <= r.y + r.h;

// drag the hook / captions right on the preview; corner handles resize the hook
let stageDrag = null;
function stagePt(e) { const r = su.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width * W, y: (e.clientY - r.top) / r.height * H, k: W / r.width }; }
function stageHit(p) {
  const s = st.s; if (!s || view.frame === 'orig') return null;
  const hr = s.hook && hookOnAt(play.T) && hookRect(s);
  if (hr && sel.kind === 'hook') for (const [i, [hx, hy]] of corners(pad(hr, 12)).entries()) if (Math.hypot(p.x - hx, p.y - hy) < 16 * p.k) return { what: 'hookSize', corner: i };
  if (hr && inR(p, pad(hr, 12))) return { what: 'hook' };
  if (s.show_caps && inR(p, pad(captionRect(s), 8))) return { what: 'cap' };
  return null;
}
function snapY(y, targets, k) {                     // jump to a guide when close (8 screen px)
  if (!tl.snapOn) return { y, guide: null };
  for (const g of targets) if (Math.abs(y - g.y) < 10 * k) return { y: g.y, guide: g };
  return { y, guide: null };
}
su.addEventListener('pointermove', (e) => {
  const p = stagePt(e);
  if (!stageDrag) {
    const hit = stageHit(p);
    su.style.cursor = !hit ? 'pointer' : hit.what === 'hookSize' ? (hit.corner % 3 === 0 ? 'nwse-resize' : 'nesw-resize') : 'ns-resize';
    const hv = hit ? (hit.what === 'cap' ? 'cap' : 'hook') : null;
    if (hv !== view.hoverStage) { view.hoverStage = hv; drawStageUi(); setHint(hv === 'hook' ? 'Hook: drag up or down to move it. Click it to select it, then drag a corner to resize.' : hv === 'cap' ? 'Captions: drag up or down to move them. Click to select and style them.' : null); }
    return;
  }
  const d = stageDrag, s = st.s, dy = p.y - d.p.y;
  if (!d.moved && Math.hypot(p.x - d.p.x, dy) < 3 * p.k) return;
  if (!d.moved) { d.moved = true; pushUndo(d.what === 'cap' ? 'Move captions' : d.what === 'hookSize' ? 'Resize hook' : 'Move hook'); }
  view.guides = [];
  if (d.what === 'hook') {
    const auto = autoHookY(s), targets = [{ y: auto, label: s.layout === 'split' ? 'Seam (auto)' : 'Auto' }, { y: H / 2, label: 'Centre' }];
    const r = snapY(clamp(d.v + dy, 150, 1770), targets, p.k);
    s.hook_y = r.guide && r.guide.y === auto ? null : Math.round(r.y);
    if (r.guide) view.guides = [r.guide];
  } else if (d.what === 'cap') {
    const r = snapY(clamp(H - d.v + dy, 200, H), [{ y: H - SAFE.bottom, label: 'Above the app’s text' }, { y: H / 2, label: 'Centre' }], p.k);
    s.caption_margin = Math.round(H - r.y); if (r.guide) view.guides = [r.guide];
  } else {
    const c = { x: W / 2, y: hookCentre(s) }, d0 = Math.max(20, Math.hypot(d.p.x - c.x, d.p.y - c.y));
    s.hook_size = Math.round(clamp(d.v * Math.hypot(p.x - c.x, p.y - c.y) / d0, 40, 100));
  }
  drawAll(); refreshInspector();
});
su.addEventListener('pointerdown', (e) => {
  if (e.button !== 0 || !st.s) return;
  const p = stagePt(e), hit = stageHit(p);
  if (!hit) { stageDrag = { what: 'play', p }; return; }
  const s = st.s;
  stageDrag = { ...hit, p, moved: false, v: hit.what === 'hook' ? hookCentre(s) : hit.what === 'cap' ? s.caption_margin : s.hook_size };
  su.setPointerCapture(e.pointerId);
});
su.addEventListener('pointerup', () => {
  const d = stageDrag; stageDrag = null; view.guides = [];
  if (!d) return;
  if (d.what === 'play') { togglePlay(); return; }
  if (!d.moved) setSel(d.what === 'cap' ? 'cap' : 'hook', d.what === 'cap' ? currentCapIds() : [(spanAt(play.T) || hookSpans()[0] || {}).id].filter(Boolean));
  else { if (d.what === 'hookSize') refreshHook(); save(); }
  drawAll(); refreshInspector();
});
su.addEventListener('pointerleave', () => { if (!stageDrag && view.hoverStage) { view.hoverStage = null; drawStageUi(); setHint(null); } });
function currentCapIds() {
  const t = video.currentTime, c = st.caps.find((x) => x.start <= t && t < x.end);
  return c ? [c._id] : [];
}

// ------------------------------------------------- original view + boxes (in the inspector) ----
const sv = h('canvas', { id: 'srcView', width: 640, height: 360, 'aria-label': 'The original clip with the webcam (red) and gameplay (green) boxes',
  'data-hint': 'Drag inside a box to move it, drag its round handles to resize. Red = webcam, green = gameplay (its size is the zoom).' });
const sc = sv.getContext('2d');
function camBox() { const [x, y, w, hh] = st.s.cam; return { x, y, w, h: hh }; }
function drawSource() {
  const s = st.s; if (!s || !sv.isConnected) return;
  const vw = video.videoWidth || 16, vh = video.videoHeight || 9;
  const want = Math.round(sv.width * vh / vw);
  if (sv.height !== want) sv.height = want;
  sc.fillStyle = '#000'; sc.fillRect(0, 0, sv.width, sv.height);
  if (video.readyState >= 2) sc.drawImage(video, 0, 0, sv.width, sv.height);
  if (s.layout !== 'split') return;
  const g = gameCrop(s), c = camBox(), X = sv.width, Y = sv.height;
  const px = X / (sv.getBoundingClientRect().width || X);
  const R = (b) => [b.x * X, b.y * Y, b.w * X, b.h * Y];
  sc.fillStyle = 'rgba(0,0,0,.55)'; sc.fillRect(0, 0, X, Y);
  if (video.readyState >= 2) {
    const k = video.videoWidth / X;
    for (const b of [g, c]) { const [x, y, w, hh] = R(b); if (w > 0 && hh > 0) sc.drawImage(video, x * k, y * k, w * k, hh * k, x, y, w, hh); }
  }
  const active = boxDrag ? (boxDrag.kind.startsWith('cam') ? 'cam' : 'game') : hoverBox;
  const box = (b, col, label, which) => {
    const [x, y, w, hh] = R(b), on = active === which;
    sc.lineWidth = (on ? 2.5 : 2) * px; sc.strokeStyle = col;
    sc.strokeRect(x + sc.lineWidth / 2, y + sc.lineWidth / 2, w - sc.lineWidth, hh - sc.lineWidth);
    sc.font = `600 ${11 * px}px "Segoe UI", sans-serif`; sc.textBaseline = 'middle'; sc.textAlign = 'left';
    const tw = sc.measureText(label).width + 10 * px, th = 16 * px, tx = x + 6 * px, ty = y >= th + 3 * px ? y - th - 2 * px : y + 6 * px;
    sc.fillStyle = col; sc.beginPath(); sc.roundRect(tx, ty, tw, th, 3 * px); sc.fill();
    sc.fillStyle = '#fff'; sc.fillText(label, tx + 5 * px, ty + th / 2 + px / 2);
    const ks = which === 'cam' && on ? [...CORNERS, ...EDGES] : CORNERS;
    for (const kk of ks) {
      const [hx, hy] = handlePos(b, kk);
      sc.beginPath(); sc.arc(hx * X, hy * Y, (on ? 5 : 4) * px, 0, Math.PI * 2);
      sc.fillStyle = '#fff'; sc.fill(); sc.lineWidth = 2 * px; sc.strokeStyle = col; sc.stroke();
    }
  };
  box(g, '#22c55e', 'Gameplay', 'game');
  box(c, '#ef4444', 'Webcam', 'cam');
}
let hoverBox = null, boxDrag = null;
const CORNERS = ['tl', 'tr', 'bl', 'br'], EDGES = ['t', 'b', 'l', 'r'];
const CURSOR = { tl: 'nwse-resize', br: 'nwse-resize', tr: 'nesw-resize', bl: 'nesw-resize', t: 'ns-resize', b: 'ns-resize', l: 'ew-resize', r: 'ew-resize' };
function handlePos(b, k) {
  const x = k.includes('l') ? b.x : k.includes('r') ? b.x + b.w : b.x + b.w / 2;
  const y = k.includes('t') ? b.y : k.includes('b') ? b.y + b.h : b.y + b.h / 2;
  return [x, y];
}
function svPoint(e) { const r = sv.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height, r }; }
function svHit(p) {
  const s = st.s; if (!s || s.layout !== 'split') return null;
  const c = camBox(), g = gameCrop(s), tx = 10 / p.r.width, ty = 10 / p.r.height;
  const near = (b, k) => { const [hx, hy] = handlePos(b, k); return Math.abs(p.x - hx) < tx && Math.abs(p.y - hy) < ty; };
  for (const k of [...CORNERS, ...EDGES]) if (near(c, k)) return { kind: 'camResize', k };
  for (const k of CORNERS) if (near(g, k)) return { kind: 'gameResize', k };
  if (p.x >= c.x && p.x <= c.x + c.w && p.y >= c.y && p.y <= c.y + c.h) return { kind: 'camMove' };
  if (p.x >= g.x && p.x <= g.x + g.w && p.y >= g.y && p.y <= g.y + g.h) return { kind: 'gameMove' };
  return null;
}
sv.addEventListener('pointermove', (e) => {
  const p = svPoint(e);
  if (!boxDrag) {
    const hit = svHit(p); sv.style.cursor = !hit ? 'default' : hit.k ? CURSOR[hit.k] : 'move';
    const hb = hit ? (hit.kind.startsWith('cam') ? 'cam' : 'game') : null;
    if (hb !== hoverBox) { hoverBox = hb; drawSource(); }
    return;
  }
  const s = st.s, dx = p.x - boxDrag.p.x, dy = p.y - boxDrag.p.y, [x, y, w, hh] = boxDrag.cam, k = boxDrag.k;
  if (!boxDrag.moved) { boxDrag.moved = true; pushUndo(boxDrag.kind.startsWith('cam') ? 'Move webcam box' : 'Move gameplay box'); }
  const MIN = 0.04;
  if (boxDrag.kind === 'camMove') s.cam = [clamp(x + dx, 0, 1 - w), clamp(y + dy, 0, 1 - hh), w, hh];
  else if (boxDrag.kind === 'camResize') {
    let L = x, T = y, R = x + w, B = y + hh;
    if (k.includes('l')) L = clamp(x + dx, 0, R - MIN);
    if (k.includes('r')) R = clamp(x + w + dx, L + MIN, 1);
    if (k.includes('t')) T = clamp(y + dy, 0, B - MIN);
    if (k.includes('b')) B = clamp(y + hh + dy, T + MIN, 1);
    s.cam = [L, T, R - L, B - T];
  } else if (boxDrag.kind === 'gameResize') {
    const g = boxDrag.g, ax = k.includes('l') ? g.x + g.w : g.x, ay = k.includes('t') ? g.y + g.h : g.y;
    const gw1 = (W / (H - camHeight(s))) * 9 / 16;
    const zw = gw1 / Math.max(0.02, Math.abs(p.x - ax)), zh = 1 / Math.max(0.02, Math.abs(p.y - ay));
    s.game_zoom = Math.round(clamp(Math.min(zw, zh), 0.35, 3) * 100) / 100;
    const n = gameCrop({ ...s, game_x: 0.5, game_y: 0.5 });
    s.game_x = clamp(k.includes('l') ? ax - n.w / 2 : ax + n.w / 2, 0, 1);
    s.game_y = clamp(k.includes('t') ? ay - n.h / 2 : ay + n.h / 2, 0, 1);
  } else {
    s.game_x = clamp(boxDrag.g.x + boxDrag.g.w / 2 + dx, 0, 1);
    if (s.game_zoom > 1) s.game_y = clamp(boxDrag.g.y + boxDrag.g.h / 2 + dy, 0, 1);
  }
  changed();
});
sv.addEventListener('pointerdown', (e) => {
  const p = svPoint(e), hit = svHit(p);
  if (!hit) return;
  boxDrag = { ...hit, p, cam: [...st.s.cam], g: gameCrop(st.s), moved: false };
  sv.setPointerCapture(e.pointerId); e.preventDefault();
});
sv.addEventListener('pointerup', () => { boxDrag = null; drawSource(); });
sv.addEventListener('pointerleave', () => { if (!boxDrag && hoverBox) { hoverBox = null; drawSource(); } });
sv.addEventListener('pointercancel', () => { boxDrag = null; });

// ------------------------------------------------------------- timeline model ----
// st.s.timeline is the video track, in order. Each item lasts itemDur() seconds in the short:
//   {id, type: 'main', in, out}                         a piece of this clip (seconds in it)
//   {id, type: 'video', src, file, in, out, volume, fit} another video (src: 'media' | 'clips')
//   {id, type: 'image', src, file, dur, fit}             a photo shown for dur seconds
// Times in "the short" (T) run from 0 to total(); sounds (overlays) are placed on T too.
const imgCache = {};
const mediaUrl = (it) => `/media/lib/${it.src || 'media'}/${enc(it.file)}`;
const isGap = (it) => !!it && it.type === 'gap';                          // an empty (black) stretch, left with the magnet off
const isStill = (it) => it.type === 'image' || it.type === 'freeze' || it.type === 'gap';   // lasts `dur` seconds, no in/out
const gapItem = (dur) => ({ id: uid(), type: 'gap', dur: +dur.toFixed(3) });
function tidyList(list) {                             // merge touching gaps, drop tiny ones and any at the very end
  const out = [];
  for (const it of list) {
    if (isGap(it)) { if (it.dur < 0.02) continue; const last = out[out.length - 1]; if (isGap(last)) { last.dur = +(last.dur + it.dur).toFixed(3); continue; } out.push({ ...it }); continue; }
    out.push(it);
  }
  while (out.length && isGap(out[out.length - 1])) out.pop();
  return out;
}
function tidyGaps() { const a = st.s.timeline, t = tidyList(a); a.splice(0, a.length, ...t); }
const itemDur = (it) => isStill(it) ? it.dur : it.out - it.in;
function seq() {
  let t = 0;
  return ((st.s && st.s.timeline) || []).map((it, i) => { const r = { it, i, start: t, dur: itemDur(it) }; t += r.dur; return r; });
}
const total = () => seq().reduce((a, r) => a + r.dur, 0);
function locate(T) {
  const q = seq(); if (!q.length) return null;
  for (const r of q) if (T < r.start + r.dur - 1e-6) return { ...r, local: Math.max(0, T - r.start) };
  const r = q[q.length - 1]; return { ...r, local: r.dur };
}
function srcToOut(t) {
  for (const r of seq()) if (r.it.type === 'main' && t >= r.it.in - 1e-6 && t < r.it.out) return r.start + t - r.it.in;
  return null;
}
function fullLen(it) {
  if (it.type === 'main') return (st.info && st.info.duration) || it.out;
  const m = it.src === 'clips' ? st.videos.find((v) => v.name === it.file) : st.media.find((x) => x.name === it.file);
  return (m && m.duration) || it.out;
}
function imgFor(it) {
  const u = mediaUrl(it); let im = imgCache[u];
  if (!im) { im = new Image(); im.onload = () => drawAll(); im.src = u; imgCache[u] = im; }
  return im;
}
const pieceLabel = (it) => it.type === 'main' ? 'Clip' : it.type === 'freeze' ? 'Freeze frame' : it.type === 'gap' ? 'Gap' : it.file;
const KIND_NAME = { main: 'Clip piece', video: 'Video', image: 'Photo', freeze: 'Freeze frame', gap: 'Gap' };
const freezeOfMain = (it) => it && it.type === 'freeze' && (it.of || 'main') === 'main';

// ------------------------------------------------------------- playback ----
const play = { on: false, T: 0, last: 0 };
const elFor = (it) => it.type === 'main' ? video : it.type === 'video' ? insEl : null;
function prepare(loc) {
  const it = loc.it;
  if (it.type === 'gap') { if (!video.paused) video.pause(); if (!insEl.paused) insEl.pause(); return; }
  if (it.type === 'freeze') {
    if (!video.paused) video.pause();
    if (!insEl.paused) insEl.pause();
    if (freezeOfMain(it)) { if (Math.abs(video.currentTime - it.at) > 0.02) video.currentTime = it.at; }
    else { const u = mediaUrl(it); if (insEl.dataset.url !== u) { insEl.dataset.url = u; insEl.src = u; } if (Math.abs(insEl.currentTime - it.at) > 0.02) insEl.currentTime = it.at; }
    return;
  }
  if (it.type === 'main') {
    if (!insEl.paused) insEl.pause();
    const t = it.in + loc.local; if (Math.abs(video.currentTime - t) > 0.04) video.currentTime = t;
  } else {
    if (!video.paused) video.pause();
    if (it.type === 'video') {
      const u = mediaUrl(it);
      if (insEl.dataset.url !== u) { insEl.dataset.url = u; insEl.src = u; }
      const t = it.in + loc.local; if (Math.abs(insEl.currentTime - t) > 0.04) insEl.currentTime = t;
    } else { if (!insEl.paused) insEl.pause(); imgFor(it); }
  }
}
function startEl(loc) { const el = elFor(loc.it); if (el) el.play().catch(() => {}); play.last = performance.now(); }
function seekT(T) {
  if (!st.s) return;
  play.T = clamp(T, 0, total());
  const loc = locate(play.T); if (!loc) return;
  prepare(loc);
  if (play.on) startEl(loc);
  drawAll(); updateTime(); syncAudio();
}
function seekSrc(t) {
  const T = srcToOut(t);
  if (T != null) seekT(T); else { video.currentTime = t; drawSource(); }
}
function setPlayIcons(on) {
  for (const b of [$('#pmPlay')]) { b.querySelector('use').setAttribute('href', on ? '#i-pause' : '#i-play'); b.setAttribute('aria-label', on ? 'Pause' : 'Play'); }
}
function playStart() {
  if (!st.s || !total()) return;
  if (play.T >= total() - 0.05) play.T = 0;
  ensureAudio();
  play.on = true;
  const loc = locate(play.T); prepare(loc); startEl(loc);
  setPlayIcons(true);
  requestAnimationFrame(loop);
}
function playStop() {
  play.on = false; video.pause(); insEl.pause();
  setPlayIcons(false);
  drawAll(); syncAudio(); updateTime();
}
function togglePlay() { play.on ? playStop() : playStart(); }
function loop(ts) {
  if (!play.on) return;
  const loc = locate(play.T);
  if (!loc) return playStop();
  const it = loc.it, el = elFor(it);
  if (el) {
    if (!el.seeking) play.T = loc.start + clamp(el.currentTime - it.in, 0, loc.dur);
    if (el.ended || el.currentTime >= it.out - 0.012) play.T = loc.start + loc.dur;
  } else play.T = Math.min(loc.start + loc.dur, play.T + (ts - play.last) / 1000);
  play.last = ts;
  if (play.T >= loc.start + loc.dur - 0.001) {
    if (play.T >= total() - 0.01) { play.T = total(); return playStop(); }
    const nx = locate(loc.start + loc.dur);
    if (el && el !== elFor(nx.it)) el.pause();
    prepare(nx); startEl(nx);
  }
  drawAll(); updateTime(); syncAudio(); followHead();
  requestAnimationFrame(loop);
}
function drawAll() { drawPreview(); drawSource(); }
for (const el of [video, insEl]) {
  el.addEventListener('seeked', () => { if (!play.on) drawAll(); });
  el.addEventListener('loadeddata', () => drawAll());
  el.addEventListener('canplay', () => { if (!play.on) drawAll(); });
}
video.addEventListener('loadedmetadata', () => { if (st.info && video.duration) st.info.duration = video.duration; renderTL(); });
const stopThen = (f) => () => { if (play.on) playStop(); f(); };
$('#pmPlay').onclick = togglePlay;
$('#pmStart').onclick = stopThen(() => seekT(0));
$('#pmEnd').onclick = stopThen(() => seekT(total()));
$('#pmBack').onclick = stopThen(() => seekT(play.T - 1 / FPS));
$('#pmFwd').onclick = stopThen(() => seekT(play.T + 1 / FPS));

function updateTime() {
  $('#pmTime').textContent = fmt(play.T); $('#pmTotal').textContent = fmt(total());
  placeHead(); drawMinimap(); editButtons();
  const t = video.currentTime;
  $$('.cap-table tr[data-id]').forEach((tr) => { const c = capById(tr.dataset.id); tr.classList.toggle('now', !!c && c.start <= t && t < c.end); });
}

// ================================================================ undo / redo ====
// Every edit is a named step ("Split clip", "Move hook"). A snapshot of the settings + captions is
// kept for each; continuous changes (typing, dragging) merge into one step.
const hist = { undo: [], redo: [], key: null, at: 0 };
const snapshot = () => JSON.stringify({ s: st.s, caps: st.caps });
function pushUndo(label, mergeKey = null) {
  if (!st.s) return;
  const now = performance.now();
  if (mergeKey && hist.key === mergeKey && now - hist.at < 1500) { hist.at = now; return; }
  hist.undo.push({ label, snap: snapshot() }); if (hist.undo.length > 200) hist.undo.shift();
  hist.redo = []; hist.key = mergeKey; hist.at = now;
  undoButtons();
}
function restore(snap) {
  const o = JSON.parse(snap), capsDiffer = JSON.stringify(o.caps) !== JSON.stringify(st.caps);
  st.s = o.s; st.caps = o.caps;
  const ids = new Set([...st.s.timeline.map((x) => x.id), ...(st.s.overlays || []).map((x) => x.id), ...st.caps.map((c) => c._id), ...hookSpans().map((x) => x.id)]);
  sel.ids = sel.ids.filter((id) => ids.has(id));
  if ((sel.kind === 'piece' || sel.kind === 'sound') && !sel.ids.length) sel.kind = null;
  if (sel.kind === 'cap' && !sel.ids.length && !st.s.show_caps) sel.kind = null;
  refreshHook(true);
  renderTL(); renderInspector(); seekT(play.T); save(); if (capsDiffer) saveCaps();
  $('#projTitle').value = st.s.title;
}
function undo() {
  const e = hist.undo.pop(); if (!e) return;
  hist.redo.push({ label: e.label, snap: snapshot() }); hist.key = null; restore(e.snap); undoButtons(); flashStatus(`Undone: ${e.label}`);
}
function redo() {
  const e = hist.redo.pop(); if (!e) return;
  hist.undo.push({ label: e.label, snap: snapshot() }); hist.key = null; restore(e.snap); undoButtons(); flashStatus(`Redone: ${e.label}`);
}
function undoButtons() {
  const u = hist.undo.at(-1), r = hist.redo.at(-1);
  $('#undoBtn').disabled = $('#tlUndo').disabled = !u; $('#redoBtn').disabled = $('#tlRedo').disabled = !r;
  $('#tlUndo').title = u ? `Undo ${u.label} (Ctrl+Z)` : 'Nothing to undo'; $('#tlRedo').title = r ? `Redo ${r.label} (Ctrl+Y)` : 'Nothing to redo';
  $('#tlUndo').dataset.hint = u ? `Undo: ${u.label}` : 'Nothing to undo yet'; $('#tlRedo').dataset.hint = r ? `Redo: ${r.label}` : 'Nothing to redo';
  $('#undoBtn').title = u ? `Undo ${u.label} (Ctrl+Z)` : 'Nothing to undo';
  $('#redoBtn').title = r ? `Redo ${r.label} (Ctrl+Y)` : 'Nothing to redo';
  $('#undoBtn').dataset.hint = u ? `Undo: ${u.label}` : 'Nothing to undo yet';
  $('#redoBtn').dataset.hint = r ? `Redo: ${r.label}` : 'Nothing to redo';
}
$('#undoBtn').onclick = $('#tlUndo').onclick = undo; $('#redoBtn').onclick = $('#tlRedo').onclick = redo;

// ================================================================ saving ====
// saves wait a moment (dragging a slider doesn't send 100 requests); each remembers which clip
// it belongs to; switching clips or exporting sends any waiting save first.
let saveTimer = null, pendingSave = null, capTimer = null, pendingCaps = null, saveFailed = false;
function saveState(kind) {
  const el = $('#saveState'); el.className = 'save-state ' + (kind || '');
  if (kind === 'saving') el.replaceChildren('Saving…');
  else if (kind === 'ok') el.replaceChildren(icon('check'), 'Saved');
  else if (kind === 'err') el.replaceChildren(icon('alert'), "Changes aren't being saved", btn('Retry now', () => { saveFailed = false; save(); saveCaps(); }, { cls: 'btn sm link' }));
  else el.replaceChildren();
}
async function runSave(f) {
  saveState('saving');
  const r = await f();
  if (r && r.error) { saveFailed = true; saveState('err'); setHint(r.error); }
  else if (!pendingSave && !pendingCaps) { saveFailed = false; saveState('ok'); }
}
function save() {
  if (!st.s) return;
  clearTimeout(saveTimer);
  const name = st.name, s = st.s;
  pendingSave = () => { pendingSave = null; return runSave(() => api(`/api/video/${enc(name)}/settings`, { method: 'PUT', body: s })); };
  saveTimer = setTimeout(pendingSave, 400);
  if (!saveFailed) saveState('saving');
}
function saveCaps() {
  clearTimeout(capTimer);
  const name = st.name, caps = st.caps;
  pendingCaps = () => { pendingCaps = null; return runSave(() => api(`/api/video/${enc(name)}/captions`, { method: 'PUT', body: { captions: caps } })); };
  capTimer = setTimeout(pendingCaps, 500);
}
async function flushAll() {
  clearTimeout(saveTimer); clearTimeout(capTimer);
  if (pendingSave) await pendingSave();
  if (pendingCaps) await pendingCaps();
}
// after any settings change: redraw + save (+ the timeline when it shows that setting)
function changed(o = {}) { drawAll(); save(); refreshInspector(); if (o.tl) renderTL(); }

// ================================================================ inspector ====
// Shows only what the selection needs. The first group holds the 3-5 most used controls;
// the rest are folded groups, whose open/closed state is remembered per kind of selection.
const inspOpen = JSON.parse(localStorage.getItem('inspOpen') || '{}');
let inspRefresh = [];
function refreshInspector() { for (const f of inspRefresh) f(); }
function group(kind, gid, title, { open = false, pro = false, first = false } = {}, ...kids) {
  const key = `${kind}:${gid}`, isOpen = first || (inspOpen[key] ?? open);
  const box = h('section', { class: 'grp-box' + (isOpen ? '' : ' closed') + (pro ? ' pro' : ''), 'data-gid': gid });
  const head = first ? h('h3', { class: 'grp-head' }, title)
    : h('button', { class: 'grp-head', 'aria-expanded': String(isOpen) }, icon('chev-down', 'chev'), title, pro ? h('span', { class: 'pro-tag' }, 'PRO') : null);
  if (!first) head.onclick = () => {
    const o = box.classList.toggle('closed'); head.setAttribute('aria-expanded', String(!o));
    inspOpen[key] = !o; localStorage.setItem('inspOpen', JSON.stringify(inspOpen)); drawSource();
  };
  box.append(head, h('div', { class: 'grp-body' }, kids));
  return box;
}

// smart slider: drag (Shift = fine), click the number to type, arrow keys nudge, double-click resets
function slider(o) {
  const { label, min, max, step = 1, get, set, def, unit = '', dec = 0, undo: ul, hint, disabled, onEnd } = o;
  const fine = o.fine ?? step / 10;
  const num = h('input', { class: 'sl-num', type: 'text', inputmode: 'decimal', 'aria-label': label });
  const fill = h('i', { class: 'sl-fill' }), thumb = h('i', { class: 'sl-thumb' });
  const track = h('div', { class: 'sl-track', role: 'slider', tabindex: 0, 'aria-label': label, 'aria-valuemin': min, 'aria-valuemax': max }, fill, thumb);
  const lab = h('div', { class: 'sl-label', title: 'Double-click to reset' }, label);
  const box = h('div', { class: 'sl', 'data-hint': `${hint ? hint + ' ' : ''}Drag (Shift for fine steps), type a number, or double-click to reset.` }, lab, num, track);
  const show = (v) => `${(+v).toFixed(dec)}${unit}`;
  const put = (v, fineMode = false) => {
    const q = fineMode ? fine : step;
    v = clamp(Math.round(v / q) * q, min, max);
    v = +v.toFixed(Math.max(dec, 3));
    if (v === get()) return;
    set(v);
  };
  const refresh = () => {
    const v = get(), f = (clamp(v, min, max) - min) / (max - min || 1), off = disabled && disabled();
    fill.style.width = `${f * 100}%`; thumb.style.left = `${f * 100}%`;
    if (document.activeElement !== num) num.value = show(v);
    track.setAttribute('aria-valuenow', v); track.setAttribute('aria-valuetext', show(v));
    box.classList.toggle('disabled', !!off); num.disabled = !!off; track.tabIndex = off ? -1 : 0;
  };
  let drag = null;
  track.onpointerdown = (e) => {
    if (disabled && disabled()) return;
    e.preventDefault(); track.focus(); track.setPointerCapture(e.pointerId); track.classList.add('drag');
    const r = track.getBoundingClientRect();
    drag = { x: e.clientX, v: get(), r, abs: !e.shiftKey };
    pushUndo(ul || `Change ${label.toLowerCase()}`);
    if (drag.abs) put(min + clamp((e.clientX - r.left) / r.width, 0, 1) * (max - min));
  };
  track.onpointermove = (e) => {
    if (!drag) return;
    const span = (max - min) / drag.r.width;
    if (e.shiftKey) { drag.v = get(); drag.x2 = drag.x2 ?? e.clientX; put(drag.v + (e.clientX - drag.x2) * span * 0.1, true); drag.x2 = e.clientX; }
    else { drag.x2 = null; put(min + clamp((e.clientX - drag.r.left) / drag.r.width, 0, 1) * (max - min)); }
  };
  track.onpointerup = track.onpointercancel = () => { if (drag) { drag = null; track.classList.remove('drag'); onEnd && onEnd(); } };
  track.onkeydown = (e) => {
    const d = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10 }[e.key];
    if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); pushUndo(ul || `Change ${label.toLowerCase()}`, 'sl:' + label); put(e.key === 'Home' ? min : max); onEnd && onEnd(); return; }
    if (!d) return;
    e.preventDefault(); e.stopPropagation();
    pushUndo(ul || `Change ${label.toLowerCase()}`, 'sl:' + label);
    put(get() + d * (e.shiftKey ? fine : step), e.shiftKey); onEnd && onEnd();
  };
  const reset = () => { if (def == null || (disabled && disabled())) return; pushUndo(`Reset ${label.toLowerCase()}`); put(typeof def === 'function' ? def() : def); onEnd && onEnd(); };
  lab.ondblclick = reset; track.ondblclick = reset;
  num.onfocus = () => num.select();
  num.onchange = () => { const v = parseFloat(num.value); if (!isNaN(v)) { pushUndo(ul || `Change ${label.toLowerCase()}`); put(v, true); onEnd && onEnd(); } num.value = show(get()); };
  num.onkeydown = (e) => { if (e.key === 'Enter') num.blur(); else if (e.key === 'Escape') { num.value = show(get()); num.blur(); } };
  inspRefresh.push(refresh); refresh();
  box.dataset.ctl = o.id || label;
  return box;
}
// a setting of st.s as a slider (value shown = setting × scale)
function sSlider(key, label, min, max, o = {}) {
  const k = o.scale || 1;
  return slider({ label, min, max, def: o.def, ...o, get: () => +((st.s[key] ?? 0) * k).toFixed(4), set: (v) => { st.s[key] = v / k; o.after ? o.after() : changed(); } });
}
function textField(label, get, set, { area = false, undo: ul, hint, placeholder, id } = {}) {
  const inp = h(area ? 'textarea' : 'input', { rows: area ? 2 : null, placeholder, 'aria-label': label, spellcheck: area ? 'true' : 'false', id });
  inp.oninput = () => { pushUndo(ul || `Edit ${label.toLowerCase()}`, 'text:' + label); set(inp.value); };
  inspRefresh.push(() => { if (document.activeElement !== inp) inp.value = get() ?? ''; });
  inp.value = get() ?? '';
  return h('label', { class: 'fld', 'data-hint': hint }, label, inp);
}
function numField(label, get, set, { step = 0.1, min = 0, max = 1e6, undo: ul, hint, unit = 's', dec = 2 } = {}) {
  const inp = h('input', { type: 'number', step, min, max, 'aria-label': label, class: 'num' });
  inp.onchange = () => { const v = parseFloat(inp.value); if (!isNaN(v)) { pushUndo(ul || `Change ${label.toLowerCase()}`); set(clamp(v, min, max)); } inp.value = (+get()).toFixed(dec); };
  inspRefresh.push(() => { if (document.activeElement !== inp) inp.value = (+get()).toFixed(dec); });
  inp.value = (+get()).toFixed(dec);
  return h('label', { class: 'fld', 'data-hint': hint || `${label}: type a number, or use the arrow keys` }, `${label} (${unit})`, inp);
}
function segCtl(label, opts, get, set, { hint } = {}) {
  const seg = h('div', { class: 'seg full', role: 'radiogroup', 'aria-label': label });
  for (const [v, text, ic] of opts) {
    const b = h('button', { role: 'radio', onclick: () => { if (get() !== v) set(v); } }, ic ? icon(ic) : null, text);
    b.dataset.v = v; seg.append(b);
  }
  const refresh = () => seg.querySelectorAll('button').forEach((b) => { const on = b.dataset.v === String(get()); b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); });
  inspRefresh.push(refresh); refresh();
  return h('div', { class: 'fld', 'data-hint': hint }, label ? h('div', {}, label) : null, seg);
}
function checkCtl(label, get, set, { hint } = {}) {
  const c = h('input', { type: 'checkbox' });
  c.onchange = () => set(c.checked);
  inspRefresh.push(() => { c.checked = !!get(); });
  c.checked = !!get();
  return h('label', { class: 'check', 'data-hint': hint }, c, label);
}

const INSP_TITLE = { none: 'Project', hook: 'Hook', cap: 'Caption', sound: 'Sound' };
function renderInspector() {
  const body = $('#inspBody'); inspRefresh = [];
  if (!st.s) { body.replaceChildren(); return; }
  const scroll = body.scrollTop;
  let title, kids;
  if (sel.kind === 'piece') [title, kids] = inspPieces();
  else if (sel.kind === 'sound') [title, kids] = inspSound();
  else if (sel.kind === 'hook') [title, kids] = [INSP_TITLE.hook, inspHook()];
  else if (sel.kind === 'cap') [title, kids] = [INSP_TITLE.cap, inspCaption()];
  else if (sel.kind === 'all') [title, kids] = ['Everything', inspAll()];
  else [title, kids] = [INSP_TITLE.none, inspProject()];
  $('#inspTitle').textContent = title;
  body.replaceChildren(...kids);
  if (sel.kind === renderInspector.lastKind) body.scrollTop = scroll;
  renderInspector.lastKind = sel.kind;
  drawSource();
}
function flashCtl(names) {                         // show which controls an automatic step changed
  for (const n of names) for (const el of $$(`#inspBody [data-ctl="${n}"]`)) { el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash'); }
}

// ---- everything selected: the edit buttons act on every track at the playhead ----
function inspAll() {
  const caps = st.s.show_caps ? st.caps.length : 0;
  return [group('all', 'main', 'Everything is selected', { first: true },
    h('p', { class: 'hint num' }, `${st.s.timeline.filter((x) => !isGap(x)).length} video pieces · ${hookSpans().length && st.s.hook ? hookSpans().length : 0} hook parts · ${caps} captions · ${(st.s.overlays || []).length} sounds`),
    h('p', { class: 'hint' }, 'The edit buttons now act on every track at the playhead:'),
    h('p', { class: 'hint' }, 'Split (S): cuts the video, the hook, sounds and the caption line under the playhead, all at the same spot.'),
    h('p', { class: 'hint' }, 'Delete left / right (Q / W): removes that part of the video piece under the playhead, and the same stretch of time from the hook and sounds. Its captions go with it.'),
    h('p', { class: 'hint' }, `Delete (Del): removes the video piece under the playhead and everything on top of it. ${tl.magnet ? 'The magnet is on, so everything after moves left together and stays in sync.' : 'The magnet is off, so nothing moves: the video gets a gap.'}`),
    h('div', { class: 'row' }, btn('Done (select nothing)', () => setSel(null), { cls: 'btn sm block' })))];
}

// ---- nothing selected: the project (layout, ideas, post, sound, captions) ----
function inspProject() {
  const s = st.s, split = s.layout === 'split';
  const detectMsg = h('div', { id: 'detectMsg' });
  if (st.detectMsg) detectMsg.append(banner(...st.detectMsg));
  const layout = group('none', 'layout', 'Layout', { first: true },
    segCtl(null, [['split', 'Cam + gameplay', 'split-layout'], ['full', 'Whole video', 'full-layout']], () => s.layout,
      (v) => { pushUndo('Change layout'); s.layout = v; renderInspector(); changed(); },
      { hint: 'Layout preset: the webcam on top and the gameplay below, or the whole video over a blurred copy of itself' }),
    h('div', { class: 'row' }, btn(st.detecting ? 'Finding…' : 'Auto-find webcam & gameplay in this clip', () => autoDetect(true),
      { cls: 'btn sm block', ic: 'wand', disabled: st.detecting, hint: 'Looks through this clip for the streamer\'s webcam and the gameplay, then moves the boxes onto them. You can adjust them after.' })),
    detectMsg,
    split ? [sv, h('div', { class: 'legend' }, h('span', {}, h('i', { style: 'border-color:#ef4444' }), 'Webcam'), h('span', {}, h('i', { style: 'border-color:#22c55e' }), 'Gameplay (size = zoom)')),
      sSlider('cam_share', 'Webcam height in the short', 20, 60, { scale: 100, unit: '%', def: 38, id: 'camShare', hint: 'How much of the short the webcam takes, from the top.' }),
      h('div', { class: 'row' }, btn(s.game_x == null ? 'Gameplay is centred automatically' : 'Centre the gameplay automatically',
        () => { pushUndo('Auto gameplay position'); s.game_x = null; renderInspector(); changed(); }, { cls: 'btn sm block', disabled: s.game_x == null, hint: 'Put the gameplay back in the automatic spot: centred, away from the webcam' }))] : null,
    checkCtl('Show spoken captions', () => s.show_caps, (v) => { pushUndo(v ? 'Show captions' : 'Hide captions'); s.show_caps = v; changed({ tl: true }); },
      { hint: 'Burn the spoken-word captions into the short' }));
  const box = group('none', 'boxes', 'Webcam & gameplay, exact', { pro: true },
    slider({ label: 'Webcam left', min: 0, max: 95, unit: '%', get: () => Math.round(s.cam[0] * 100), set: (v) => { s.cam[0] = v / 100; s.cam[2] = Math.min(s.cam[2], 1 - s.cam[0]); changed(); }, id: 'camX' }),
    slider({ label: 'Webcam top', min: 0, max: 95, unit: '%', get: () => Math.round(s.cam[1] * 100), set: (v) => { s.cam[1] = v / 100; s.cam[3] = Math.min(s.cam[3], 1 - s.cam[1]); changed(); }, id: 'camY' }),
    slider({ label: 'Webcam width', min: 5, max: 100, unit: '%', get: () => Math.round(s.cam[2] * 100), set: (v) => { s.cam[2] = Math.min(v / 100, 1 - s.cam[0]); changed(); }, id: 'camW' }),
    slider({ label: 'Webcam height', min: 5, max: 100, unit: '%', get: () => Math.round(s.cam[3] * 100), set: (v) => { s.cam[3] = Math.min(v / 100, 1 - s.cam[1]); changed(); }, id: 'camH' }),
    sSlider('game_zoom', 'Gameplay zoom', 35, 300, { scale: 100, step: 5, unit: '%', def: 100, id: 'gameZoom', hint: '100 fills the gameplay area. Higher zooms in; lower shows more, over a blurred copy.' }),
    slider({ label: 'Gameplay left ↔ right', min: 0, max: 100, unit: '%', def: null, id: 'gameX', get: () => { const g = gameCrop(s); return Math.round((s.game_x != null ? s.game_x : g.x + g.w / 2) * 100); }, set: (v) => { s.game_x = v / 100; changed(); } }),
    sSlider('game_y', 'Gameplay up ↕ down', 0, 100, { scale: 100, unit: '%', def: 50, id: 'gameY', disabled: () => s.game_zoom <= 1, hint: 'Zoom in above 100% first: until then the gameplay already uses the full height.' }));
  if (!split) box.hidden = true;
  const ideas = group('none', 'ideas', 'Hook & title ideas', {}, ideasBlock(true));
  const post = group('none', 'post', 'Post caption', {},
    textField('Title (also the file name)', () => s.title, (v) => { s.title = v; s.auto_text = false; $('#projTitle').value = v; save(); }, { undo: 'Rename' }),
    textField('Hashtags', () => s.hashtags, (v) => { s.hashtags = v; save(); }),
    textField('@mention', () => s.mention, (v) => { s.mention = v; save(); }),
    textField('Streamer name', () => s.name, (v) => { s.name = v; save(); }, { hint: 'Used in suggested hooks and titles', placeholder: 'e.g. Lacy' }),
    h('div', { class: 'row' }, btn('Copy post caption', copyPost, { ic: 'copy', cls: 'btn sm block' })));
  const sound = group('none', 'sound', 'Sound', {},
    sSlider('orig_volume', "Clip's own sound", 0, 200, { scale: 100, step: 5, unit: '%', def: 100, after: () => { renderTL(); syncAudio(); changed(); }, hint: '100 = as recorded, 0 = silent.' }));
  const caps = group('none', 'captions', 'Captions', {}, captionsMakeBlock(),
    h('p', { class: 'hint' }, st.caps.length ? `${st.caps.length} lines. Click one on the timeline, or the captions on the preview, to edit and style them.` : 'No captions yet.'));
  return [layout, box, caps, ideas, post, sound];
}
function postText() { const s = st.s; return `${s.title}\n\n${s.mention} ${s.hashtags}`.replace(/\n\n\s+/, '\n\n').trim(); }
async function copyPost() { flashStatus((await copyText(postText())) ? 'Post caption copied' : "Couldn't copy: your browser blocked the clipboard"); }

// ---- clip pieces (one or several) ----
function inspPieces() {
  const items = sel.ids.map((id) => st.s.timeline.find((x) => x.id === id)).filter(Boolean);
  if (!items.length) { sel.kind = null; return [INSP_TITLE.none, inspProject()]; }
  const kids = [];
  if (items.length > 1) {
    const dur = items.reduce((a, it) => a + itemDur(it), 0);
    const g = group('multi', 'main', `${items.length} pieces · ${dur.toFixed(1)} s`, { first: true },
      h('p', { class: 'hint' }, 'Delete removes them all as one step. Drag one to move them together.'));
    const ovl = items.every((it) => it.type !== 'main');
    if (ovl) g.lastChild.append(segCtl('How they fill the screen', [['fit', 'Fit (blurred sides)'], ['fill', 'Fill (crop)']],
      () => items.every((it) => (it.fit || 'fit') === items[0].fit) ? items[0].fit || 'fit' : '',
      (v) => { pushUndo('Change fit'); items.forEach((it) => { it.fit = v; }); changed(); }));
    if (items.every((it) => it.type === 'video')) g.lastChild.append(slider({ label: 'Volume', min: 0, max: 200, step: 5, unit: '%', def: 100,
      get: () => Math.round((items[0].volume ?? 1) * 100), set: (v) => { items.forEach((it) => { it.volume = v / 100; }); syncAudio(); save(); refreshInspector(); } }));
    return [`${items.length} selected`, [g]];
  }
  const it = items[0], r = seq().find((x) => x.it === it);
  const full = fullLen(it);
  const where = h('p', { class: 'hint num' });
  inspRefresh.push(() => { const q = seq().find((x) => x.it === it); if (q) where.textContent = `In the short: ${fmt(q.start)} → ${fmt(q.start + q.dur)} (${q.dur.toFixed(2)} s)`; });
  const inOut = it.type === 'image' ? [] : [
    numField('Starts at, in the file', () => it.in, (v) => { it.in = Math.min(v, it.out - 0.2); timelineChanged(); }, { max: full, undo: 'Trim start', hint: 'Where this piece starts inside its file. Dragging its left edge on the timeline does the same.' }),
    numField('Ends at, in the file', () => it.out, (v) => { it.out = clamp(v, it.in + 0.2, full); timelineChanged(); }, { max: full, undo: 'Trim end', hint: 'Where this piece ends inside its file. Nothing is cut from the file itself.' })];
  if (it.type === 'gap') {
    kids.push(group('gap', 'main', 'Gap', { first: true }, where,
      h('p', { class: 'hint' }, 'An empty stretch of the video track: it shows black in the short (the hook and any sounds still play). It was left by an edit with the main track magnet off.'),
      h('div', { class: 'row' }, btn('Close this gap', () => deleteSelected(), { ic: 'trash', cls: 'btn sm block', hint: 'Removes the gap; everything after it moves left' }))));
    return [KIND_NAME.gap, kids];
  }
  if (it.type === 'freeze') {
    const of = freezeOfMain(it) ? 'this clip' : it.file;
    kids.push(group('freeze', 'main', 'Freeze frame', { first: true }, where,
      slider({ label: 'Hold for', min: 0.3, max: 10, step: 0.1, dec: 1, unit: ' s', def: 3, get: () => it.dur, set: (v) => { it.dur = v; timelineChanged(); }, undo: 'Change freeze length',
        hint: 'How long the picture stays still. Or drag its right edge on the timeline.' }),
      numField('Frame, from the file at', () => it.at, (v) => { it.at = Math.min(v, fullLen({ ...it, type: freezeOfMain(it) ? 'main' : 'video', out: v + 1 }) - 0.05); timelineChanged(); },
        { undo: 'Change frozen frame', hint: `Which moment of ${of} is held` }),
      freezeOfMain(it) ? h('p', { class: 'hint' }, 'It uses this clip’s layout (webcam + gameplay). Its sound is silent; music you add keeps playing.')
        : segCtl('How it fills the screen', [['fit', 'Fit (blurred sides)'], ['fill', 'Fill (crop)']], () => it.fit || 'fit', (v) => { pushUndo('Change fit'); it.fit = v; changed(); })));
    return [KIND_NAME.freeze, kids];
  }
  if (it.type === 'main') {
    kids.push(group('main', 'main', 'Trim & sound', { first: true }, where, h('div', { class: 'grid2' }, inOut),
      sSlider('orig_volume', 'Clip sound (every piece)', 0, 200, { scale: 100, step: 5, unit: '%', def: 100, after: () => { renderTL(); syncAudio(); changed(); } }),
      h('div', { class: 'row' }, btn('Edit the layout of this clip', () => setSel(null), { ic: 'split-layout', cls: 'btn sm block', hint: 'Webcam and gameplay boxes, in the Project settings' }))));
  } else {
    const fit = segCtl('How it fills the screen', [['fit', 'Fit (blurred sides)'], ['fill', 'Fill (crop)']], () => it.fit || 'fit',
      (v) => { pushUndo('Change fit'); it.fit = v; changed(); }, { hint: 'Fit shows all of it over a blurred copy. Fill crops it to fill the 9:16 frame.' });
    const main = it.type === 'image'
      ? group('image', 'main', 'Timing & fit', { first: true }, where,
          slider({ label: 'Show for', min: 0.3, max: 15, step: 0.1, dec: 1, unit: ' s', def: 3, get: () => it.dur, set: (v) => { it.dur = v; timelineChanged(); }, undo: 'Change photo length' }), fit)
      : group('video', 'main', 'Fit, sound & trim', { first: true }, where, fit,
          slider({ label: 'Volume', min: 0, max: 200, step: 5, unit: '%', def: 100, get: () => Math.round((it.volume ?? 1) * 100), set: (v) => { it.volume = v / 100; syncAudio(); save(); refreshInspector(); } }),
          h('div', { class: 'grid2' }, inOut));
    kids.push(main, group(it.type, 'replace', 'Replace with…', {}, replaceBlock(it)));
  }
  kids.push(h('p', { class: 'insp-sub' }, it.type === 'main' ? 'Drag its ends on the timeline to trim. Nothing is cut from the file.' : it.file));
  return [KIND_NAME[it.type], kids];
}
function replaceBlock(it) {
  const opts = [...st.media.map((m) => ({ ...m, src: 'media' })), ...st.videos.filter((v) => v.name !== st.name).map((v) => ({ name: v.name, kind: 'video', duration: v.duration, src: 'clips' }))];
  if (!opts.length) return h('p', { class: 'hint' }, 'Add videos or photos in the Media bin first.');
  const sl = h('select', { 'aria-label': 'Replace with' }, opts.map((m, i) => h('option', { value: i }, `${m.kind === 'image' ? 'Photo' : 'Video'} · ${m.name}`)));
  return h('div', {}, h('label', { class: 'fld' }, 'File', sl), btn('Replace', () => {
    const m = opts[+sl.value]; pushUndo('Replace media');
    it.file = m.name; it.src = m.src;
    if (m.kind === 'image') { if (it.type !== 'image') { const d = itemDur(it); delete it.in; delete it.out; delete it.volume; it.type = 'image'; it.dur = d; } }
    else { if (it.type === 'image') { const d = it.dur; delete it.dur; it.type = 'video'; it.in = 0; it.out = Math.min(d, m.duration || d); it.volume = 1; } else it.out = Math.min(it.out, m.duration || it.out); }
    timelineChanged(); renderInspector();
  }, { cls: 'btn sm block' }));
}

// ---- a sound ----
function inspSound() {
  const ovs = (st.s.overlays || []).filter((o) => sel.ids.includes(o.id));
  if (!ovs.length) { sel.kind = null; return [INSP_TITLE.none, inspProject()]; }
  if (ovs.length > 1) return [`${ovs.length} sounds`, [group('sounds', 'main', `${ovs.length} sounds`, { first: true },
    slider({ label: 'Volume', min: 0, max: 200, step: 5, unit: '%', def: 100, get: () => Math.round(ovs[0].volume * 100), set: (v) => { ovs.forEach((o) => { o.volume = v / 100; }); overlaysChanged(); } }),
    h('p', { class: 'hint' }, 'Delete removes them all as one step.'))]];
  const ov = ovs[0], full = st.audioDur[ov.file];
  const L = () => ovLen(ov);
  const main = group('sound', 'main', ov.file, { first: true },
    slider({ label: 'Volume', min: 0, max: 200, step: 5, unit: '%', def: 100, get: () => Math.round(ov.volume * 100), set: (v) => { ov.volume = v / 100; overlaysChanged(); } }),
    slider({ label: 'Fade in', min: 0, max: 5, step: 0.1, dec: 1, unit: ' s', def: 0, get: () => ov.fade_in || 0, set: (v) => { ov.fade_in = Math.min(v, L()); overlaysChanged(); } }),
    slider({ label: 'Fade out', min: 0, max: 5, step: 0.1, dec: 1, unit: ' s', def: 0, get: () => ov.fade_out || 0, set: (v) => { ov.fade_out = Math.min(v, L()); overlaysChanged(); } }),
    h('div', { class: 'grid2' },
      numField('Starts at', () => ov.start, (v) => { ov.start = Math.min(v, tlDur() - 0.1); overlaysChanged(); }, { undo: 'Move sound', hint: 'When the sound starts, in the short' }),
      numField('Length', L, (v) => { ov.dur = full ? clamp(v, 0.2, full - (ov.in || 0)) : Math.max(0.2, v); overlaysChanged(); }, { undo: 'Trim sound' })));
  const more = group('sound', 'more', 'Trim inside the sound', {},
    numField('Plays from', () => ov.in || 0, (v) => { ov.in = full ? Math.min(v, full - 0.2) : v; if (ov.dur != null && full) ov.dur = Math.min(ov.dur, full - ov.in); overlaysChanged(); },
      { undo: 'Trim sound', hint: 'Skip this much of the start of the sound' }),
    h('div', { class: 'row' },
      btn('Start at the playhead', () => { pushUndo('Move sound'); ov.start = +play.T.toFixed(2); overlaysChanged(); }, { cls: 'btn sm' }),
      btn('Play from just before', () => { seekT(Math.max(0, ov.start - 1)); if (!play.on) playStart(); }, { cls: 'btn sm', ic: 'play' })));
  return [INSP_TITLE.sound, [main, more, h('p', { class: 'insp-sub' }, full ? `${full.toFixed(1)} s long file` : 'This file is missing from “audio downloads”.')]];
}

// ---- the hook ----
function inspHook() {
  const s = st.s;
  const main = group('hook', 'main', 'Hook text', { first: true },
    textField('Hook (big text on screen)', () => s.hook, (v) => { s.hook = v; s.auto_text = false; refreshHook(); changed({ tl: true }); }, { area: true, undo: 'Edit hook' }),
    textField('Emoji after it', () => s.emoji, (v) => { s.emoji = v; s.auto_text = false; refreshHook(); changed(); }, { undo: 'Edit emoji' }),
    sSlider('hook_size', 'Size', 40, 100, { def: 66, after: () => { changed(); }, onEnd: () => refreshHook(), hint: 'Or drag a corner of the hook on the preview.' }),
    checkCtl(s.layout === 'split' ? 'Sits on the webcam / gameplay seam' : 'At the default height', () => s.hook_y == null,
      (v) => { pushUndo('Hook position'); s.hook_y = v ? null : hookCentre(s); changed(); }, { hint: 'Auto keeps the hook on the join between webcam and gameplay, even if you change the layout' }),
    slider({ label: 'Height from the top', min: 150, max: 1770, step: 10, unit: ' px', def: null, get: () => hookCentre(s), set: (v) => { s.hook_y = v; changed(); }, disabled: () => s.hook_y == null, id: 'hookY', hint: 'Or drag the hook up and down on the preview.' }));
  const when = group('hook', 'when', 'When it shows', { open: true },
    h('p', { class: 'hint num' }, s.hook_spans == null ? 'The whole short.' : s.hook_spans.length ? s.hook_spans.map((sp) => `${fmt(sp.start)} → ${fmt(sp.end)}`).join(' · ') : 'Nowhere: it is cut out everywhere.'),
    h('p', { class: 'hint' }, 'On the Text lane: S splits it at the playhead, Del cuts the selected part out, Q / W cut left / right of the playhead. Drag its ends to trim it.'),
    s.hook_spans != null ? h('div', { class: 'row' }, btn('Show it the whole time again', () => { pushUndo('Show the hook'); s.hook_spans = null; setSel('hook', [ALL_ID]); save(); drawAll(); }, { cls: 'btn sm block' })) : null,
    h('div', { class: 'row' }, btn('Clear the hook text', () => { pushUndo('Clear hook'); s.hook = ''; refreshHook(true); setSel(null); changed({ tl: true }); }, { cls: 'btn sm block danger-hover', ic: 'trash' })));
  return [main, when, group('hook', 'ideas', 'Suggest hooks', { open: true }, ideasBlock(false))];
}

// ---- a caption line (+ the style of all captions) ----
const capById = (id) => st.caps.find((c) => c._id === id);
function inspCaption() {
  const s = st.s, c = sel.ids.length === 1 ? capById(sel.ids[0]) : null;
  const kids = [];
  if (sel.ids.length > 1) kids.push(group('cap', 'many', `${sel.ids.length} captions selected`, { first: true },
    h('p', { class: 'hint' }, 'Del removes all of them as one step (Ctrl+Z brings them back). Shift-click picks every line in between, Ctrl-click adds or removes one.'),
    h('div', { class: 'row' }, btn(`Delete these ${sel.ids.length} captions`, () => deleteSelected(), { cls: 'btn sm block danger-hover', ic: 'trash' }))));
  if (c) {
    const lowBox = h('div');
    const showLow = () => {
      lowBox.replaceChildren();
      if (c.low && c.low.length) lowBox.append(h('div', { class: 'banner warn' }, icon('alert'), h('div', { class: 'b-text' }, 'Check these words, the speech recogniser wasn’t sure: ',
        h('span', { class: 'word-list' }, c.low.map((w) => h('b', { class: 'low-word' }, w))))));
    };
    showLow();
    kids.push(group('cap', 'main', 'This line', { first: true },
      textField('Text', () => c.text, (v) => { c.text = v; c.low = (c.low || []).filter((w) => v.toLowerCase().includes(w.toLowerCase())); capsEdited(); showLow(); }, { area: true, undo: 'Edit caption' }),
      lowBox,
      h('div', { class: 'grid2' },
        numField('Start', () => c.start, (v) => { c.start = Math.min(v, c.end - 0.1); capsEdited(true); }, { undo: 'Move caption', hint: 'Time in the original clip' }),
        numField('End', () => c.end, (v) => { c.end = Math.max(v, c.start + 0.1); capsEdited(true); }, { undo: 'Move caption' }))));
  }
  kids.push(group('cap', 'style', 'All captions', { open: true },
    checkCtl('Show spoken captions', () => s.show_caps, (v) => { pushUndo(v ? 'Show captions' : 'Hide captions'); s.show_caps = v; changed({ tl: true }); }),
    sSlider('caption_size', 'Size', 30, 100, { def: 54 }),
    sSlider('caption_margin', 'Position (up from the bottom)', 0, 1720, { step: 10, unit: ' px', def: 330, hint: '330 sits just above TikTok/Reels’ own text. Or drag the captions on the preview.' }),
    h('label', { class: 'fld' }, 'Colour', h('span', { class: 'inline' }, colorInput()))));
  kids.push(group('cap', 'lines', 'All lines', {}, capTable(),
    btn('Add a line at the playhead', addCaption, { ic: 'plus', cls: 'btn sm block' })));
  kids.push(group('cap', 'remake', 'Remake captions', {}, captionsMakeBlock()));
  return kids;
}
function colorInput() {
  const inp = h('input', { type: 'color', 'aria-label': 'Caption colour' });
  inp.oninput = () => { pushUndo('Caption colour', 'color'); st.s.caption_color = inp.value; changed(); };
  inspRefresh.push(() => { inp.value = st.s.caption_color; }); inp.value = st.s.caption_color;
  return inp;
}
function capTable() {
  const tb = h('tbody');
  for (const c of st.caps) {
    const a = h('input', { type: 'number', step: 0.1, value: c.start.toFixed(2), 'aria-label': 'Start' });
    const b = h('input', { type: 'number', step: 0.1, value: c.end.toFixed(2), 'aria-label': 'End' });
    const t = h('input', { class: 'text', value: c.text, 'aria-label': 'Text' });
    a.onchange = () => { pushUndo('Move caption'); c.start = +a.value; capsEdited(true); };
    b.onchange = () => { pushUndo('Move caption'); c.end = +b.value; capsEdited(true); };
    t.oninput = () => { pushUndo('Edit caption', 'cap:' + c._id); c.text = t.value; capsEdited(); };
    const go = h('button', { class: 'ib sm', 'aria-label': 'Select this line', onclick: () => { setSel('cap', [c._id]); seekSrc(c.start + 0.01); } }, icon('play'));
    const del = h('button', { class: 'ib sm danger-hover', 'aria-label': 'Delete this line', onclick: () => { pushUndo('Delete caption'); st.caps = st.caps.filter((x) => x !== c); capsEdited(true); renderInspector(); } }, icon('x'));
    tb.append(h('tr', { 'data-id': c._id, class: c.low && c.low.length ? 'low' : '' }, h('td', { class: 'a' }, go), h('td', { class: 't' }, a), h('td', { class: 't' }, b), h('td', {}, t), h('td', { class: 'a' }, del)));
  }
  return st.caps.length ? h('table', { class: 'cap-table' }, tb) : h('p', { class: 'hint' }, 'No lines yet.');
}
function capsEdited(rebuild) {
  st.caps.sort((x, y) => x.start - y.start);
  drawAll(); renderTL(); saveCaps(); if (rebuild) refreshInspector();
}
function addCaption() {
  pushUndo('Add caption');
  const t = +video.currentTime.toFixed(2), c = { start: t, end: +(t + 1.5).toFixed(2), text: 'New line', _id: uid(), low: [] };
  st.caps.push(c); st.caps.sort((x, y) => x.start - y.start);
  saveCaps(); setSel('cap', [c._id]);
}
let capConfirm = false;
function captionsMakeBlock() {
  const box = h('div');
  const opts = h('div', { class: 'grid2 pro' },
    h('label', { class: 'fld', 'data-hint': "'small' is more accurate but needs about 1 GB of free memory. The first use downloads the model." }, 'Accuracy',
      h('select', { id: 'capModel' }, h('option', { value: 'base' }, 'base (lighter)'), h('option', { value: 'small' }, 'small (more accurate)'))),
    h('label', { class: 'fld' }, 'Words per line', h('input', { type: 'number', id: 'capWords', min: 1, max: 8, value: localStorage.getItem('capWords') || 3 })));
  const go = () => {
    if (st.caps.length && !capConfirm) { capConfirm = true; renderInspector(); return; }
    capConfirm = false; makeCaptions();
  };
  if (capConfirm) box.append(h('div', { class: 'confirm' }, `This replaces your ${st.caps.length} lines.`,
    btn('Replace', go, { cls: 'btn sm primary' }), btn('Cancel', () => { capConfirm = false; renderInspector(); }, { cls: 'btn sm' })));
  else box.append(btn(st.captioning ? 'Making captions…' : st.caps.length ? 'Remake captions for this clip' : 'Make captions for this clip', go,
    { ic: 'mic', cls: 'btn sm block', disabled: st.captioning, hint: 'Listens to the clip and writes the spoken words as timed captions. Everything stays editable.' }));
  if (st.capMsg) box.append(banner(...st.capMsg));
  box.append(opts);
  setTimeout(() => { const m = $('#capModel'); if (m) m.value = localStorage.getItem('capModel') || 'base'; });
  return box;
}

// ================================================================ automatic steps ====
// They never change things invisibly: the boxes/sliders glide to the new values, the controls that
// changed flash, the status bar says what changed, and each run is one undo step.
function tween(apply, done) {
  if (reduceMotion) { apply(1); done(); return; }
  const t0 = performance.now();
  const step = (now) => { const k = Math.min(1, (now - t0) / 160), e = 1 - Math.pow(1 - k, 3); apply(e); drawAll(); refreshInspector(); if (k < 1) requestAnimationFrame(step); else done(); };
  requestAnimationFrame(step);
}
const DEFAULT_CAM = [0, 0, 0.25, 0.3];
async function autoDetect(manual) {
  const name = st.name; if (!name || st.detecting) return;
  st.detecting = true; st.detectMsg = null; renderInspector(); job('detect', 'Finding the webcam…');
  const r = await api(`/api/video/${enc(name)}/detect`, { method: 'POST' });
  st.detecting = false; job('detect', null);
  if (st.name !== name) return;
  if (r.error) {
    st.detectMsg = /OpenCV/.test(r.error)
      ? ['err', 'Auto-find needs OpenCV, which isn’t installed.', [['Copy install command', async () => flashStatus((await copyText('python -m pip install "opencv-python-headless<5"')) ? 'Install command copied: paste it in a terminal' : 'python -m pip install "opencv-python-headless<5"')]]]
      : ['err', `Auto-find failed: ${r.error}`, [['Try again', () => autoDetect(true)]]];
    return renderInspector();
  }
  const s = st.s;
  s.cam_detected = true;
  if (r.h > r.w) {
    st.detectMsg = ['info', 'This clip is already vertical, so it keeps the whole video.'];
    if (manual && s.layout !== 'full') { pushUndo('Auto-find webcam'); s.layout = 'full'; changed(); }
    else save();
    return renderInspector();
  }
  pushUndo('Auto-find webcam');
  const from = { cam: [...s.cam], zoom: s.game_zoom, gy: s.game_y };
  const to = { cam: r.cam ? r.cam.map((v, i) => r3(i === 2 ? Math.min(v, 1 - r.cam[0]) : i === 3 ? Math.min(v, 1 - r.cam[1]) : v)) : from.cam,
               zoom: r.game_h < 0.97 ? r3(1 / r.game_h) : 1, gy: r.game_h < 0.97 ? r3(r.game_y) : 0.5 };
  s.game_x = null;
  if (r.cam) s.layout = 'split';
  renderInspector();
  tween((e) => {
    s.cam = from.cam.map((v, i) => v + (to.cam[i] - v) * e); s.game_zoom = from.zoom + (to.zoom - from.zoom) * e; s.game_y = from.gy + (to.gy - from.gy) * e;
  }, () => {
    s.cam = to.cam; s.game_zoom = to.zoom; s.game_y = to.gy;
    const corner = (s.cam[1] < 0.5 ? 'top' : 'bottom') + '-' + (s.cam[0] + s.cam[2] / 2 < 0.5 ? 'left' : 'right');
    const what = r.cam ? `Webcam box moved to the ${corner}, gameplay zoom ${Math.round(s.game_zoom * 100)}%` : `Gameplay zoom ${Math.round(s.game_zoom * 100)}%`;
    st.detectMsg = r.cam ? ['ok', `Found the webcam${r.face ? ' (with the streamer in it)' : ''} and the gameplay. Drag the boxes if anything is off.`]
      : ['warn', "Couldn't find a webcam in this clip. Drag the red box onto it, or pick Whole video."];
    renderInspector(); changed(); flashCtl(['camShare', 'gameZoom', 'gameY', 'camX', 'camY', 'camW', 'camH']);
    flashStatus(`Auto-find: ${what}. Ctrl+Z undoes it.`);
  });
}

async function makeCaptions() {
  const name = st.name;
  const model = ($('#capModel') && isPro() ? $('#capModel').value : localStorage.getItem('capModel')) || 'base';
  const words = +(($('#capWords') && $('#capWords').value) || 3);
  localStorage.setItem('capModel', model); localStorage.setItem('capWords', words);
  st.captioning = true; st.capMsg = ['info', 'Listening to the clip… (the first time also downloads the model)']; renderInspector(); job('caps', 'Making captions…');
  const r = await api(`/api/video/${enc(name)}/transcribe`, { method: 'POST', body: { model, max_words: words } });
  st.captioning = false; job('caps', null);
  if (st.name !== name) return false;
  if (r.error) {
    const mem = /memory/i.test(r.error);
    st.capMsg = ['err', mem ? 'Not enough free memory to make captions. Close some apps (Chrome tabs, games) and try again.' : r.error,
      mem && model !== 'base' ? [['Try the lighter model', () => { localStorage.setItem('capModel', 'base'); makeCaptions(); }]] : [['Try again', makeCaptions]]];
    renderInspector(); return false;
  }
  pushUndo(`Auto captions (${r.captions.length} lines)`);
  st.caps = r.captions.map((c) => ({ ...c, _id: uid() }));
  const unsure = st.caps.filter((c) => c.low && c.low.length).length;
  st.capMsg = ['ok', `Made ${r.captions.length} caption lines.` + (unsure ? ` ${unsure} have words to check (underlined).` : '') +
    (r.fallback ? ` Used the lighter '${r.model}' model: not enough free memory for the one you picked.` : '')];
  renderTL(); drawAll(); renderInspector();
  return true;
}

// ---- hook + title ideas ----
const MOOD = { laugh: 'funny', wow: 'shocked', agitated: 'chaotic', hype: 'hype', spicy: 'spicy', loud: 'loud' };
async function getIdeas() {
  const name = st.name;
  if (!st.caps.length) { const ok = await makeCaptions(); if (!ok || st.name !== name) return null; }
  st.ideasBusy = true; job('ideas', 'Working out hook ideas…'); refreshIdeas();
  const r = await api(`/api/video/${enc(name)}/suggest`, { method: 'POST', body: { name: st.s.name, seed: st.seed } });
  st.ideasBusy = false; job('ideas', null);
  if (st.name !== name) return null;
  if (r.error) { flashStatus(`Couldn't suggest hooks: ${r.error}`); refreshIdeas(); return null; }
  st.ideas = r; refreshIdeas(); return r;
}
const ideaBoxes = new Set();
function refreshIdeas() { for (const b of ideaBoxes) if (b.isConnected) b.fill(); else ideaBoxes.delete(b); }
function chips(list, onPick, current) {
  return h('div', { class: 'chips' }, list.map((x) => h('button', { class: 'chip' + (x === current ? ' on' : ''), onclick: () => onPick(x) }, x)));
}
function ideasBlock(withTitles) {
  const box = h('div');
  box.fill = () => {
    const r = st.ideas, s = st.s; box.replaceChildren();
    box.append(h('div', { class: 'row' },
      btn(st.ideasBusy ? 'Working it out…' : r ? 'More ideas' : 'Suggest from this clip', () => { if (r) st.seed++; getIdeas(); },
        { ic: 'sparkle', cls: 'btn sm block', disabled: st.ideasBusy, hint: 'Reads what the streamer says and where it gets loudest, then suggests hooks and titles. Picking one just fills the field: you can still edit it.' })));
    if (!r) return;
    box.append(h('p', { class: 'hint' }, `Mood: ${MOOD[r.mood] || r.mood} · loudest at ${fmt(r.peak, false)} `,
      btn('Jump there', () => seekSrc(Math.max(0, r.peak - 2)), { cls: 'btn sm link' }), r.has_words ? '' : ' · no speech found, so these are general'));
    box.append(h('div', { class: 'hint' }, 'Hooks'), chips(r.hooks, (x) => { pushUndo('Pick hook'); s.hook = x; s.auto_text = false; refreshHook(); changed({ tl: true }); refreshIdeas(); }, s.hook));
    box.append(h('div', { class: 'hint' }, 'Emoji'), chips(r.emojis, (x) => { pushUndo('Pick emoji'); s.emoji = x; s.auto_text = false; refreshHook(); changed(); refreshIdeas(); }, s.emoji));
    if (withTitles) box.append(h('div', { class: 'hint' }, 'Titles'), chips(r.titles, (x) => { pushUndo('Pick title'); s.title = x; s.auto_text = false; $('#projTitle').value = x; changed(); refreshIdeas(); }, s.title));
  };
  box.fill(); ideaBoxes.add(box);
  return box;
}
async function autoText() {                         // first time a clip is opened: a hook + title that fit it
  const name = st.name;
  const r = await getIdeas();
  if (!r || st.name !== name || !st.s.auto_text) return;
  pushUndo('Auto hook & title');
  if (r.hooks.length) st.s.hook = r.hooks[0];
  st.s.emoji = r.emoji;
  if (r.titles.length) st.s.title = r.titles[0];
  st.s.auto_text = false; $('#projTitle').value = st.s.title;
  refreshHook(true); changed({ tl: true }); refreshIdeas();
  flashStatus(`Filled in a hook and title from what's said in the clip. Ctrl+Z undoes it.`);
}

// ================================================================ export ====
let openAfterExport = false;
async function startExport() {
  if (!st.name || st.renderJob) return;
  await flushAll();
  const r = await api(`/api/video/${enc(st.name)}/render`, { method: 'POST' });
  if (r.error) return showExport({ state: 'failed', err: r.error });
  st.renderJob = r.job; st.renderVideo = st.name;
  showExport({ state: 'queued', progress: 0 });
  poll(true);
}
function showExport(j) {
  const bar = $('#exportBar'), lbl = $('#exportLbl'), b = $('#exportBtn');
  bar.hidden = false;
  if (j.state === 'done') {
    b.disabled = false; lbl.textContent = 'Export'; job('export', null);
    bar.replaceChildren(h('div', { class: 'eb-row' }, icon('check'), h('span', { class: 'grow' }, `Saved to ready to upload: ${j.out}`),
      h('button', { class: 'ib sm', 'aria-label': 'Close', onclick: () => { bar.hidden = true; } }, icon('x'))),
      h('div', { class: 'row' }, btn('Watch', () => openSheet('Your short', h('video', { controls: true, autoplay: true, src: `/media/out/${enc(j.out)}?v=${Date.now()}` })), { ic: 'play' }),
        btn('Show in folder', () => reveal(j.out), { ic: 'folder' }), btn('Copy post caption', copyPost, { ic: 'copy' })));
    bar.firstChild.firstChild.style.color = 'var(--ok)';
    if (openAfterExport) { openAfterExport = false; reveal(j.out); }
  } else if (j.state === 'failed') {
    b.disabled = false; lbl.textContent = 'Export'; job('export', null);
    const err = j.err || 'Unknown error';
    bar.replaceChildren(banner('err', `Export failed: ${err.split('\n').find((l) => l.trim()) || err}`, [
      ['Retry export', () => { bar.hidden = true; startExport(); }, { cls: 'btn sm primary' }],
      ['Copy full error', async () => flashStatus((await copyText(err)) ? 'Error copied' : err)],
      ['Close', () => { bar.hidden = true; }]]));
  } else {
    const p = Math.round((j.progress || 0) * 100);
    b.disabled = true; lbl.textContent = `${p}%`; job('export', `Exporting ${p}%`, j.progress || 0);
    bar.replaceChildren(h('div', { class: 'eb-row' }, h('b', { class: 'grow' }, j.state === 'queued' ? 'Waiting to export…' : `Exporting… ${p}%`)),
      h('div', { class: 'bar' }, h('i', { style: `width:${p}%` })),
      h('div', { class: 'dim', style: 'margin-top:4px' }, 'You can keep editing: this export uses the settings from when you pressed Export.'));
  }
}
async function reveal(name) { const r = await api('/api/reveal', { method: 'POST', body: { name: name || '' } }); if (r.error) flashStatus(r.error); }
$('#exportBtn').onclick = startExport;
$('#exportMore').onclick = (e) => popover($('#exportMenu'), e.currentTarget, [
  ['Export and show in folder', () => { openAfterExport = true; startExport(); }, 'export'],
  ['Copy post caption', copyPost, 'copy'],
  null,
  ["Open the 'ready to upload' folder", () => reveal(''), 'folder']], 'right');

// ================================================================ menus + sheet ====
function popover(box, anchor, items, align = 'left') {
  if (!box.hidden && box.anchor === anchor) { box.hidden = true; return; }
  box.replaceChildren(); box.anchor = anchor;
  for (const it of items) {
    if (!it) { box.append(h('hr')); continue; }
    if (typeof it === 'string') { box.append(h('div', { class: 'mh' }, it)); continue; }
    const [label, f, ic, o = {}] = it;
    box.append(h('button', { class: 'mi' + (o.on ? ' on' : ''), role: 'menuitem', onclick: () => { box.hidden = true; f(); } },
      ic ? icon(ic) : h('span', { style: 'width:16px' }), h('span', { class: 'grow' }, label), o.key ? h('kbd', {}, o.key) : null));
  }
  box.hidden = false;
  const r = anchor.getBoundingClientRect();
  box.style.top = `${r.bottom + 4}px`;
  if (align === 'right') { box.style.left = ''; box.style.right = `${innerWidth - r.right}px`; } else { box.style.right = ''; box.style.left = `${r.left}px`; }
  box.querySelector('.mi')?.focus();
}
document.addEventListener('pointerdown', (e) => {
  for (const p of $$('.popover')) if (!p.hidden && !p.contains(e.target) && !p.anchor?.contains(e.target)) p.hidden = true;
});
$('#menuBtn').onclick = (e) => popover($('#menu'), e.currentTarget, [
  'Switch clip',
  ...st.videos.slice(0, 12).map((v) => [v.name, () => openVideo(v.name), 'film', { on: v.name === st.name }]),
  ...(st.videos.length > 12 ? [['All clips…', () => openBin('clips'), 'film']] : []),
  null,
  ['Keyboard shortcuts', showKeys, 'keyboard', { key: '?' }],
  [document.body.classList.contains('hints-off') ? 'Turn hover hints on' : 'Turn hover hints off', toggleHints, 'info'],
  ["Open the 'ready to upload' folder", () => reveal(''), 'folder']]);
function openSheet(title, ...content) {
  $('#sheetTitle').textContent = title; $('#sheetBody').replaceChildren(...content);
  $('#sheet').hidden = false; $('#sheetClose').focus();
}
function closeSheet() {
  $('#sheet').hidden = true; $$('#sheetBody iframe, #sheetBody video').forEach((x) => { x.src = 'about:blank'; x.remove(); });
}
$('#sheetClose').onclick = closeSheet;
$('#sheet').onclick = (e) => { if (e.target === $('#sheet')) closeSheet(); };
const KEYS = [['Space', 'Play / pause'], ['← →', 'One frame (Shift: one second)'], ['Home / End', 'Start / end'], ['S or Ctrl+B', 'Split at the playhead'],
  ['Del', 'Delete the selection (closes the gap)'], ['Q / W', 'Delete left / right of the playhead (closes the gap)'], ['I then O', 'Start / Stop: keep only the part between them'], ['R', 'Freeze frame at the playhead'], ['Ctrl+Z / Ctrl+Y', 'Undo / redo'], ['Ctrl+C / Ctrl+V', 'Copy / paste pieces or sounds at the playhead'],
  ['P', 'Main track magnet on/off (off: deleting leaves gaps, nothing slides)'], ['N', 'Snapping on/off'], ['+ / −', 'Zoom the timeline'], ['Shift+Z', 'Fit the whole short'], ['F', 'Full preview (Esc to leave)'],
  ['\\ (hold)', 'Compare with the original'], ['[ / ]', 'Hide / show the bins and the inspector'], ['F6', 'Move between panels'],
  ['Esc', 'Deselect / close'], ['Ctrl+E', 'Export'], [', / .', 'Pro: trim the selected piece’s end by one frame (Alt: its start)'], ['?', 'This list']];
function showKeys() { openSheet('Keyboard shortcuts', h('div', { class: 'keys' }, KEYS.flatMap(([k, d]) => [h('div', { class: 'k' }, h('kbd', {}, k)), h('div', {}, d)]))); }

// ================================================================ status bar ====
// left: what the thing under the mouse does (+ its key); right: background jobs
let hintTimer = null, tempUntil = 0;
const idleHint = () => document.body.dataset.view === 'watch' ? 'Switch channels on, press Start watching, and follow what happens in Activity. Alt+1 / 2 / 3 switch between Watch, Library and Edit.'
  : document.body.dataset.view === 'library' ? 'Click a clip to watch it. Edit short opens the automatic short with everything still changeable; Raw clip starts fresh.'
  : !st.s ? 'Get a clip from Google Drive to start.' : sel.kind ? 'Esc deselects · Del deletes · ? shows every shortcut' : 'Space plays · S splits · click anything on the timeline or preview to change it · ? shows every shortcut';
function setHint(text, key) {
  if (performance.now() < tempUntil) return;
  const el = $('#hintLine'); el.replaceChildren();
  if (!text) { el.append(idleHint()); return; }
  el.append(text); if (key) el.append(' ', h('kbd', {}, key));
}
function flashStatus(text) {
  tempUntil = 0; setHint(text); tempUntil = performance.now() + 4000;
  clearTimeout(hintTimer); hintTimer = setTimeout(() => { tempUntil = 0; setHint(null); }, 4000);
}
document.addEventListener('mouseover', (e) => {
  const t = e.target.closest('[data-hint], .ib[aria-label], button[aria-label]');
  if (!t) return setHint(null);
  setHint(t.dataset.hint || t.getAttribute('aria-label'), t.dataset.key);
});
document.addEventListener('focusin', (e) => { const t = e.target.closest('[data-hint]'); if (t) setHint(t.dataset.hint, t.dataset.key); });
function toggleHints() {
  const off = document.body.classList.toggle('hints-off');
  localStorage.setItem('hintsOff', off ? '1' : ''); $('#hintToggle').setAttribute('aria-pressed', String(!off));
}
$('#hintToggle').onclick = toggleHints;
if (localStorage.getItem('hintsOff')) toggleHints();
const jobsMap = {};
function job(key, text, progress, kind) {
  if (text == null) delete jobsMap[key]; else jobsMap[key] = { text, progress, kind };
  $('#jobs').replaceChildren(...Object.values(jobsMap).map((j) => h('span', { class: 'job' + (j.kind === 'err' ? ' err' : '') }, j.text,
    j.progress != null ? h('span', { class: 'bar' }, h('i', { style: `width:${j.progress * 100}%` })) : null)));
}

// ================================================================ clips / project ====
async function openVideo(name) {
  if (st.name === name) return;
  if (play.on) playStop();
  video.pause(); insEl.pause();
  await flushAll();
  dropAllOverlayEls();
  play.T = 0; sel.kind = null; sel.ids = []; keepFrom = null; hist.undo = []; hist.redo = []; undoButtons();
  st.name = name; st.s = null; st.caps = []; st.ideas = null; st.seed = 0; st.hookImg = null; st.hookBox = null;
  st.detectMsg = null; st.capMsg = null; capConfirm = false;
  if (st.renderVideo !== name) $('#exportBar').hidden = true;
  localStorage.setItem('lastClip', name);
  renderBins();
  const d = await api(`/api/video/${enc(name)}`);
  if (st.name !== name) return;
  if (d.error) { flashStatus(`Couldn't open ${name}: ${d.error}`); return; }
  st.info = d.info; st.s = d.settings; st.caps = d.captions.map((c) => ({ ...c, _id: uid() }));
  st.s.overlays = st.s.overlays || [];
  document.body.classList.remove('noclip'); $('#stageWrap').hidden = false; $('#emptyCard').hidden = true;
  video.src = `/media/src/${enc(name)}`; video.load();
  $('#projTitle').value = st.s.title; saveState(null);
  tl.fit = true; fitZoom(false); seekT(0); refreshHook(true);
  renderTL(); renderInspector(); setHint(null);
  if (st.s.auto_text) autoText();
  if (!st.s.cam_detected && st.s.layout === 'split' && st.s.cam.every((v, i) => Math.abs(v - DEFAULT_CAM[i]) < 1e-6)) autoDetect(false);
}
$('#projTitle').addEventListener('input', (e) => {
  if (!st.s) return;
  pushUndo('Rename', 'text:title'); st.s.title = e.target.value; st.s.auto_text = false; save(); refreshInspector();
});
$('#projTitle').addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === 'Escape') e.target.blur(); });

// ================================================================ ② the bins ====
const BIN_TITLE = { clips: 'Clips', media: 'Media', audio: 'Audio', import: 'Import' };
let bin = localStorage.getItem('bin') || 'clips';
function openBin(b, unfold = true) {
  bin = b; localStorage.setItem('bin', b);
  if (unfold && document.body.classList.contains('rail-closed')) toggleRail();
  $$('.rail-tabs [data-bin]').forEach((x) => { const on = x.dataset.bin === b; x.classList.toggle('on', on); x.setAttribute('aria-selected', String(on)); });
  $$('.bin').forEach((s) => { s.hidden = s.dataset.bin !== b; });
  $('#binTitle').textContent = BIN_TITLE[b];
  $('#binSearch').value = ''; renderBins();
}
$$('.rail-tabs [data-bin]').forEach((b) => b.onclick = () => {
  if (b.dataset.bin === bin && !document.body.classList.contains('rail-closed')) return toggleRail();
  openBin(b.dataset.bin);
});
$$('[data-goto]').forEach((b) => b.onclick = () => openBin(b.dataset.goto));
function toggleRail() { const c = document.body.classList.toggle('rail-closed'); localStorage.setItem('railClosed', c ? '1' : '0'); $('#railCollapse').setAttribute('aria-label', c ? 'Show the bins' : 'Collapse the bins'); }
$('#railCollapse').onclick = toggleRail;
$('#binSearch').oninput = renderBins;
const matches = (name) => { const q = $('#binSearch').value.trim().toLowerCase(); return !q || name.toLowerCase().includes(q); };

function binItem({ thumb, name, meta, on, acts = [], onclick, drag, hint, cls = '' }) {
  const it = h('div', { class: `item ${cls}` + (on ? ' on' : ''), tabindex: 0, role: 'button', title: name, 'data-hint': hint, draggable: drag ? 'true' : null },
    thumb, h('div', { class: 'i-main' }, h('div', { class: 'i-name' }, name), h('div', { class: 'i-meta' }, meta)), h('div', { class: 'i-acts' }, acts));
  it.onclick = (e) => { if (!e.target.closest('.i-acts') && onclick) onclick(); };
  it.onkeydown = (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === it) { e.preventDefault(); onclick && onclick(); } };
  if (drag) it.addEventListener('dragstart', (e) => { e.dataTransfer.setData('application/x-media', JSON.stringify(drag)); e.dataTransfer.effectAllowed = 'copy'; });
  return it;
}
const stripThumb = (src, name) => h('div', { class: 'thumb strip', style: `background-image:url("/media/strip/${src}/${enc(name)}")` });
const addBtn = (f, what = 'Insert at the playhead') => h('button', { class: 'ib', 'aria-label': what, onclick: f, 'data-hint': `${what}. You can also drag it onto the timeline.` }, icon('plus'));
function confirmDel(f, label) {                     // two clicks: "Delete" then "Delete?" (files on disk can't be undone)
  const b = h('button', { class: 'ib danger-hover', 'aria-label': label, 'data-hint': `${label}. Click twice: this deletes the file and can't be undone.` }, icon('trash'));
  b.onclick = () => {
    if (b.armed) return f();
    b.armed = true; b.style.color = 'var(--danger)'; b.style.width = 'auto'; b.style.padding = '0 6px'; b.replaceChildren(icon('trash'), 'Delete?');
    setTimeout(() => { if (b.isConnected) { b.armed = false; b.removeAttribute('style'); b.replaceChildren(icon('trash')); } }, 3000);
  };
  return b;
}
let lastBinKey = '';
function renderBins(force = true) {
  const key = JSON.stringify([bin, st.videos.map((v) => [v.name, v.edited]), st.media, st.audio, st.name, listening, $('#binSearch').value]);
  if (!force && key === lastBinKey) return;
  lastBinKey = key;
  const counts = { clips: st.videos.length, media: st.media.length, audio: st.audio.length, import: 0 };
  $('#binCount').textContent = bin !== 'import' && counts[bin] ? counts[bin] : '';
  $('.bin-search').hidden = bin === 'import' || counts[bin] <= 8;
  // clips
  const cl = $('#clipList'); cl.replaceChildren();
  if (!st.videos.length) cl.append(h('div', { class: 'dropzone big' }, 'No clips yet.', btn('Get clips from Google Drive', () => openBin('import'), { cls: 'btn sm primary', ic: 'drive' })));
  for (const v of st.videos.filter((x) => matches(x.name))) {
    cl.append(binItem({ thumb: stripThumb('clips', v.name), name: v.name, on: v.name === st.name,
      meta: `${fmtShort(v.duration)} · ${v.mb} MB${v.edited ? ' · edited' : ''}`, onclick: () => openVideo(v.name),
      hint: v.name === st.name ? 'The clip you are editing' : 'Click to edit this clip. + puts it inside the current short instead.',
      drag: v.name !== st.name ? { name: v.name, kind: 'video', duration: v.duration, src: 'clips' } : null,
      acts: v.name !== st.name && st.s ? [addBtn(() => insertMedia({ name: v.name, kind: 'video', duration: v.duration, src: 'clips' }), 'Put it in this short at the playhead')] : [] }));
  }
  // media
  const ml = $('#mediaList'); ml.replaceChildren();
  $('#dropZone').classList.toggle('big', !st.media.length);
  for (const m of st.media.filter((x) => matches(x.name))) {
    const url = `/media/lib/media/${enc(m.name)}`, mm = { ...m, src: 'media' };
    ml.append(binItem({ thumb: m.kind === 'image' ? h('div', { class: 'thumb' }, h('img', { loading: 'lazy', src: url, alt: '' })) : stripThumb('media', m.name),
      name: m.name, meta: m.kind === 'image' ? 'Photo' : `Video · ${fmtShort(m.duration)}`, drag: mm, onclick: () => insertMedia(mm),
      hint: 'Click or press + to put it in at the playhead. Or drag it onto the timeline.',
      acts: [addBtn(() => insertMedia(mm)), confirmDel(async () => {
        const used = st.s && st.s.timeline.some((it) => it.src === 'media' && it.file === m.name);
        if (used) return flashStatus(`${m.name} is on this timeline: remove it from there first, or the short can't export.`);
        await api(`/api/media/${enc(m.name)}`, { method: 'DELETE' }); poll(true);
      }, 'Delete this file')] }));
  }
  // audio
  const al = $('#audioList'); al.replaceChildren();
  if (!st.audio.length) al.append(h('div', { class: 'empty' }, 'No sounds yet.'));
  for (const a of st.audio.filter((x) => matches(x.name))) {
    const on = listening === a.name;
    const lis = h('button', { class: 'ib', 'aria-label': on ? 'Stop listening' : 'Listen', onclick: () => {
      if (on) { listen.pause(); listening = null; } else { listen.src = `/media/audio/${enc(a.name)}`; listen.play(); listening = a.name; }
      renderBins();
    } }, icon(on ? 'pause' : 'play'));
    al.append(binItem({ cls: 'audio', thumb: lis, name: a.name, meta: fmtShort(a.duration), onclick: () => addOverlay(a.name),
      hint: 'Click or press + to add it to the short at the playhead. ▶ listens first.', acts: st.s ? [addBtn(() => addOverlay(a.name), 'Add at the playhead')] : [] }));
  }
}
const listen = new Audio(); let listening = null;
listen.addEventListener('ended', () => { listening = null; renderBins(); });

// uploads into the media library
function uploadFile(f) {
  return new Promise((resolve) => {
    const row = h('div', { class: 'dl' }, h('span', { class: 'dl-name' }, `Uploading ${f.name}`), h('div', { class: 'bar' }, h('i')));
    $('#uploadMsg').append(row);
    const x = new XMLHttpRequest();
    x.open('POST', `/api/media/upload?name=${enc(f.name)}`);
    x.upload.onprogress = (e) => { if (e.lengthComputable) row.querySelector('.bar i').style.width = `${e.loaded / e.total * 100}%`; };
    x.onload = async () => {
      let r = {}; try { r = JSON.parse(x.responseText); } catch { r = { error: x.statusText }; }
      if (r.error) { row.replaceWith(banner('err', `${f.name}: ${r.error}`)); resolve(null); return; }
      row.remove();
      await poll(true);
      const m = st.media.find((y) => y.name === r.name);
      resolve(m ? { ...m, src: 'media' } : { name: r.name, kind: r.kind, src: 'media', duration: 5 });
    };
    x.onerror = () => { row.replaceWith(banner('err', `${f.name}: upload failed`, [['Try again', () => uploadFile(f)]])); resolve(null); };
    x.send(f);
  });
}
async function uploadAll(files) { for (const f of files) await uploadFile(f); }
$('#uploadBtn').onclick = () => $('#uploadInput').click();
$('#uploadInput').onchange = (e) => { uploadAll([...e.target.files]); e.target.value = ''; };
const dz = $('#dropZone');
dz.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); dz.classList.add('over'); } });
dz.addEventListener('dragleave', () => dz.classList.remove('over'));
dz.addEventListener('drop', (e) => { e.preventDefault(); dz.classList.remove('over'); uploadAll([...e.dataTransfer.files]); });

// ---- import from Google Drive (clips or sounds) ----
let importKind = 'video';
const KIND = { video: { what: 'video(s)', head: 'Google Drive · clips' }, audio: { what: 'audio file(s)', head: 'Google Drive · music & sounds' } };
$$('#importSeg button').forEach((b) => b.onclick = () => {
  importKind = b.dataset.kind; $$('#importSeg button').forEach((x) => { x.classList.toggle('on', x === b); x.setAttribute('aria-checked', String(x === b)); });
});
$('#driveAll').onclick = async () => {
  const url = $('#driveUrl').value.trim(), k = KIND[importKind];
  if (!url) return setMsg($('#driveMsg'), 'warn', 'Paste a Google Drive link first.');
  setMsg($('#driveMsg'), 'info', 'Reading the link…');
  const r = await api('/api/drive/download', { method: 'POST', body: { url, kind: importKind } });
  if (r.error) return setMsg($('#driveMsg'), 'err', r.error, [['Try again', () => $('#driveAll').click()]]);
  setMsg($('#driveMsg'), 'ok', `Downloading ${r.queued} new ${k.what} in the background` + (r.skipped ? `, skipping ${r.skipped} you already have.` : '.'));
  poll(true);
};
$('#driveOpen').onclick = () => openDrive(importKind);
$('#driveUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#driveOpen').click(); });
async function openDrive(kind) {
  const k = KIND[kind], url = $('#driveUrl').value.trim();
  if (!url) return setMsg($('#driveMsg'), 'warn', 'Paste a Google Drive link first.');
  setMsg($('#driveMsg'), 'info', 'Opening…');
  const r = await api('/api/drive/open', { method: 'POST', body: { url, kind } });
  if (r.error && !r.kind) return setMsg($('#driveMsg'), 'err', r.error);
  setMsg($('#driveMsg'));
  if (r.kind === 'file') {
    const m = h('div');
    openSheet(k.head, h('iframe', { src: `https://drive.google.com/file/d/${r.id}/preview`, allow: 'autoplay; fullscreen' }),
      h('p', { class: 'hint' }, "If the player says you need access, the file isn't shared as 'Anyone with the link'."),
      h('div', { class: 'row' }, btn('Download this file', async () => {
        const res = await api('/api/drive/download', { method: 'POST', body: { files: [{ id: r.id, name: null }], kind } });
        setMsg(m, res.error ? 'err' : 'ok', res.error || 'Downloading in the background. Progress is in the status bar.'); poll(true);
      }, { cls: 'btn primary', ic: 'import' })), m);
    return;
  }
  if (r.error) return openSheet(k.head, banner('err', r.error, [['Try again', () => openDrive(kind)]]));
  if (!r.files.length) return openSheet(k.head, banner('info', `No ${k.what} found in this folder (or it isn't shared publicly).`));
  const go = h('button', { class: 'btn primary go' }), m = h('div');
  const grid = h('div', { class: 'pick-grid' + (kind === 'audio' ? ' audio' : '') });
  for (const f of r.files) {
    const cb = h('input', { type: 'checkbox' });
    const th = h('div', { class: 'tthumb', title: 'Play' },
      kind === 'audio' ? icon('music') : h('img', { loading: 'lazy', alt: '', src: `https://drive.google.com/thumbnail?id=${enc(f.id)}&sz=w320`, onerror: (e) => e.target.replaceWith(icon('film')) }),
      h('span', { class: 'play' }, icon('play')), f.have ? h('span', { class: 'badge' }, 'Downloaded') : null);
    th.onclick = () => playDrive(f, cb);
    const t = h('div', { class: 'tile' + (f.have ? ' have' : ''), title: f.name }, h('label', { class: 'tile-top' }, cb, h('span', { class: 'tile-name' }, f.name)), th);
    t.file = f; grid.append(t);
  }
  const boxes = () => [...grid.children].map((t) => [t, t.querySelector('input')]);
  const count = () => { let n = 0; for (const [t, b] of boxes()) { t.classList.toggle('on', b.checked); n += b.checked; } go.textContent = `Download ${n} selected`; go.disabled = !n; };
  grid.onchange = count;
  const selBtn = (label, f) => btn(label, () => { for (const [t, b] of boxes()) b.checked = f(t); count(); });
  go.onclick = async () => {
    const files = boxes().filter(([, b]) => b.checked).map(([t]) => t.file);
    const res = await api('/api/drive/download', { method: 'POST', body: { files, kind } });
    setMsg(m, res.error ? 'err' : 'ok', res.error || `Downloading ${res.queued} ${k.what} in the background. Progress is in the status bar.`); poll(true);
  };
  openSheet(`${k.head} · ${r.files.length} ${k.what}`, h('div', { class: 'pick-bar' }, selBtn('Select all', () => true), selBtn('Select new', (t) => !t.file.have), selBtn('Clear', () => false), go), m, grid);
  count();
}
function playDrive(f, cb) {                         // Google's own player, without downloading
  const back = $('#sheetBody').cloneNode(false); const kids = [...$('#sheetBody').childNodes], title = $('#sheetTitle').textContent;
  const pick = h('input', { type: 'checkbox' }); pick.checked = cb.checked;
  pick.onchange = () => { cb.checked = pick.checked; cb.dispatchEvent(new Event('change', { bubbles: true })); };
  $('#sheetBody').replaceChildren(h('div', { class: 'row' }, btn('Back to the list', () => { $('#sheetBody').replaceChildren(...kids); $('#sheetTitle').textContent = title; }, { ic: 'chev-left' }),
    h('label', { class: 'check' }, pick, 'Select'), h('span', { class: 'grow' })),
    h('iframe', { src: `https://drive.google.com/file/d/${enc(f.id)}/preview`, allow: 'autoplay; fullscreen', allowfullscreen: true }));
  $('#sheetTitle').textContent = f.name; void back;
}
function showDownloads(jobs) {
  const box = $('#downloads'); box.replaceChildren();
  const done = jobs.filter((j) => j.state === 'done').length;
  const active = jobs.filter((j) => j.state === 'queued' || j.state === 'downloading');
  const failed = jobs.filter((j) => j.state === 'failed');
  const speed = jobs.filter((j) => j.state === 'downloading').reduce((a, j) => a + j.speed, 0);
  const got = active.reduce((a, j) => a + j.got, 0), tot = active.reduce((a, j) => a + (j.total || 0), 0);
  job('dl', active.length ? `Downloading ${active.length} · ${(speed / 1e6).toFixed(1)} MB/s` : failed.length ? `${failed.length} download${failed.length > 1 ? 's' : ''} failed` : null,
    active.length && tot ? got / tot : undefined, failed.length && !active.length ? 'err' : null);
  if (!jobs.length) { box.append(h('p', { class: 'hint' }, 'Nothing downloading.')); return; }
  box.append(h('p', { class: 'hint num' }, `${done} done · ${active.length} left${failed.length ? ` · ${failed.length} failed` : ''}${active.length ? ` · ${(speed / 1e6).toFixed(1)} MB/s` : ''}`));
  for (const j of active) {
    const f = j.total ? j.got / j.total : 0;
    box.append(h('div', { class: 'dl' }, h('span', { class: 'dl-name' }, `${j.kind === 'audio' ? 'Sound: ' : ''}${j.name}`),
      h('span', { class: 'num' }, j.state === 'queued' ? 'Waiting…' : `${(j.got / 1e6).toFixed(0)} / ${(j.total / 1e6).toFixed(0)} MB`), h('div', { class: 'bar' }, h('i', { style: `width:${f * 100}%` }))));
  }
  for (const j of failed) box.append(banner('err', `${j.name}: ${j.err}`, [['Open the link in Drive', () => window.open($('#driveUrl').value || 'https://drive.google.com', '_blank', 'noopener')]]));
}

// ================================================================ audio overlays ====
// Each overlay: {id, file, start (time in the short), in (seconds into the sound), dur (null = to the end),
// volume, fade_in, fade_out}. The clip's own sound always plays too (orig_volume); mixed live with Web Audio.
const audioCtx = { ctx: null, videoGain: null, els: {} };
const ovLen = (ov) => ov.dur != null ? ov.dur : Math.max(0, (st.audioDur[ov.file] || 0) - (ov.in || 0));
function ensureAudio() {
  if (audioCtx.ctx) { if (audioCtx.ctx.state === 'suspended') audioCtx.ctx.resume(); return; }
  const ctx = new AudioContext();
  audioCtx.ctx = ctx; audioCtx.videoGain = ctx.createGain();
  ctx.createMediaElementSource(video).connect(audioCtx.videoGain).connect(ctx.destination);
  for (const o of Object.values(audioCtx.els)) { o.gain = ctx.createGain(); ctx.createMediaElementSource(o.el).connect(o.gain).connect(ctx.destination); }
}
function overlayEl(ov) {
  let o = audioCtx.els[ov.id];
  if (o && o.file === ov.file) return o;
  if (o) dropOverlayEl(ov.id);
  const el = new Audio(`/media/audio/${enc(ov.file)}`); el.preload = 'auto';
  o = { el, file: ov.file, gain: null };
  if (audioCtx.ctx) { o.gain = audioCtx.ctx.createGain(); audioCtx.ctx.createMediaElementSource(el).connect(o.gain).connect(audioCtx.ctx.destination); }
  audioCtx.els[ov.id] = o;
  return o;
}
function dropOverlayEl(id) { const o = audioCtx.els[id]; if (o) { o.el.pause(); o.el.removeAttribute('src'); o.el.load(); delete audioCtx.els[id]; } }
function dropAllOverlayEls() { for (const id of Object.keys(audioCtx.els)) dropOverlayEl(id); }
function fadeAt(ov, t) {
  const L = ovLen(ov), into = t - ov.start; let f = 1;
  if (ov.fade_in > 0) f = Math.min(f, into / ov.fade_in);
  if (ov.fade_out > 0) f = Math.min(f, (L - into) / ov.fade_out);
  return clamp(f, 0, 1);
}
function syncAudio() {
  if (!st.s) return;
  const t = play.T, playing = play.on;
  if (audioCtx.videoGain) audioCtx.videoGain.gain.value = st.s.orig_volume; else video.volume = clamp(st.s.orig_volume, 0, 1);
  const cur = locate(t);
  if (cur && cur.it.type === 'video') insEl.volume = clamp(cur.it.volume ?? 1, 0, 1);
  const live = new Set();
  for (const ov of st.s.overlays || []) {
    live.add(ov.id);
    const o = overlayEl(ov), L = ovLen(ov), local = t - ov.start + (ov.in || 0);
    const on = playing && t >= ov.start && t < ov.start + L;
    const vol = ov.volume * fadeAt(ov, t);
    if (o.gain) o.gain.gain.value = vol; else o.el.volume = clamp(vol, 0, 1);
    if (on) {
      if (o.el.paused) { o.el.currentTime = local; o.el.play().catch(() => {}); }
      else if (Math.abs(o.el.currentTime - local) > 0.25) o.el.currentTime = local;
    } else if (!o.el.paused) o.el.pause();
  }
  for (const id of Object.keys(audioCtx.els)) if (!live.has(id)) dropOverlayEl(id);
}
function overlaysChanged() { renderTL(); syncAudio(); save(); refreshInspector(); }
function addOverlay(file) {
  if (!st.s) return;
  pushUndo('Add sound');
  const ov = { id: uid(), file, start: +play.T.toFixed(2), in: 0, dur: null, volume: 1, fade_in: 0, fade_out: 0 };
  st.s.overlays = [...(st.s.overlays || []), ov];
  setSel('sound', [ov.id]); overlaysChanged();
  flashStatus(`Added ${file} at ${fmt(play.T)}`);
}

// ================================================================ ⑤ timeline UI ====
// Rows: ruler · Text (the hook) · Video (magnetic: pieces sit flush, in order) · Captions · Clip audio · one lane per sound.
const tl = { pps: 40, fit: true, snapOn: localStorage.getItem('snapOff') !== '1', magnet: localStorage.getItem('magnetOff') !== '1', clipboard: null, bigLane: null };
const tlDur = () => total() || 1;
const tx = (t) => t * tl.pps;
// times snap to 0.05 s (or to whole frames with snapping off); snapEdge also jumps to cuts + the playhead
const snap = (v) => tl.snapOn ? Math.round(v / 0.05) * 0.05 : Math.round(v * FPS) / FPS;
function snapEdge(t, skip = null) {
  if (!tl.snapOn) return snap(t);
  const cands = [0, play.T, total()];
  for (const r of seq()) cands.push(r.start, r.start + r.dur);
  for (const ov of st.s.overlays || []) if (ov.id !== skip) cands.push(ov.start, ov.start + ovLen(ov));
  let best = null;
  for (const c of cands) if (Math.abs(tx(c) - tx(t)) < 8 && (best == null || Math.abs(c - t) < Math.abs(best - t))) best = c;
  if (best != null) { showSnap(best); return best; }
  return snap(t);
}
function showSnap(t) {
  let el = $('#tlContent .snap-flash'); if (!el) { el = h('div', { class: 'snap-flash' }); $('#tlContent').append(el); }
  el.style.left = `${tx(t)}px`; el.hidden = false; clearTimeout(showSnap.t); showSnap.t = setTimeout(() => { el.hidden = true; }, 400);
}
function setSnap(on) {
  tl.snapOn = on; localStorage.setItem('snapOff', on ? '' : '1');
  $('#tlSnap').classList.toggle('on', on); $('#tlSnap').setAttribute('aria-pressed', String(on));
  flashStatus(on ? 'Snapping on: edges jump to cuts and the playhead' : 'Snapping off: edges move by single frames');
}
$('#tlSnap').onclick = () => setSnap(!tl.snapOn);
// Main track magnet (like CapCut's, key P). On: the video track has no gaps: deleting or trimming closes up,
// and turning it on closes any gaps. Off: nothing moves by itself: deleting or trimming leaves a black gap.
function setMagnet(on, quiet = false) {
  tl.magnet = on; localStorage.setItem('magnetOff', on ? '' : '1');
  const b = $('#tlMagnet'); b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on));
  b.setAttribute('aria-label', on ? 'Main track magnet: on' : 'Main track magnet: off');
  b.title = (on ? 'Turn off the main track magnet' : 'Turn on the main track magnet') + ' (P)';
  if (quiet || !st.s) return;
  const gaps = st.s.timeline.filter(isGap);
  if (on && gaps.length) {
    pushUndo(`Magnet on (closed ${gaps.length} gap${gaps.length > 1 ? 's' : ''})`);
    st.s.timeline = st.s.timeline.filter((x) => !isGap(x));
    sel.ids = sel.ids.filter((id) => st.s.timeline.some((x) => x.id === id)); if (!sel.ids.length && sel.kind === 'piece') sel.kind = null;
    timelineChanged(); renderInspector();
    return flashStatus(`Magnet on: closed ${gaps.length} gap${gaps.length > 1 ? 's' : ''}. Ctrl+Z puts them back.`);
  }
  flashStatus(on ? 'Magnet on: deleting or trimming closes the gap, so clips stay together'
                 : 'Magnet off: clips stay where they are. Deleting or trimming leaves a black gap you can see');
}
$('#tlMagnet').onclick = () => setMagnet(!tl.magnet);
setMagnet(tl.magnet, true);
setSnap(tl.snapOn); tempUntil = 0;

function timelineChanged(keepT = true) {
  renderTL(); seekT(keepT ? play.T : 0); save(); refreshInspector();
}

// ---- zoom ----
const PPS_MIN = 4, PPS_MAX = 400;
const zoomToSlider = (p) => Math.round(100 * Math.log(p / PPS_MIN) / Math.log(PPS_MAX / PPS_MIN));
const sliderToZoom = (v) => PPS_MIN * Math.pow(PPS_MAX / PPS_MIN, v / 100);
function setZoom(pps, anchorT = play.T) {
  const sc = $('#tlScroll'), before = tx(anchorT) - sc.scrollLeft;
  tl.pps = clamp(pps, PPS_MIN, PPS_MAX); $('#tlZoom').value = zoomToSlider(tl.pps);
  renderTL(); sc.scrollLeft = Math.max(0, tx(anchorT) - before); drawMinimap();
}
function fitZoom(render = true) {
  const w = $('#tlScroll').clientWidth - 24;
  tl.pps = clamp(w / tlDur(), PPS_MIN, PPS_MAX); $('#tlZoom').value = zoomToSlider(tl.pps);
  if (render) { renderTL(); $('#tlScroll').scrollLeft = 0; }
}
$('#tlZoom').oninput = (e) => { tl.fit = false; setZoom(sliderToZoom(+e.target.value)); };
$('#tlZoomIn').onclick = () => { tl.fit = false; setZoom(tl.pps * 1.5); };
$('#tlZoomOut').onclick = () => { tl.fit = false; setZoom(tl.pps / 1.5); };
$('#tlFit').onclick = () => { tl.fit = true; fitZoom(); };
$('#tlScroll').addEventListener('wheel', (e) => {
  if (!e.ctrlKey) return;
  e.preventDefault(); tl.fit = false;
  const r = $('#tlScroll').getBoundingClientRect(), t = ($('#tlScroll').scrollLeft + e.clientX - r.left) / tl.pps;
  setZoom(tl.pps * (e.deltaY < 0 ? 1.2 : 1 / 1.2), t);
}, { passive: false });
$('#tlScroll').addEventListener('scroll', drawMinimap);
new ResizeObserver(() => { if (tl.fit && st.s) fitZoom(); drawMinimap(); }).observe($('#tlScroll'));

// ---- waveforms (loudness from the server, 50 values a second) ----
const waves = {};
function wave(src, name) {
  const k = `${src}/${name}`;
  if (!waves[k]) { waves[k] = { loading: true }; fetch(`/media/wave/${src}/${enc(name)}`).then((r) => r.ok ? r.json() : null).then((j) => { waves[k] = j || { peaks: [], rate: 50 }; renderTL(); }).catch(() => { waves[k] = { peaks: [], rate: 50 }; }); }
  return waves[k].peaks ? waves[k] : null;
}
function waveCanvas(w, hgt, data, from, len, color) {
  const c = h('canvas', { class: 'wave' }), cw = Math.min(4096, Math.max(1, Math.round(w)));
  c.width = cw; c.height = hgt;
  if (!data || !data.peaks.length) return c;
  const x = c.getContext('2d'); x.fillStyle = color;
  const mid = hgt / 2;
  for (let i = 0; i < cw; i++) {
    const a = Math.floor((from + (i / cw) * len) * data.rate), b = Math.max(a + 1, Math.floor((from + ((i + 1) / cw) * len) * data.rate));
    let m = 0; for (let j = a; j < b && j < data.peaks.length; j++) if (data.peaks[j] > m) m = data.peaks[j];
    const hh = Math.max(1, (m / 255) * (hgt - 6));
    x.fillRect(i, mid - hh / 2, 1, hh);
  }
  return c;
}

// ---- drawing ----
function rulerStep() {
  for (const s of [1 / FPS, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300]) if (s * tl.pps >= 70) return s;
  return 600;
}
const isSel = (kind, id) => sel.kind === kind && sel.ids.includes(id);
const hl = (kind, id) => sel.kind === 'all' || isSel(kind, id);     // drawn as selected
function renderTL() {
  if (!st.s) return;
  const d = total(), width = Math.max(tx(d) + 160, $('#tlScroll').clientWidth);
  $('#tlContent').style.width = `${width}px`;
  // ruler
  const ruler = $('#tlRuler'); ruler.replaceChildren();
  const step = rulerStep(), end = width / tl.pps;
  for (let i = 0, t = 0; t <= end + 1e-6; i++, t = i * step) {
    ruler.append(h('span', { style: `left:${tx(t)}px` }, step < 1 ? fmt(t) : fmt(t).replace(/[.:]\d+$/, '')));
  }
  ruler.append(h('i', { class: 'tl-end', style: `left:${tx(d)}px` }));
  // text lane: the hook, in the parts of the short where it shows
  const tt = $('#tlText'); tt.replaceChildren();
  const hk = st.s.hook && st.s.hook.trim(), spans = hookSpans();
  if (!hk || !spans.length) {
    const hb = h('div', { class: 'blk text none', style: `left:0;width:${Math.max(40, tx(d))}px`,
      'data-hint': !hk ? 'No hook yet. Click to add one.' : 'The hook is cut out everywhere. Click to show it for the whole short again.' },
      h('span', { class: 'lbl' }, icon('text'), !hk ? 'Add a hook' : 'Hook hidden everywhere: click to show it again'));
    hb.onpointerdown = (e) => {
      e.stopPropagation();
      if (hk) { pushUndo('Show the hook'); st.s.hook_spans = null; save(); drawAll(); }
      setSel('hook', hk ? [ALL_ID] : []);
    };
    tt.append(hb);
  } else for (const sp of spans) {
    const end = sp.all ? d : Math.min(sp.end, Math.max(d, sp.end)), w = Math.max(6, tx(end - sp.start));
    const hb = h('div', { class: 'blk text' + (hl('hook', sp.id) ? ' sel' : ''), style: `left:${tx(sp.start)}px;width:${w}px`,
      title: `${st.s.hook}\n${fmt(sp.start)} → ${fmt(end)}`,
      'data-hint': 'The hook text. Select it, then S splits it, Del cuts that part out, Q/W cut left/right of the playhead. Drag its ends to trim it, or the middle to move it.' },
      w > 24 ? h('i', { class: 'edge l' }) : null, h('span', { class: 'lbl' }, icon('text'), `${st.s.hook} ${st.s.emoji || ''}`), w > 24 ? h('i', { class: 'edge r' }) : null);
    hb.addEventListener('pointerdown', (e) => startHookDrag(e, sp, e.target.classList.contains('l') ? 'left' : e.target.classList.contains('r') ? 'right' : 'move'));
    tt.append(hb);
  }
  // video track
  const vt = $('#tlVideo'); vt.replaceChildren();
  for (const r of seq()) vt.append(videoBlock(r));
  // captions: where the clip's captions land in the short
  const ct = $('#tlCaps'); ct.replaceChildren();
  if (st.s.show_caps) {
    for (const r of seq()) {
      if (r.it.type !== 'main') continue;
      for (const c of st.caps) {
        if (c.end <= r.it.in || c.start >= r.it.out) continue;
        const a = r.start + Math.max(c.start, r.it.in) - r.it.in, b = r.start + Math.min(c.end, r.it.out) - r.it.in;
        const low = c.low && c.low.length;
        const w = Math.max(2, tx(b - a) - 1);
        const el = h('div', { class: 'blk cap' + (low ? ' low' : '') + (hl('cap', c._id) ? ' sel' : ''), style: `left:${tx(a)}px;width:${w}px`,
          title: `${c.text}\n${fmt(a)} → ${fmt(b)}${low ? `\nCheck: ${c.low.join(', ')}` : ''}`,
          'data-hint': `Caption: “${c.text}”.${low ? ' Check the underlined words.' : ''} Click to edit it, drag its ends to change when it shows, Shift/Ctrl-click to pick several, Del removes them.` },
          w > 24 ? h('i', { class: 'edge l' }) : null, h('span', { class: 'lbl' }, c.text), w > 24 ? h('i', { class: 'edge r' }) : null);
        el.addEventListener('pointerdown', (e) => startCapDrag(e, c, a, e.target.classList.contains('l') ? 'left' : e.target.classList.contains('r') ? 'right' : 'move'));
        ct.append(el);
      }
    }
  } else ct.append(h('div', { class: 'tl-empty' }, h('span', {}, 'Captions are off')));
  // clip audio: the main clip's own sound under each of its pieces
  const ca = $('#tlClipAudio'); ca.replaceChildren();
  const cw = wave('clips', st.name);
  for (const r of seq()) {
    if (r.it.type === 'main') {
      const w = Math.max(4, tx(r.dur));
      const el = h('div', { class: 'blk clipaudio' + (st.s.orig_volume <= 0 ? ' muted' : ''), style: `left:${tx(r.start)}px;width:${w}px`, 'data-hint': `The clip's own sound (${Math.round(st.s.orig_volume * 100)}%). Click to select its piece.` },
        waveCanvas(w, 26, cw, r.it.in, r.dur, 'rgba(63,193,176,.9)'));
      el.onpointerdown = (e) => { e.stopPropagation(); selectClick(e, 'piece', r.it.id); };
      ca.append(el);
    } else if (r.it.type === 'video' && (r.it.volume ?? 1) > 0) {
      ca.append(h('div', { class: 'blk clipaudio muted', style: `left:${tx(r.start)}px;width:${Math.max(4, tx(r.dur))}px`, 'data-hint': 'This video’s own sound' }));
    }
  }
  // sound lanes
  const at = $('#tlAudio'); at.replaceChildren();
  const ovs = st.s.overlays || [];
  for (const ov of ovs) {
    const big = tl.bigLane === ov.id, lane = h('div', { class: 'tl-track tl-lane' + (big ? ' big' : '') });
    const L = ovLen(ov), w = Math.max(6, tx(L)), hgt = big ? 58 : 30;
    const blk = h('div', { class: 'blk sound' + (hl('sound', ov.id) ? ' sel' : ''), style: `left:${tx(ov.start)}px;width:${w}px`,
      title: `${ov.file}\n${fmt(ov.start)} → ${fmt(ov.start + L)} · ${Math.round(ov.volume * 100)}%`, 'data-hint': 'A sound: drag to move it, drag its ends to trim it, click to change its volume and fades.' },
      waveCanvas(w, hgt, wave('audio', ov.file), ov.in || 0, L, 'rgba(255,255,255,.55)'),
      h('i', { class: 'edge l' }), h('span', { class: 'lbl' }, icon('music'), `${ov.file} · ${Math.round(ov.volume * 100)}%`), h('i', { class: 'edge r' }));
    blk.addEventListener('pointerdown', (e) => startSoundDrag(e, ov, e.target.classList.contains('l') ? 'left' : e.target.classList.contains('r') ? 'right' : 'move'));
    lane.append(blk); at.append(lane);
  }
  if (!ovs.length) at.append(h('div', { class: 'tl-track tl-lane tl-empty' }, h('span', {}, 'Add music or sound effects from the Audio bin')));
  // row names
  const heads = $('#tlHeads');
  heads.replaceChildren(h('div', { class: 'h-ruler' }),
    h('div', { class: 'h-text' }, icon('text'), h('span', {}, 'Text')),
    h('div', { class: 'h-video' }, icon('film'), h('span', {}, 'Video')),
    h('div', { class: 'h-caps' }, icon('cc'), h('span', {}, 'Captions')),
    h('div', { class: 'h-clipaudio', title: "The clip's own sound" }, icon('volume'), h('span', {}, `Clip audio`)),
    ...(ovs.length ? ovs.map((ov) => { const d2 = h('div', { class: 'h-lane' + (isSel('sound', ov.id) ? ' on' : '') + (tl.bigLane === ov.id ? ' big' : ''), title: ov.file }, icon('music'), h('span', {}, ov.file)); d2.onclick = () => setSel('sound', [ov.id]); return d2; })
      : [h('div', { class: 'h-lane' }, icon('music'), h('span', {}, 'Sounds'))]));
  placeHead(); tlButtons(); drawMinimap(); showKeep();
}
function blockBg(it, el) {
  if (it.type === 'freeze') return;                     // striped (CSS): a held frame
  if (it.type === 'image') { el.style.backgroundImage = `url("${mediaUrl(it)}")`; el.style.backgroundSize = 'auto 100%'; return; }
  const src = it.type === 'main' ? 'clips' : (it.src || 'media'), file = it.type === 'main' ? st.name : it.file;
  el.style.backgroundImage = `url("/media/strip/${src}/${enc(file)}")`;
  el.style.backgroundSize = `${tx(fullLen(it))}px 100%`;
  el.style.backgroundPosition = `${-tx(it.in)}px 0`;
  el.style.backgroundRepeat = 'no-repeat';
}
function videoBlock(r) {
  if (r.it.type === 'gap') {                            // empty space: click it to select it, Delete closes it
    const it = r.it, el = h('div', { class: 'blk gap' + (hl('piece', it.id) ? ' sel' : ''), 'data-id': it.id, style: `left:${tx(r.start)}px;width:${Math.max(4, tx(r.dur))}px`,
      title: `Gap: ${r.dur.toFixed(2)} s of black`, 'data-hint': 'A gap: black in the short. Click it and press Delete to close it, or turn the magnet on to close every gap.' },
      h('span', { class: 'lbl' }, `Gap · ${r.dur.toFixed(1)} s`));
    el.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); if (play.on) playStop(); selectClick(e, 'piece', it.id); });
    return el;
  }
  const it = r.it, cls = it.type === 'main' ? 'clip' : it.type === 'freeze' ? `freeze ${freezeOfMain(it) ? 'of-clip' : 'of-video'}` : it.type;
  const name = pieceLabel(it), span = isStill(it) ? `${r.dur.toFixed(1)} s` : `${fmt(it.in)}–${fmt(it.out)}`;
  const el = h('div', { class: `blk ${cls}` + (hl('piece', it.id) ? ' sel' : ''), 'data-id': it.id, style: `left:${tx(r.start)}px;width:${Math.max(4, tx(r.dur))}px`,
    title: `${name}\n${fmt(r.start)} → ${fmt(r.start + r.dur)} in the short (${r.dur.toFixed(2)} s)`,
    'data-hint': `${KIND_NAME[it.type]}: drag to move it, drag an end to trim it (nothing is cut from the file). Shift/Ctrl-click to select several.` },
    h('i', { class: 'edge l' }), h('span', { class: 'lbl' }, icon(it.type === 'image' ? 'image' : it.type === 'freeze' ? 'freeze' : 'film'), `${name} · ${span}`), h('i', { class: 'edge r' }));
  blockBg(it, el);
  el.addEventListener('pointerdown', (e) => startPieceDrag(e, it, e.target.classList.contains('l') ? 'left' : e.target.classList.contains('r') ? 'right' : 'move'));
  return el;
}
function placeHead() { if (st.s) { $('#tlHead').style.left = `${tx(play.T)}px`; if (keepFrom != null) showKeep(); } }
function followHead() {
  const sc = $('#tlScroll'), x = tx(play.T);
  if (x < sc.scrollLeft || x > sc.scrollLeft + sc.clientWidth - 40) sc.scrollLeft = Math.max(0, x - 60);
}
function tlButtons() {
  const n = sel.ids.length, pieces = sel.kind === 'piece';
  const lastPiece = pieces && st.s && n >= st.s.timeline.length;
  const del = $('#tlDelete');
  del.disabled = !st.s || (!sel.kind || (sel.kind === 'hook' && (!st.s.hook || !n)) || (sel.kind === 'cap' && !n) || lastPiece || (sel.kind === 'all' && !locate(play.T)));
  del.title = !sel.kind ? 'Select something to delete' : lastPiece ? 'A short needs at least one piece' : '';
  del.setAttribute('aria-label', sel.kind === 'hook' ? 'Cut this part of the hook out' : sel.kind === 'all' ? 'Delete everything under the playhead' : 'Delete');
  editButtons();
  $('#tlSelInfo').textContent = !sel.kind ? '' : sel.kind === 'all' ? 'Everything selected: edits act on every track' : sel.kind === 'hook' ? (n > 1 ? `${n} hook parts selected` : 'Hook selected') : sel.kind === 'cap' ? (n > 1 ? `${n} captions selected` : n ? 'Caption selected' : 'Captions selected')
    : `${n} ${sel.kind === 'sound' ? 'sound' : 'piece'}${n > 1 ? 's' : ''} selected`;
}

// ---- minimap: the whole short; the box is the part the timeline shows ----
const mm = $('#minimap'), mx = mm.getContext('2d');
function drawMinimap() {
  if (!st.s) return;
  const dpr = devicePixelRatio || 1, w = mm.clientWidth, hgt = 20;
  if (mm.width !== Math.round(w * dpr)) { mm.width = Math.round(w * dpr); mm.height = hgt * dpr; }
  mx.setTransform(dpr, 0, 0, dpr, 0, 0); mx.clearRect(0, 0, w, hgt);
  const d = tlDur(), k = (w - 2) / d, X = (t) => 1 + t * k;
  for (const r of seq()) { if (isGap(r.it)) continue; mx.fillStyle = r.it.type === 'main' || freezeOfMain(r.it) ? '#5B8FE0' : '#8189F0'; mx.fillRect(X(r.start), 3, Math.max(1, r.dur * k - 1), 7); }
  mx.fillStyle = '#3FC1B0';
  (st.s.overlays || []).forEach((ov, i) => mx.fillRect(X(ov.start), 12 + (i % 2) * 3, Math.max(1, ovLen(ov) * k), 2));
  const sc = $('#tlScroll'), a = sc.scrollLeft / tl.pps, b = (sc.scrollLeft + sc.clientWidth) / tl.pps;
  if (b - a < d * 0.98) { mx.strokeStyle = '#ECEDEF'; mx.lineWidth = 1; mx.strokeRect(X(a) + 0.5, 0.5, Math.max(4, (b - a) * k) - 1, hgt - 1); mx.fillStyle = 'rgba(236,237,239,.08)'; mx.fillRect(X(a), 0, (b - a) * k, hgt); }
  mx.fillStyle = '#6CB0FF'; mx.fillRect(X(play.T) - 1, 0, 2, hgt);
}
mm.addEventListener('pointerdown', (e) => {
  if (!st.s) return;
  const r = mm.getBoundingClientRect(), d = tlDur(), toT = (cx) => clamp((cx - r.left - 1) / (r.width - 2) * d, 0, d);
  const sc = $('#tlScroll'), a = sc.scrollLeft / tl.pps, b = (sc.scrollLeft + sc.clientWidth) / tl.pps, t = toT(e.clientX);
  mm.setPointerCapture(e.pointerId);
  if (t >= a && t <= b && b - a < d * 0.98) {          // drag the box: pan
    const off = t - a;
    mm.onpointermove = (ev) => { sc.scrollLeft = Math.max(0, tx(toT(ev.clientX) - off)); };
  } else {                                             // elsewhere: jump there
    if (play.on) playStop(); seekT(t); sc.scrollLeft = Math.max(0, tx(t) - sc.clientWidth / 2);
    mm.onpointermove = (ev) => { seekT(toT(ev.clientX)); sc.scrollLeft = Math.max(0, tx(play.T) - sc.clientWidth / 2); };
  }
  mm.onpointerup = () => { mm.onpointermove = null; };
});

// ---- the playhead: click or drag on the ruler (or empty track space) ----
function timeAt(e) { const r = $('#tlContent').getBoundingClientRect(); return clamp((e.clientX - r.left) / tl.pps, 0, total()); }
function scrub(e) {
  e.preventDefault();
  if (play.on) playStop();
  seekT(timeAt(e));
  const mv = (ev) => seekT(timeAt(ev));
  const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
}
$('#tlRuler').addEventListener('pointerdown', scrub);
// empty track space: click = deselect + move the playhead; Pro: drag = marquee select
$('#tlContent').addEventListener('pointerdown', (e) => {
  const tr = e.target.closest('.tl-track');
  if (!tr || (e.target !== tr && !e.target.closest('.tl-empty'))) return;
  if (!isPro()) { setSel(null); scrub(e); return; }
  e.preventDefault();
  const box = $('#tlContent').getBoundingClientRect(), x0 = e.clientX - box.left, y0 = e.clientY - box.top, mq = $('#tlMarquee');
  let moved = false;
  const mv = (ev) => {
    const x1 = ev.clientX - box.left, y1 = ev.clientY - box.top;
    if (!moved && Math.hypot(x1 - x0, y1 - y0) < 4) return;
    moved = true; mq.hidden = false;
    Object.assign(mq.style, { left: `${Math.min(x0, x1)}px`, top: `${Math.min(y0, y1)}px`, width: `${Math.abs(x1 - x0)}px`, height: `${Math.abs(y1 - y0)}px` });
  };
  const up = (ev) => {
    window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); mq.hidden = true;
    if (!moved) { setSel(null); if (play.on) playStop(); seekT(timeAt(ev)); return; }
    const r = mq.getBoundingClientRect(), hit = (el) => { const b = el.getBoundingClientRect(); return b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom; };
    const pieces = $$('#tlVideo .blk').filter(hit).map((el) => el.dataset.id);
    const sounds = (st.s.overlays || []).filter((ov, i) => { const el = $$('#tlAudio .blk.sound')[i]; return el && hit(el); }).map((ov) => ov.id);
    if (pieces.length) setSel('piece', pieces); else if (sounds.length) setSel('sound', sounds); else setSel(null);
  };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
});

// ---- selection ----
function setSel(kind, ids = []) {
  sel.kind = kind || null; sel.ids = kind ? ids : [];
  if (kind === 'cap' || kind === 'hook') { /* the stage shows their handles */ }
  renderTL(); renderInspector(); drawStageUi(); setHint(null);
  if (kind && document.body.classList.contains('insp-closed') && innerWidth >= 1024) { /* leave it closed: the user chose that */ }
}
function selectClick(e, kind, id) {                  // Shift = range (pieces), Ctrl = add/remove
  if ((e.ctrlKey || e.metaKey) && sel.kind === kind) {
    const ids = sel.ids.includes(id) ? sel.ids.filter((x) => x !== id) : [...sel.ids, id];
    return setSel(ids.length ? kind : null, ids);
  }
  if (e.shiftKey && sel.kind === kind && kind === 'piece' && sel.ids.length) {
    const arr = st.s.timeline.map((x) => x.id), a = arr.indexOf(sel.ids[0]), b = arr.indexOf(id);
    return setSel(kind, arr.slice(Math.min(a, b), Math.max(a, b) + 1));
  }
  setSel(kind, [id]);
}

// ---- dragging pieces: move (reorder; several at once if selected) or trim one end ----
function startPieceDrag(e, it, mode) {
  e.preventDefault(); e.stopPropagation();
  if (play.on) playStop();
  if (e.shiftKey || e.ctrlKey || e.metaKey) return selectClick(e, 'piece', it.id);
  if (!isSel('piece', it.id)) setSel('piece', [it.id]);
  const x0 = e.clientX, o = { in: it.in, out: it.out, dur: it.dur }, full = fullLen(it);
  const group = mode === 'move' ? st.s.timeline.filter((x) => sel.ids.includes(x.id) && !isGap(x)) : [it];
  if (!group.length) return;
  const D = group.reduce((a, x) => a + itemDur(x), 0), start0 = seq().find((r) => r.it === group[0]).start;
  let moved = false, target = null, ng = null, g0 = 0, nbLocked = false;
  const head0 = play.T;                              // trimming previews the edge frame; the playhead comes back after
  const blks = () => group.map((g) => $(`#tlVideo .blk[data-id="${g.id}"]`)).filter(Boolean);
  const mv = (ev) => {
    const dx = ev.clientX - x0;
    if (!moved && Math.abs(dx) < 3) return;
    if (!moved) {
      moved = true; pushUndo(mode === 'move' ? (group.length > 1 ? `Move ${group.length} pieces` : 'Move piece') : mode === 'left' ? 'Trim start' : 'Trim end');
      if (mode !== 'move' && !tl.magnet) {               // magnet off: the trimmed-off part becomes (or grows) the gap beside it
        const arr = st.s.timeline, i = arr.indexOf(it), nb = arr[mode === 'left' ? i - 1 : i + 1];
        if (isGap(nb)) { ng = nb; g0 = nb.dur; }
        else if (mode === 'left' || nb) { ng = gapItem(0); arr.splice(mode === 'left' ? i : i + 1, 0, ng); g0 = 0; nbLocked = true; }
      }
    }
    const dt = dx / tl.pps;
    if (mode === 'move') {
      for (const b of blks()) { b.classList.add('dragging'); b.style.transform = `translateX(${dx}px)`; }
      const T = timeAt(ev);
      // with the magnet off the pieces leave a gap behind, and can be dropped into any empty space that fits them
      const list = tl.magnet ? st.s.timeline.filter((x) => !group.includes(x)) : tidyList(st.s.timeline.map((x) => group.includes(x) ? gapItem(itemDur(x)) : x));
      let t = 0; const others = list.map((x) => { const r = { it: x, start: t, dur: itemDur(x) }; t += r.dur; return r; });
      target = { idx: others.length, at: t, cut: null, list };
      if (!tl.magnet) {
        const Tn = Math.max(0, snapEdge(start0 + dt));
        const fit = others.find((r) => isGap(r.it) && Tn >= r.start - 1e-3 && Tn + D <= r.start + r.dur + 1e-3);
        if (fit || Tn >= t - 1e-3) {
          target = { list, fit: fit || null, at: Tn, off: fit ? clamp(Tn - fit.start, 0, fit.dur - D) : Tn - t };
          const m = $('#tlDrop'); m.hidden = false; m.style.left = `${tx(target.at)}px`;
          return;
        }
      }
      for (let i = 0; i < others.length; i++) {
        const r = others[i];
        if (T >= r.start + r.dur) continue;
        const k = snap(T - r.start), edge = Math.min(0.4, r.dur / 4);
        if (k < edge) target = { idx: i, at: r.start, cut: null };
        else if (k > r.dur - edge) target = { idx: i + 1, at: r.start + r.dur, cut: null };
        else target = { idx: i + 1, at: r.start + k, cut: isGap(r.it) ? null : { id: r.it.id, k }, gapCut: isGap(r.it) ? { id: r.it.id, k } : null };
        break;
      }
      target.list = list;
      const m = $('#tlDrop'); m.hidden = false; m.style.left = `${tx(target.at)}px`;
      return;
    }
    if (!tl.magnet) {                                  // d > 0 shortens the piece, d < 0 lengthens it (only into a gap)
      const len0 = isStill(it) ? o.dur : o.out - o.in;
      let d = snap(mode === 'left' ? dt : -dt);
      const maxGrow = !ng ? Infinity : nbLocked ? 0 : g0;   // only into an existing gap (or past the end)
      d = clamp(d, -Math.min(maxGrow, isStill(it) ? Infinity : mode === 'left' ? o.in : full - o.out), len0 - (isStill(it) ? 0.3 : 0.2));
      if (isStill(it)) it.dur = +(o.dur - d).toFixed(3); else if (mode === 'left') it.in = +(o.in + d).toFixed(3); else it.out = +(o.out - d).toFixed(3);
      if (ng) ng.dur = +Math.max(0, g0 + d).toFixed(3);
    } else if (isStill(it)) it.dur = snap(clamp(o.dur + (mode === 'right' ? dt : -dt), 0.3, 600));
    else if (mode === 'left') it.in = snap(clamp(o.in + dt, 0, o.out - 0.2));
    else it.out = snap(clamp(o.out + dt, o.in + 0.2, full));
    renderTL(); refreshInspector();
    seekT(seq().find((r) => r.it.id === it.id).start + (mode === 'right' ? itemDur(it) - 0.001 : 0));
  };
  const up = () => {
    window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up);
    $('#tlDrop').hidden = true;
    if (!moved) { if (mode === 'move') { if (sel.ids.length > 1) setSel('piece', [it.id]); seekT(Math.max(play.T, 0)); } return; }
    if (mode === 'move' && target) {
      const arr = st.s.timeline;
      arr.splice(0, arr.length, ...target.list);         // the track without the moved pieces (gaps left behind if the magnet is off)
      if (target.fit || target.off != null) {           // magnet off: dropped into empty space
        if (target.fit) { const i = arr.findIndex((x) => x.id === target.fit.it.id), g = arr[i]; arr.splice(i, 1, gapItem(target.off), ...group, gapItem(g.dur - target.off - D)); }
        else arr.push(gapItem(target.off), ...group);
        tidyGaps(); timelineChanged(); return;
      }
      let idx = target.idx;
      if (target.gapCut) {                               // dropped inside a gap too small for it: put it there, the rest moves right
        const i = arr.findIndex((x) => x.id === target.gapCut.id), g = arr[i];
        arr.splice(i, 1, gapItem(target.gapCut.k), gapItem(g.dur - target.gapCut.k)); idx = i + 1;
      }
      if (target.cut) {                                 // dropped inside a piece: cut it there first
        const i = arr.findIndex((x) => x.id === target.cut.id), p = arr[i], k = target.cut.k;
        const b = isStill(p) ? { ...p, id: uid(), dur: +(p.dur - k).toFixed(3) } : { ...p, id: uid(), in: +(p.in + k).toFixed(3) };
        if (isStill(p)) p.dur = +k.toFixed(3); else p.out = b.in;
        arr.splice(i + 1, 0, b); idx = i + 1;
      }
      arr.splice(idx, 0, ...group);
      tidyGaps(); timelineChanged();
      return;
    }
    tidyGaps(); play.T = Math.min(head0, total()); timelineChanged();
  };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
}

// ---- the hook's parts: move them, or drag their ends (they never push each other) ----
function startHookDrag(e, sp0, mode) {
  e.preventDefault(); e.stopPropagation();
  if (play.on) playStop();
  if (e.ctrlKey || e.metaKey || e.shiftKey) return selectClick({ ctrlKey: true }, 'hook', sp0.id);
  if (!isSel('hook', sp0.id)) setSel('hook', [sp0.id]);
  const x0 = e.clientX; let moved = false, sp = null, o = null, lo = 0, hi = 0;
  const mv = (ev) => {
    const dx = ev.clientX - x0;
    if (!moved && Math.abs(dx) < 3) return;
    if (!moved) {
      moved = true; pushUndo(mode === 'move' ? 'Move hook' : 'Trim hook');
      const list = ownSpans(); sp = sp0.all ? list[0] : list.find((x) => x.id === sp0.id); o = { ...sp };
      const others = list.filter((x) => x !== sp);
      lo = Math.max(0, ...others.filter((x) => x.end <= o.start + 1e-3).map((x) => x.end));
      hi = Math.min(Math.max(total(), o.end), ...others.filter((x) => x.start >= o.end - 1e-3).map((x) => x.start));
    }
    const dt = dx / tl.pps, len = o.end - o.start;
    if (mode === 'move') { const st0 = clamp(snapEdge(o.start + dt), lo, hi - len); sp.start = +st0.toFixed(3); sp.end = +(st0 + len).toFixed(3); }
    else if (mode === 'left') sp.start = +clamp(snapEdge(o.start + dt), lo, o.end - 0.2).toFixed(3);
    else sp.end = +clamp(snapEdge(o.end + dt), o.start + 0.2, hi).toFixed(3);
    renderTL(); drawAll();
  };
  const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); if (moved) { save(); refreshInspector(); } };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
}
// ---- captions: move a line, or drag its ends (times are in the clip, so it stays with its words) ----
function startCapDrag(e, c, a0, mode) {
  e.preventDefault(); e.stopPropagation();
  if (play.on) playStop();
  if (e.ctrlKey || e.metaKey) return selectClick({ ctrlKey: true }, 'cap', c._id);
  if (e.shiftKey && sel.kind === 'cap' && sel.ids.length) {           // Shift: every line between the selected one and this
    const order = st.caps.map((x) => x._id), i = order.indexOf(sel.ids[0]), j = order.indexOf(c._id);
    return setSel('cap', order.slice(Math.min(i, j), Math.max(i, j) + 1));
  }
  if (!isSel('cap', c._id) || sel.ids.length > 1) setSel('cap', [c._id]);
  const x0 = e.clientX, o = { start: c.start, end: c.end }, maxT = (st.info && st.info.duration) || o.end + 60;
  let moved = false;
  const mv = (ev) => {
    const dx = ev.clientX - x0;
    if (!moved && Math.abs(dx) < 3) return;
    if (!moved) { moved = true; pushUndo(mode === 'move' ? 'Move caption' : 'Trim caption'); }
    const dt = snap(dx / tl.pps), len = o.end - o.start;
    if (mode === 'move') { const s0 = clamp(o.start + dt, 0, maxT - len); c.start = +s0.toFixed(2); c.end = +(s0 + len).toFixed(2); }
    else if (mode === 'left') c.start = +clamp(o.start + dt, 0, o.end - 0.1).toFixed(2);
    else c.end = +clamp(o.end + dt, o.start + 0.1, maxT).toFixed(2);
    renderTL(); drawAll(); refreshInspector();
  };
  const up = () => {
    window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up);
    if (moved) capsEdited(); else seekT(a0 + 0.01);
  };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
}

// ---- "Select all": the edits act on every track at the playhead ----
function sliceItem(it, k0, k1, newId) {               // part [k0, k1] (seconds into the piece) of a video-track item
  const x = { ...it, id: newId ? uid() : it.id };
  if (isStill(x)) x.dur = +(k1 - k0).toFixed(3); else { x.in = +(it.in + k0).toFixed(3); x.out = +(it.in + k1).toFixed(3); }
  return x;
}
// Remove the stretch [a, b] of the short from every track as one step. Magnet on: everything after moves
// left together (all tracks stay in sync). Off: nothing moves; the video gets a gap there.
function cutRangeAll(a, b, label) {
  if (b - a < 0.02) return false;
  const len = b - a, ripple = tl.magnet;
  const out = [];
  for (const r of seq()) {
    const s0 = r.start, e0 = r.start + r.dur;
    if (e0 <= a + 1e-6 || s0 >= b - 1e-6) { out.push(r.it); continue; }
    if (s0 < a - 0.02) out.push(sliceItem(r.it, 0, a - s0, false));
    if (!ripple) out.push(gapItem(Math.min(b, e0) - Math.max(a, s0)));
    if (e0 > b + 0.02) out.push(sliceItem(r.it, b - s0, e0 - s0, s0 < a - 0.02));
  }
  if (!out.some((x) => !isGap(x))) { flashStatus('A short needs at least one piece'); return false; }
  pushUndo(label);
  // the hook's parts (worked out before the video changes length)
  const spans0 = st.s.hook_spans == null ? (ripple ? null : [{ id: uid(), start: 0, end: total() }]) : st.s.hook_spans;
  if (spans0) st.s.hook_spans = spans0.flatMap((sp) => {
    if (sp.end <= a || sp.start >= b) return [ripple && sp.start >= b ? { ...sp, start: +(sp.start - len).toFixed(3), end: +(sp.end - len).toFixed(3) } : sp];
    const res = [];
    if (sp.start < a - 0.02) res.push({ ...sp, end: +a.toFixed(3) });
    if (sp.end > b + 0.02) res.push({ id: res.length ? uid() : sp.id, start: +(ripple ? a : b).toFixed(3), end: +(sp.end - (ripple ? len : 0)).toFixed(3) });
    return res;
  });
  // sounds
  st.s.overlays = (st.s.overlays || []).flatMap((ov) => {
    const L = ovLen(ov), s0 = ov.start, e0 = s0 + L;
    if (e0 <= a || s0 >= b) return [ripple && s0 >= b ? { ...ov, start: +(s0 - len).toFixed(3) } : ov];
    const res = [];
    if (s0 < a - 0.02) res.push({ ...ov, dur: +(a - s0).toFixed(3), fade_out: 0 });
    if (e0 > b + 0.02) res.push({ ...ov, id: res.length ? uid() : ov.id, start: +(ripple ? a : b).toFixed(3), in: +((ov.in || 0) + b - s0).toFixed(3), dur: +(e0 - b).toFixed(3), fade_in: 0 });
    if (!res.length) dropOverlayEl(ov.id);
    return res;
  });
  st.s.timeline = tidyList(out);                       // captions follow their clip pieces by themselves
  renderTL(); renderInspector(); syncAudio(); save();
  return true;
}
function splitAll() {
  const T = play.T, loc = locate(T);
  pushUndo('Split everything');
  let n = 0, capSplit = false;
  if (loc && !isGap(loc.it) && loc.local >= 0.1 && loc.local <= loc.dur - 0.1) {      // the video
    const it = loc.it, k = +loc.local.toFixed(3), b = isStill(it) ? { ...it, id: uid(), dur: +(it.dur - k).toFixed(3) } : { ...it, id: uid(), in: +(it.in + k).toFixed(3) };
    if (isStill(it)) it.dur = k; else it.out = b.in;
    st.s.timeline.splice(st.s.timeline.indexOf(it) + 1, 0, b); n++;
  }
  const sp0 = st.s.hook && spanAt(T);                   // the hook
  if (sp0 && T > sp0.start + 0.1 && T < Math.min(sp0.end, total()) - 0.1) {
    const list = ownSpans(), sp = sp0.all ? list[0] : list.find((x) => x.id === sp0.id);
    const b = { id: uid(), start: +T.toFixed(3), end: sp.end }; sp.end = b.start; list.splice(list.indexOf(sp) + 1, 0, b); n++;
  }
  for (const ov of [...(st.s.overlays || [])]) {        // sounds
    const k = T - ov.start, L = ovLen(ov);
    if (k < 0.1 || k > L - 0.1) continue;
    const b = { ...ov, id: uid(), start: +T.toFixed(3), in: +((ov.in || 0) + k).toFixed(3), dur: +(L - k).toFixed(3), fade_in: 0 };
    ov.dur = +k.toFixed(3); ov.fade_out = 0;
    st.s.overlays.splice(st.s.overlays.indexOf(ov) + 1, 0, b); n++;
  }
  if (loc && loc.it.type === 'main' && st.s.show_caps) {   // the caption line
    const t = loc.it.in + loc.local, c = st.caps.find((x) => x.start + 0.05 < t && t < x.end - 0.05), words = c ? c.text.split(/\s+/) : [];
    if (c && words.length >= 2) {
      const m = clamp(Math.round(words.length * (t - c.start) / (c.end - c.start)), 1, words.length - 1);
      st.caps.push({ start: +t.toFixed(2), end: c.end, text: words.slice(m).join(' '), _id: uid(), low: c.low || [] });
      c.end = +t.toFixed(2); c.text = words.slice(0, m).join(' '); st.caps.sort((x, y) => x.start - y.start);
      n++; capSplit = true;
    }
  }
  if (!n) { hist.undo.pop(); undoButtons(); return flashStatus('Nothing under the playhead to split'); }
  renderTL(); drawAll(); save(); if (capSplit) saveCaps(); syncAudio();
  flashStatus(`Split ${n} item${n > 1 ? 's' : ''} at ${fmt(T)}. Ctrl+Z undoes it.`);
}
function toggleAll() { setSel(sel.kind === 'all' ? null : 'all'); if (sel.kind === 'all') flashStatus('Everything selected: split, delete left / right and delete now act on every track at the playhead. Esc to stop.'); }

// ---- split / delete / insert / copy-paste ----
function splitAtHead() {
  if (sel.kind === 'all') return splitAll();
  if (sel.kind === 'hook' && sel.ids.length === 1) {
    const sp0 = selSpans()[0], T = play.T;
    if (!sp0 || T < sp0.start + 0.1 || T > Math.min(sp0.end, total()) - 0.1) return flashStatus('Move the playhead over the selected hook to split it');
    pushUndo('Split hook');
    const list = ownSpans(), sp = sp0.all ? list[0] : list.find((x) => x.id === sp0.id);
    const b = { id: uid(), start: +T.toFixed(3), end: sp.end }; sp.end = b.start;
    list.splice(list.indexOf(sp) + 1, 0, b);
    setSel('hook', [b.id]); save(); return;
  }
  if (sel.kind === 'sound' && sel.ids.length === 1) {
    const ov = st.s.overlays.find((o) => o.id === sel.ids[0]), k = play.T - ov.start, L = ovLen(ov);
    if (k < 0.1 || k > L - 0.1) return flashStatus('Move the playhead inside the sound to split it');
    pushUndo('Split sound');
    const b = { ...ov, id: uid(), start: +play.T.toFixed(3), in: +((ov.in || 0) + k).toFixed(3), dur: +(L - k).toFixed(3), fade_in: 0 };
    ov.dur = +k.toFixed(3); ov.fade_out = 0;
    st.s.overlays.splice(st.s.overlays.indexOf(ov) + 1, 0, b);
    setSel('sound', [b.id]); overlaysChanged(); return;
  }
  if (sel.kind === 'cap' && sel.ids.length === 1) {
    const c = capById(sel.ids[0]), t = video.currentTime, words = c ? c.text.split(/\s+/) : [];
    if (!c || t <= c.start + 0.05 || t >= c.end - 0.05 || words.length < 2) return flashStatus('Put the playhead inside a caption line with at least two words to split it');
    pushUndo('Split caption');
    const n = clamp(Math.round(words.length * (t - c.start) / (c.end - c.start)), 1, words.length - 1);
    const b = { start: +t.toFixed(2), end: c.end, text: words.slice(n).join(' '), _id: uid(), low: c.low || [] };
    c.end = +t.toFixed(2); c.text = words.slice(0, n).join(' ');
    st.caps.push(b); capsEdited(); setSel('cap', [b._id]); return;
  }
  const t = trimTarget();
  if (!t || !t.loc || t.multi || isGap(t.loc.it) || t.k < 0.1 || t.k > t.len - 0.1) return flashStatus(splitWhyNot(t));
  const loc = t.loc, it = loc.it, k = +t.k.toFixed(3);
  pushUndo(it.type === 'main' ? 'Split clip' : `Split ${KIND_NAME[it.type].toLowerCase()}`);
  let b;
  if (isStill(it)) { b = { ...it, id: uid(), dur: +(it.dur - k).toFixed(3) }; it.dur = +k.toFixed(3); }
  else { b = { ...it, id: uid(), in: +(it.in + k).toFixed(3) }; it.out = b.in; }
  const arr = st.s.timeline; arr.splice(arr.indexOf(it) + 1, 0, b);
  sel.kind = 'piece'; sel.ids = [b.id]; timelineChanged(); renderInspector();
}
const splitWhyNot = (t) => !t ? 'Nothing to split' : t.multi ? 'Select just one piece to split it'
  : t.loc && isGap(t.loc.it) ? 'That is an empty gap: there is nothing to split' : `Move the playhead over ${t.what} to split it`;
// what "delete left / right" works on: the selected sound if the playhead is inside it, else the piece under the playhead
// What delete left / right (Q / W) cut, the way CapCut does it: the selected item, only while the
// playhead is over it; with nothing selected, the piece of the video track under the playhead.
// The video track closes the gap; sounds and captions are just trimmed (nothing else moves).
function trimTarget() {
  if (!st.s) return null;
  const loc = locate(play.T);
  if (sel.kind === 'all') return loc ? { all: true, loc, k: loc.local, len: loc.dur, what: 'the video piece (and everything on it)' } : null;
  if (sel.kind === 'sound' && sel.ids.length === 1) {
    const ov = st.s.overlays.find((o) => o.id === sel.ids[0]);
    if (ov) return { sound: ov, k: play.T - ov.start, len: ovLen(ov), what: 'the selected sound' };
  }
  if (sel.kind === 'hook' && sel.ids.length === 1) {
    const sp = selSpans()[0];
    if (sp) return { hook: sp, k: play.T - sp.start, len: Math.min(sp.end, total()) - sp.start, what: 'the selected hook' };
  }
  if ((sel.kind === 'hook' || sel.kind === 'cap' || sel.kind === 'sound') && sel.ids.length > 1) return { multi: true, k: 0, len: 0, what: 'one item' };
  if (sel.kind === 'cap' && sel.ids.length === 1) {
    const c = capById(sel.ids[0]);
    if (c && loc) {
      const t = loc.it.type === 'main' ? loc.it.in + loc.local : -1;   // the playhead's moment in the clip
      return { cap: c, t, k: t - c.start, len: c.end - c.start, what: 'the selected caption' };
    }
  }
  if (sel.kind === 'piece' && sel.ids.length === 1) {
    const r = seq().find((x) => x.it.id === sel.ids[0]);
    if (r) return { loc: { ...r, local: play.T - r.start }, k: play.T - r.start, len: r.dur, what: 'the selected piece' };
  }
  if (sel.kind === 'piece' && sel.ids.length > 1) return { multi: true, k: 0, len: 0, what: 'one piece' };
  if (!loc) return null;
  return { loc, k: loc.local, len: loc.dur, what: 'a piece' };
}
const canTrim = (t) => !!t && !t.multi && !(t.loc && isGap(t.loc.it)) && t.k > 0.05 && t.k < t.len - 0.05;
const trimWhyNot = (t, left) => !t ? 'Nothing to delete' : t.multi ? 'Select just one piece to delete left or right of the playhead'
  : t.loc && isGap(t.loc.it) ? 'The playhead is over an empty gap' : `Move the playhead over ${t.what}: there's nothing ${left ? 'before' : 'after'} it to delete`;
function deleteSide(left) {
  const t = trimTarget();
  if (!canTrim(t)) return flashStatus(trimWhyNot(t, left));
  const k = t.k;
  if (t.all) {                                         // every track: cut that stretch of time
    const T = play.T, a = left ? t.loc.start : T, b = left ? T : t.loc.start + t.loc.dur;
    if (!cutRangeAll(a, b, left ? 'Delete left (everything)' : 'Delete right (everything)')) return;
    seekT(tl.magnet && left ? a : T);
    return flashStatus(`Deleted ${fmt(a)} → ${fmt(b)} from every track${tl.magnet ? '; everything after moved left together' : ', leaving a gap (magnet is off)'}. Ctrl+Z brings it back.`);
  }
  pushUndo(left ? 'Delete left' : 'Delete right');
  if (t.hook) {
    const list = ownSpans(), sp = t.hook.all ? list[0] : list.find((x) => x.id === t.hook.id);
    if (left) sp.start = +play.T.toFixed(3); else sp.end = +play.T.toFixed(3);
    renderTL(); drawAll(); save(); refreshInspector();
    flashStatus(`Cut the hook ${left ? 'before' : 'after'} the playhead. Ctrl+Z brings it back.`);
    return;
  }
  if (t.cap) {
    if (left) t.cap.start = +t.t.toFixed(2); else t.cap.end = +t.t.toFixed(2);
    capsEdited(); refreshInspector();
    flashStatus(`Deleted the ${left ? 'start' : 'end'} of the caption. Ctrl+Z brings it back.`);
    return;
  }
  if (t.sound) {
    const ov = t.sound;
    if (left) { ov.start = +(ov.start + k).toFixed(3); ov.in = +((ov.in || 0) + k).toFixed(3); ov.dur = +(t.len - k).toFixed(3); ov.fade_in = 0; }
    else { ov.dur = +k.toFixed(3); ov.fade_out = 0; }
    overlaysChanged();
    flashStatus(`Deleted the ${left ? 'start' : 'end'} of the sound. Ctrl+Z brings it back.`);
    return;
  }
  const { loc } = t, it = loc.it, arr = st.s.timeline, i = arr.indexOf(it), len = t.len;
  if (isStill(it)) it.dur = +(left ? it.dur - k : k).toFixed(3);
  else if (left) it.in = +(it.in + k).toFixed(3);
  else it.out = +(it.in + k).toFixed(3);
  if (!tl.magnet) arr.splice(left ? i : i + 1, 0, gapItem(left ? k : len - k));   // magnet off: nothing moves, a gap is left
  tidyGaps();
  sel.kind = 'piece'; sel.ids = [it.id];
  renderTL(); renderInspector(); save();
  // magnet on: the rest slides left to meet it, so the playhead goes to the new cut (as in CapCut); off: it stays put
  seekT(tl.magnet && left ? loc.start : play.T);
  flashStatus(`Deleted ${left ? 'before' : 'after'} the playhead${tl.magnet ? ' and closed the gap' : ', leaving a gap (magnet is off)'}. Ctrl+Z brings it back.`);
}
// ---- Start / Stop: keep only the part between them ----
// Start marks where the part you want begins (the playhead); Stop marks its end and removes
// everything before Start and after Stop, from every track, as one undo step.
let keepFrom = null;
function markStart() {
  if (!st.s) return;
  keepFrom = +play.T.toFixed(3);
  showKeep();
  flashStatus(`Start set at ${fmt(keepFrom)}. Move the playhead to where the part ends and press Stop (O). Esc cancels.`);
}
function cancelKeep() { if (keepFrom == null) return false; keepFrom = null; showKeep(); flashStatus('Start/Stop cancelled'); return true; }
function showKeep() {
  const k = $('#tlKeep'), on = keepFrom != null && !!st.s;
  $('#tlStart').classList.toggle('armed', on);
  $('#tlStart').querySelector('span').textContent = on ? `Start ${fmt(keepFrom)}` : 'Start';
  $('#tlStop').classList.toggle('ready', on); $('#tlStop').disabled = !on;
  $('#tlStop').title = on ? '' : 'Press Start first, at the beginning of the part you want to keep';
  k.hidden = !on; if (!on) return;
  const a = Math.min(keepFrom, play.T), b = Math.max(keepFrom, play.T);
  k.style.left = `${tx(a)}px`; k.style.width = `${Math.max(2, tx(b - a))}px`;
  k.dataset.label = `Keep ${fmt(a)} → ${fmt(b)} (${(b - a).toFixed(1)} s)`;
}
function markStop() {
  if (!st.s) return;
  if (keepFrom == null) return flashStatus('Press Start first, at the beginning of the part you want to keep');
  const a = Math.min(keepFrom, play.T), b = Math.max(keepFrom, play.T);
  if (b - a < 0.1) return flashStatus('Stop is at the same place as Start: move the playhead to where the part ends first');
  if (play.on) playStop();
  pushUndo('Keep only the marked part');
  // the video track: keep the overlap of each piece with [a, b]
  const keep = [];
  for (const r of seq()) {
    const s0 = Math.max(a, r.start), e0 = Math.min(b, r.start + r.dur);
    if (e0 - s0 < 0.04) continue;
    const it = { ...r.it }, k0 = s0 - r.start, k1 = e0 - r.start;
    if (isStill(it)) it.dur = +(k1 - k0).toFixed(3);
    else { it.in = +(r.it.in + k0).toFixed(3); it.out = +(r.it.in + k1).toFixed(3); }
    keep.push(it);
  }
  const shift = tl.magnet ? a : 0;
  if (st.s.hook_spans != null) st.s.hook_spans = st.s.hook_spans.flatMap((sp) => {
    const s0 = Math.max(a, sp.start), e0 = Math.min(b, sp.end);
    return e0 - s0 < 0.04 ? [] : [{ ...sp, start: +(s0 - shift).toFixed(3), end: +(e0 - shift).toFixed(3) }];
  });
  st.s.timeline = tidyList(tl.magnet ? keep.filter((x) => !isGap(x)) : [gapItem(a), ...keep]);
  // sounds: keep their part inside [a, b] (moved with the video if the magnet is on)
  st.s.overlays = (st.s.overlays || []).flatMap((ov) => {
    const s0 = Math.max(a, ov.start), e0 = Math.min(b, ov.start + ovLen(ov));
    if (e0 - s0 < 0.04) { dropOverlayEl(ov.id); return []; }
    return [{ ...ov, in: +((ov.in || 0) + s0 - ov.start).toFixed(3), start: +(s0 - shift).toFixed(3), dur: +(e0 - s0).toFixed(3),
              fade_in: s0 > ov.start ? 0 : ov.fade_in, fade_out: e0 < ov.start + ovLen(ov) ? 0 : ov.fade_out }];
  });
  keepFrom = null; sel.kind = null; sel.ids = [];
  renderTL(); renderInspector(); showKeep(); save(); seekT(b - shift);   // the zoom and scroll stay as they were
  flashStatus(`Kept ${fmt(a)} → ${fmt(b)} (${(b - a).toFixed(1)} s) and removed the rest` + (tl.magnet ? ', so it now starts at 0:00.' : a > 0.05 ? '. The magnet is off, so it stays where it was, after a black gap: click the gap and press Delete to close it.' : '.') + ' Ctrl+Z brings it back.');
}
$('#tlStart').onclick = markStart;
$('#tlStop').onclick = markStop;

function freezeFrame() {
  const loc = st.s && locate(play.T); if (!loc) return;
  const it = loc.it;
  if (isGap(it)) return flashStatus('The playhead is over an empty gap: there is no picture to freeze');
  if (it.type === 'image') return flashStatus('A photo is already still: drag its edge to show it for longer');
  if (play.on) playStop();
  const T = Math.min(play.T, total() - 0.001), local = clamp(T - loc.start, 0, loc.dur);
  const fz = it.type === 'freeze' ? { ...it, id: uid(), dur: 3 }
    : it.type === 'main' ? { id: uid(), type: 'freeze', of: 'main', at: +(it.in + local).toFixed(3), dur: 3 }
    : { id: uid(), type: 'freeze', of: 'video', src: it.src || 'media', file: it.file, at: +(it.in + local).toFixed(3), dur: 3, fit: it.fit || 'fit' };
  pushUndo('Freeze frame');
  insertItems([fz], T);
  flashStatus(`Froze the picture at ${fmt(T)} for 3 s. Drag its right edge (or use the inspector) to change how long.`);
}
function editButtons() {                              // grey out what can't act at the playhead right now
  if (!st.s) return;
  const t = trimTarget(), ok = canTrim(t);
  for (const [id, side] of [['#tlDelLeft', 'before'], ['#tlDelRight', 'after']]) {
    const b = $(id); b.disabled = !ok; b.title = ok ? `${b.getAttribute('aria-label')} ${t.what.replace(/^(a|the) /, 'of the ')} (${b.dataset.key})` : trimWhyNot(t, side === 'before');
  }
  const sp = $('#tlSplit'), sok = ok && t.k >= 0.1 && t.k <= t.len - 0.1;
  sp.disabled = !sok; sp.title = sok ? `Split ${t.what.replace(/^(a|the) /, 'the ')} at the playhead (S or Ctrl+B)` : splitWhyNot(t);
  const loc = locate(play.T), f = $('#tlFreeze'), still = loc && (loc.it.type === 'image' || isGap(loc.it));
  f.disabled = !loc || still; f.title = !still ? '' : isGap(loc.it) ? 'The playhead is over an empty gap' : 'A photo is already still';
}
function deleteSelected() {
  if (!st.s || !sel.kind) return;
  if (sel.kind === 'all') {                            // the video piece under the playhead and everything on top of it
    const loc = locate(play.T); if (!loc) return;
    const a = loc.start, b = loc.start + loc.dur;
    if (!cutRangeAll(a, b, 'Delete everything under the playhead')) return;
    seekT(tl.magnet ? a : play.T);
    return flashStatus(`Deleted ${fmt(a)} → ${fmt(b)} from every track${tl.magnet ? '; everything after moved left together' : ', leaving a gap (magnet is off)'}. Ctrl+Z brings it back.`);
  }
  if (sel.kind === 'hook') {                          // cut the selected part(s) of the hook out (the text itself stays)
    if (!sel.ids.length || !st.s.hook) return;
    pushUndo(sel.ids.length > 1 ? `Cut out ${sel.ids.length} hook parts` : 'Cut out hook part');
    const list = ownSpans(); st.s.hook_spans = list.filter((x) => !sel.ids.includes(x.id));
    setSel(null); save(); drawAll();
    flashStatus(st.s.hook_spans.length ? 'Cut that part of the hook out. Ctrl+Z brings it back.' : 'The hook is now hidden everywhere (its text is kept). Click the Text lane to show it again.');
    return;
  }
  if (sel.kind === 'cap') {
    if (!sel.ids.length) return;
    pushUndo(sel.ids.length > 1 ? `Delete ${sel.ids.length} captions` : 'Delete caption'); st.caps = st.caps.filter((c) => !sel.ids.includes(c._id)); setSel(null); capsEdited(); return;
  }
  if (sel.kind === 'sound') {
    pushUndo(sel.ids.length > 1 ? `Delete ${sel.ids.length} sounds` : 'Delete sound');
    st.s.overlays = st.s.overlays.filter((o) => !sel.ids.includes(o.id)); sel.ids.forEach(dropOverlayEl);
    setSel(null); overlaysChanged(); return;
  }
  // a selected gap is closed; a piece is removed (magnet on) or replaced by a gap of its length (magnet off)
  const arr = st.s.timeline, chosen = arr.filter((x) => sel.ids.includes(x.id));
  const next = arr.flatMap((x) => !sel.ids.includes(x.id) ? [x] : isGap(x) || tl.magnet ? [] : [gapItem(itemDur(x))]);
  if (!next.some((x) => !isGap(x))) return flashStatus('A short needs at least one piece');
  const onlyGaps = chosen.every(isGap);
  pushUndo(onlyGaps ? (chosen.length > 1 ? `Close ${chosen.length} gaps` : 'Close gap') : chosen.length > 1 ? `Delete ${chosen.length} pieces` : 'Delete piece');
  st.s.timeline = tidyList(next);
  sel.kind = null; sel.ids = [];
  timelineChanged(); renderInspector();
  flashStatus(onlyGaps ? 'Closed the gap. Ctrl+Z brings it back.' : tl.magnet ? 'Deleted, and the gap closed. Ctrl+Z brings it back.'
    : 'Deleted. The magnet is off, so it left a gap: click the gap and press Delete to close it. Ctrl+Z brings it back.');
}
function insertItems(items, T = play.T) {
  const arr = st.s.timeline, loc = locate(T), D = items.reduce((a, x) => a + itemDur(x), 0);
  if (loc && isGap(loc.it) && loc.dur - loc.local >= D - 1e-3) {   // fits in the gap under the playhead: use that space
    arr.splice(loc.i, 1, gapItem(loc.local), ...items, gapItem(loc.dur - loc.local - D));
    tidyGaps(); sel.kind = 'piece'; sel.ids = items.map((x) => x.id);
    renderTL(); renderInspector(); save(); seekT(T); return;
  }
  let at = arr.length;
  if (loc && T < total() - 0.05) {
    if (loc.local < 0.05) at = loc.i;
    else if (loc.local > loc.dur - 0.05) at = loc.i + 1;
    else {
      const p = loc.it, k = loc.local;
      const b = isStill(p) ? { ...p, id: uid(), dur: p.dur - k } : { ...p, id: uid(), in: p.in + k };
      if (isStill(p)) p.dur = k; else p.out = b.in;
      arr.splice(loc.i + 1, 0, b); at = loc.i + 1;
    }
  }
  arr.splice(at, 0, ...items);
  tidyGaps(); sel.kind = 'piece'; sel.ids = items.map((x) => x.id);
  renderTL(); renderInspector(); save();
  seekT(T);
}
function insertMedia(m, T = play.T) {
  if (!st.s) return;
  pushUndo(m.kind === 'image' ? 'Add photo' : 'Add video');
  insertItems([m.kind === 'image'
    ? { id: uid(), type: 'image', src: m.src, file: m.name, dur: 3, fit: 'fit' }
    : { id: uid(), type: 'video', src: m.src, file: m.name, in: 0, out: +(m.duration || 5).toFixed(3), volume: 1, fit: 'fit' }], T);
  flashStatus(`Put ${m.name} in at ${fmt(T)}`);
}
function copySel() {
  if (sel.kind === 'piece') tl.clipboard = { kind: 'piece', items: st.s.timeline.filter((x) => sel.ids.includes(x.id)).map((x) => ({ ...x })) };
  else if (sel.kind === 'sound') tl.clipboard = { kind: 'sound', items: st.s.overlays.filter((x) => sel.ids.includes(x.id)).map((x) => ({ ...x })) };
  else return;
  flashStatus(`Copied ${tl.clipboard.items.length} ${tl.clipboard.kind === 'piece' ? 'piece' : 'sound'}${tl.clipboard.items.length > 1 ? 's' : ''}. Ctrl+V pastes at the playhead.`);
}
function paste() {
  const c = tl.clipboard; if (!c || !st.s) return;
  pushUndo('Paste');
  if (c.kind === 'piece') insertItems(c.items.map((x) => ({ ...x, id: uid() })));
  else {
    const t0 = Math.min(...c.items.map((x) => x.start)), add = c.items.map((x) => ({ ...x, id: uid(), start: +(play.T + x.start - t0).toFixed(3) }));
    st.s.overlays.push(...add); setSel('sound', add.map((x) => x.id)); overlaysChanged();
  }
}
function nudgePiece(dir, startEdge) {               // Pro: , / . trim the selected piece by one frame
  if (sel.kind !== 'piece' || sel.ids.length !== 1) return flashStatus('Select one piece first');
  const it = st.s.timeline.find((x) => x.id === sel.ids[0]), f = dir / FPS;
  pushUndo(startEdge ? 'Trim start' : 'Trim end', 'nudge');
  if (isStill(it)) it.dur = Math.max(0.3, it.dur + f);
  else if (startEdge) it.in = clamp(it.in + f, 0, it.out - 0.2);
  else it.out = clamp(it.out + f, it.in + 0.2, fullLen(it));
  timelineChanged();
}
$('#tlSplit').onclick = splitAtHead;
$('#tlDelLeft').onclick = () => deleteSide(true);
$('#tlDelRight').onclick = () => deleteSide(false);
$('#tlFreeze').onclick = freezeFrame;
$('#tlDelete').onclick = deleteSelected;
$('#tlAdd').onclick = (e) => popover($('#menu'), e.currentTarget, [['A video or photo…', () => openBin('media'), 'image'], ['Another clip…', () => openBin('clips'), 'film'], ['A sound…', () => openBin('audio'), 'music']]);

// ---- drop bin items (or files from the computer) onto the video track ----
const vtrack = $('#tlVideo');
vtrack.addEventListener('dragover', (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; const m = $('#tlDrop'); m.hidden = false; m.style.left = `${tx(dropTime(e))}px`; });
vtrack.addEventListener('dragleave', () => { $('#tlDrop').hidden = true; });
vtrack.addEventListener('drop', async (e) => {
  e.preventDefault(); $('#tlDrop').hidden = true;
  const T = dropTime(e), j = e.dataTransfer.getData('application/x-media');
  if (j) { insertMedia(JSON.parse(j), T); return; }
  for (const f of e.dataTransfer.files || []) { const m = await uploadFile(f); if (m) insertMedia(m, T); }
});
function dropTime(e) {
  const T = timeAt(e);
  if (tl.snapOn) for (const r of seq()) for (const b of [r.start, r.start + r.dur]) if (Math.abs(tx(b) - tx(T)) < 12) return b;
  return T;
}

// ---- sounds on the timeline: move, or trim their ends (the lane grows while trimming) ----
function startSoundDrag(e, ov, mode) {
  e.preventDefault(); e.stopPropagation();
  if (e.shiftKey || e.ctrlKey || e.metaKey) return selectClick({ ...e, shiftKey: false, ctrlKey: true }, 'sound', ov.id);
  if (!isSel('sound', ov.id)) setSel('sound', [ov.id]);
  const x0 = e.clientX, o0 = { start: ov.start, in: ov.in || 0, len: ovLen(ov) }, full = st.audioDur[ov.file] || o0.in + o0.len;
  let moved = false;
  if (mode !== 'move') { tl.bigLane = ov.id; renderTL(); }
  const mv = (ev) => {
    const dt = (ev.clientX - x0) / tl.pps;
    if (!moved && Math.abs(ev.clientX - x0) < 3) return;
    if (!moved) { moved = true; pushUndo(mode === 'move' ? 'Move sound' : 'Trim sound'); }
    if (mode === 'move') {
      let s0 = clamp(o0.start + dt, 0, tlDur() - 0.1);
      const a = snapEdge(s0, ov.id), b = snapEdge(s0 + o0.len, ov.id) - o0.len;
      s0 = Math.abs(a - s0) <= Math.abs(b - s0) ? a : b;
      ov.start = +Math.max(0, s0).toFixed(3);
    } else if (mode === 'left') {
      const k0 = clamp(dt, -Math.min(o0.in, o0.start), o0.len - 0.2), k = snapEdge(o0.start + k0, ov.id) - o0.start;
      ov.start = +(o0.start + k).toFixed(3); ov.in = +(o0.in + k).toFixed(3); ov.dur = +(o0.len - k).toFixed(3);
    } else ov.dur = +clamp(snapEdge(o0.start + o0.len + dt, ov.id) - o0.start, 0.2, full - o0.in).toFixed(3);
    renderTL(); syncAudio(); refreshInspector();
  };
  const up = () => {
    window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up);
    if (tl.bigLane) { tl.bigLane = null; renderTL(); }
    if (moved) save();
  };
  window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
}

// ================================================================ layout, keys, modes ====
// panel sizes: drag the hairlines; double-click resets; remembered
const LAYOUT_DEF = { '--rail-w': 280, '--insp-w': 320, '--tl-h': Math.round(innerHeight * 0.34) };
const layout = Object.assign({}, LAYOUT_DEF, JSON.parse(localStorage.getItem('layout2') || '{}'));
function applyLayout() {
  // a page loaded while its window had no size yet (hidden tab) would remember a 0 px timeline
  if (!(layout['--tl-h'] >= 120)) layout['--tl-h'] = Math.round(Math.max(innerHeight, 600) * 0.34);
  for (const [k, v] of Object.entries(layout)) document.body.style.setProperty(k, `${v}px`);
}
applyLayout();
$$('.gutter').forEach((g) => {
  g.addEventListener('pointerdown', (e) => {
    e.preventDefault(); g.setPointerCapture(e.pointerId); g.classList.add('drag');
    const key = g.dataset.var, x0 = e.clientX, y0 = e.clientY, v0 = layout[key];
    const lim = { '--rail-w': [200, 480], '--insp-w': [260, 560], '--tl-h': [150, innerHeight * 0.7] }[key];
    g.onpointermove = (ev) => {
      const d = key === '--rail-w' ? ev.clientX - x0 : key === '--insp-w' ? x0 - ev.clientX : y0 - ev.clientY;
      layout[key] = Math.round(clamp(v0 + d, ...lim)); applyLayout(); drawSource();
    };
    g.onpointerup = () => { g.onpointermove = null; g.classList.remove('drag'); localStorage.setItem('layout2', JSON.stringify(layout)); if (tl.fit) fitZoom(); };
  });
  g.addEventListener('dblclick', () => { layout[g.dataset.var] = LAYOUT_DEF[g.dataset.var]; applyLayout(); localStorage.setItem('layout2', JSON.stringify(layout)); });
});
function toggleInsp(force) {
  const c = document.body.classList.toggle('insp-closed', force);
  localStorage.setItem('inspClosed', c ? '1' : '0'); $('#inspTab').hidden = !c; drawSource();
}
$('#inspCollapse').onclick = () => toggleInsp(true);
$('#inspTab').onclick = () => toggleInsp(false);
// small screens start with the side panels folded (unless you chose otherwise before)
// (folded because the window is small isn't remembered as your choice)
if (localStorage.getItem('inspClosed') === '1' || (!localStorage.getItem('inspClosed') && innerWidth < 1280)) { document.body.classList.add('insp-closed'); $('#inspTab').hidden = false; }
if (localStorage.getItem('railClosed') === '1' || (!localStorage.getItem('railClosed') && innerWidth < 1024)) document.body.classList.add('rail-closed');

// Simple / Pro
function setMode(m) {
  document.body.dataset.mode = m; localStorage.setItem('mode', m);
  $$('#modeSeg button').forEach((b) => { const on = b.dataset.mode === m; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); });
  renderTL(); renderInspector(); updateTime();
}
$$('#modeSeg button').forEach((b) => b.onclick = () => setMode(b.dataset.mode));

// preview frame: clean / safe zones / original
function setFrame(f) {
  view.frame = f;
  $$('#frameSeg button').forEach((b) => { const on = b.dataset.frame === f; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); });
  drawAll();
}
$$('#frameSeg button').forEach((b) => b.onclick = () => setFrame(b.dataset.frame));
setFrame('clean');
function setFull(on) {
  document.body.classList.toggle('full', on);
  const b = $('#fullBtn'); b.setAttribute('aria-label', on ? 'Leave full preview' : 'Full preview'); b.title = on ? 'Leave full preview (F or Esc)' : 'Full preview (F)';
  b.classList.toggle('on', on); b.classList.toggle('toggle', on);
  if (on) flashStatus('Full preview: press F or Esc, or this button again, to come back');
  requestAnimationFrame(drawAll);
}
$('#fullBtn').onclick = () => setFull(!document.body.classList.contains('full'));

// titles for icon-only buttons (label + key)
for (const b of $$('.ib[aria-label]')) if (!b.title) b.title = b.getAttribute('aria-label') + (b.dataset.key ? ` (${b.dataset.key})` : '');

const ZONES = ['#top', '#rail', '#center', '#insp', '#tlZone', '#status'];
function cycleZone(back) {
  const vis = ZONES.map((z) => $(z)).filter((z) => z.offsetParent !== null || z === document.body);
  const i = vis.findIndex((z) => z.contains(document.activeElement));
  const z = vis[(i + (back ? -1 : 1) + vis.length) % vis.length];
  const f = z.querySelector('button:not(:disabled), input, select, [tabindex="0"]'); if (f) f.focus();
}

document.addEventListener('keydown', (e) => {
  const k = e.key, typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
  if (k === 'F6' && document.body.dataset.view === 'edit') { e.preventDefault(); return cycleZone(e.shiftKey); }
  if (k === 'Escape') {
    if (!$('#sheet').hidden) return closeSheet();
    const pop = $$('.popover').find((p) => !p.hidden); if (pop) { pop.hidden = true; pop.anchor?.focus(); return; }
    if (typing) return document.activeElement.blur();
    if (document.body.classList.contains('full')) return setFull(false);
    if (cancelKeep()) return;
    if (sel.kind) return setSel(null);
    return;
  }
  if (typing || !$('#sheet').hidden) return;
  if (document.body.dataset.view && document.body.dataset.view !== 'edit') return;   // Watch / Library (studio.js)
  const ctrl = e.ctrlKey || e.metaKey, lk = k.toLowerCase();
  if (ctrl && lk === 'e') { e.preventDefault(); return startExport(); }
  if (!st.s) return;
  if (k === ' ' || e.code === 'Space') { e.preventDefault(); togglePlay(); }
  else if (ctrl && lk === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); }
  else if (ctrl && lk === 'y') { e.preventDefault(); redo(); }
  else if (ctrl && lk === 'c') { copySel(); }
  else if (ctrl && lk === 'v') { e.preventDefault(); paste(); }
  else if (ctrl && lk === 'b') { e.preventDefault(); splitAtHead(); }
  else if (ctrl) return;
  else if (k === '?') showKeys();
  else if (k === '\\') { if (!view.peek) { view.peek = true; drawAll(); } }
  else if (k === '[') toggleRail();
  else if (k === ']') toggleInsp(!document.body.classList.contains('insp-closed'));
  else if (e.altKey && k !== ',' && k !== '.') return;
  else if (lk === 's') { e.preventDefault(); splitAtHead(); }
  else if (lk === 'i') markStart();
  else if (lk === 'o') markStop();
  else if (lk === 'q') deleteSide(true);
  else if (lk === 'w') deleteSide(false);
  else if (lk === 'r') freezeFrame();
  else if (k === 'Delete' || k === 'Backspace') { e.preventDefault(); deleteSelected(); }
  else if (lk === 'n') setSnap(!tl.snapOn);
  else if (lk === 'p') setMagnet(!tl.magnet);
  else if (lk === 'f') setFull(!document.body.classList.contains('full'));
  else if (k === 'Z' && e.shiftKey) { tl.fit = true; fitZoom(); }
  else if (k === '+' || k === '=') { tl.fit = false; setZoom(tl.pps * 1.5); }
  else if (k === '-' || k === '_') { tl.fit = false; setZoom(tl.pps / 1.5); }
  else if ((k === ',' || k === '.') && isPro()) { e.preventDefault(); nudgePiece(k === ',' ? -1 : 1, e.altKey); }
  else if (k === 'ArrowLeft' || k === 'ArrowRight') {
    e.preventDefault(); if (play.on) playStop();
    seekT(play.T + (k === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 1 : 1 / FPS));
  } else if (k === 'Home') seekT(0);
  else if (k === 'End') seekT(total());
  else return;
  if (document.activeElement && document.activeElement.tagName === 'BUTTON' && !document.activeElement.closest('.popover')) document.activeElement.blur();
});
document.addEventListener('keyup', (e) => { if (e.key === '\\' && view.peek) { view.peek = false; drawAll(); } });
window.addEventListener('blur', () => { if (view.peek) { view.peek = false; drawAll(); } });

// ================================================================ polling ====
let pollTimer = null, lastVideos = '', lastAudio = '', offline = false;
async function poll(soon = false) {
  clearTimeout(pollTimer);
  const r = await api('/api/state');
  if (r.offline) { if (!offline) { offline = true; job('server', "Can't reach the editor: is its window still open?", undefined, 'err'); } }
  else if (offline) { offline = false; job('server', null); if (saveFailed) { save(); saveCaps(); } }
  if (r.videos) {
    const key = JSON.stringify(r.videos.map((v) => v.name));
    st.videos = r.videos;
    if (key !== lastVideos) {
      lastVideos = key;
      $('#exportBtn').disabled = !r.videos.length; $('#exportBtn').title = r.videos.length ? '' : 'Add a clip first';
      if (!r.videos.length) { document.body.classList.add('noclip'); $('#emptyCard').hidden = false; $('#stageWrap').hidden = true; if (!st.name) openBin('import'); }
      if (!st.name && r.videos.length) { const last = localStorage.getItem('lastClip'); openVideo(r.videos.some((v) => v.name === last) ? last : r.videos[0].name); }
    }
    const akey = JSON.stringify(r.audio || []);
    if (akey !== lastAudio) { lastAudio = akey; st.audio = r.audio || []; st.audioDur = Object.fromEntries(st.audio.map((a) => [a.name, a.duration])); renderTL(); refreshInspector(); }
    st.media = r.media || [];
    renderBins(false);
    showDownloads(r.downloads || []);
    const jb = st.renderJob && r.renders[st.renderJob];
    if (jb) { showExport(jb); if (jb.state === 'done' || jb.state === 'failed') st.renderJob = null; }
  }
  const busy = (r.downloads || []).some((j) => j.state === 'queued' || j.state === 'downloading') || st.renderJob;
  pollTimer = setTimeout(poll, busy || soon ? 1000 : offline ? 3000 : 6000);
}

// ---- start ----
setMode(localStorage.getItem('mode') === 'pro' ? 'pro' : 'simple');
openBin(bin, false);
undoButtons(); setHint(null);
document.body.classList.add('noclip'); $('#exportBtn').disabled = true;
poll();
