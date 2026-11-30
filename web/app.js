// Browser version: capture the game window with screen sharing, read EXP and mesos, show the overlay
// in the page and in an always-on-top picture-in-picture window.

import { ExpReader, MesoReader } from "./readers.js?0.40";
import { Tracker, levelFromExp, expNeeded } from "./tracker.js?0.40";

const VERSION = "0.40";   // 0.x until a stable release; bump with every change (also in index.html and readers.js)

const POLL_MS = 350;
const $ = id => document.getElementById(id);

const tracker = new Tracker();
const exp = new ExpReader();
const meso = new MesoReader();
let stream = null, track = null, stopLoop = null;
let status = { text: "Waiting for the game…", kind: "wait" };
let level = null, levelManual = null, lastMesoT = 0, fails = 0, lastFrameT = 0;
let pipWin = null, pipVideo = null, opacity = 100;
const canvas = document.createElement("canvas");
const ctx = canvas.getContext("2d", { willReadFrequently: true });
const halfCanvas = document.createElement("canvas");
const hctx = halfCanvas.getContext("2d", { willReadFrequently: true });

try { level = parseInt(localStorage.getItem("mscw.level"), 10) || null; } catch {}
try { opacity = Math.max(30, Math.min(100, parseInt(localStorage.getItem("mscw.opacity"), 10) || 100)); } catch {}

// ---------------------------------------------------------------- frame access
function frameFromCanvas() {
  const w = canvas.width, h = canvas.height;
  return {
    w, h,
    sub(x0, y0, x1, y1) {
      x0 = Math.max(0, Math.floor(x0)); y0 = Math.max(0, Math.floor(y0));
      x1 = Math.min(w, Math.floor(x1)); y1 = Math.min(h, Math.floor(y1));
      if (x1 <= x0 || y1 <= y0) return { w: 0, h: 0, data: new Uint8ClampedArray(0), x0, y0 };
      const im = ctx.getImageData(x0, y0, x1 - x0, y1 - y0);
      return { w: im.width, h: im.height, data: im.data, x0, y0 };
    },
  };
}

function half() {
  halfCanvas.width = canvas.width >> 1; halfCanvas.height = canvas.height >> 1;
  hctx.drawImage(canvas, 0, 0, halfCanvas.width, halfCanvas.height);
  const im = hctx.getImageData(0, 0, halfCanvas.width, halfCanvas.height);
  return { w: im.width, h: im.height, data: im.data };
}

// ---------------------------------------------------------------- one round of reading
function processFrame() {
  const t = performance.now();
  const fr = frameFromCanvas();
  let r = null;
  try { r = exp.read(fr); } catch (e) { console.error(e); }
  if (r) {
    fails = 0;
    let [num, pct] = r;
    const lv = levelFromExp(num, pct);
    if (lv) setLevel(lv);
    const before = tracker.levels;
    tracker.feed(num, pct);
    if (tracker.levels > before && level && !lv) setLevel(level + 1);
    status = tracker.running ? { text: "", kind: "ok" } : { text: "", kind: "paused" };
  } else if (++fails >= 5) {
    status = { text: "Can't read the EXP bar — is it covered?", kind: "wait" };
  }
  let ms = null;
  try { ms = meso.read(fr, half, t); } catch (e) { console.error(e); }
  if (ms != null) {
    const gap = (t - lastMesoT) / 1000 > 20;
    if (gap && tracker.mesoLast != null) tracker.noteMesoGap();
    tracker.feedMesos(ms, gap);
    lastMesoT = t;
  }
  render();
  if (t - lastPreview > 1000) { lastPreview = t; drawPreview(); }
  const ev = tracker.events.join("\n");
  if ($("mesolog").textContent !== ev) $("mesolog").textContent = ev || "(nothing yet)";
  $("diag").textContent = `capture ${canvas.width}×${canvas.height} · read in ${Math.round(performance.now() - t)} ms` +
    (exp.lastConf ? ` · EXP confidence ${exp.lastConf.toFixed(2)}` : "") + (meso.miss ? ` · mesos: ${meso.miss}` : "");
}
let lastPreview = 0;

function setLevel(lv) {
  if (lv === level) return;
  level = lv;
  try { localStorage.setItem("mscw.level", String(lv)); } catch {}
}

// ---------------------------------------------------------------- capture loop
async function share() {
  $("err").textContent = "";
  try {
    stream = await navigator.mediaDevices.getDisplayMedia({
      video: { displaySurface: "window", width: { ideal: 4096 }, height: { ideal: 2304 }, frameRate: { ideal: 5, max: 10 } },
      audio: false, selfBrowserSurface: "exclude", preferCurrentTab: false,
    });
  } catch (e) {
    $("err").textContent = e.name === "NotAllowedError"
      ? "Sharing was cancelled or blocked. On a Mac, allow Screen Recording for your browser in System Settings, then reload."
      : `Couldn't start screen sharing: ${e.message}`;
    return;
  }
  track = stream.getVideoTracks()[0];
  track.addEventListener("ended", unshare);
  $("setup").classList.add("hidden");
  $("live").classList.remove("hidden");
  tracker.reset(); fails = 0; lastMesoT = 0;
  stopLoop = "MediaStreamTrackProcessor" in window ? loopProcessor() : loopVideo();
  render();
}

// Chrome/Edge: pull frames straight from the track. Keeps working when this tab is in the
// background (timers there get slowed down to once a second or less).
function loopProcessor() {
  let stopped = false;
  const reader = new MediaStreamTrackProcessor({ track }).readable.getReader();
  (async () => {
    while (!stopped) {
      const { value: frame, done } = await reader.read();
      if (done) break;
      const t = performance.now();
      if (t - lastFrameT >= POLL_MS) {
        lastFrameT = t;
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth; canvas.height = frame.displayHeight;
        }
        ctx.drawImage(frame, 0, 0);
        frame.close();
        processFrame();
      } else frame.close();
    }
  })().catch(e => console.error(e));
  return () => { stopped = true; reader.cancel().catch(() => {}); };
}

// Other browsers: a hidden <video>, ticked from a worker (worker timers aren't throttled as hard).
function loopVideo() {
  const video = document.createElement("video");
  video.muted = true; video.playsInline = true; video.srcObject = stream; video.play();
  const worker = new Worker(URL.createObjectURL(new Blob(
    [`setInterval(() => postMessage(0), ${POLL_MS});`], { type: "text/javascript" })));
  worker.onmessage = () => {
    if (!video.videoWidth) return;
    if (canvas.width !== video.videoWidth || canvas.height !== video.videoHeight) {
      canvas.width = video.videoWidth; canvas.height = video.videoHeight;
    }
    ctx.drawImage(video, 0, 0);
    processFrame();
  };
  return () => { worker.terminate(); video.srcObject = null; };
}

function unshare() {
  if (stopLoop) stopLoop();
  stopLoop = null;
  if (stream) stream.getTracks().forEach(t => t.stop());
  stream = null;
  if (pipWin) pipWin.close();
  if (pipVideo && document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
  $("live").classList.add("hidden");
  $("setup").classList.remove("hidden");
}

// ---------------------------------------------------------------- overlay rendering
const fmt = n => n == null ? "–" : Math.abs(n) >= 1e9 ? (n / 1e9).toFixed(2) + "B" : Math.abs(n) >= 1e6 ? (n / 1e6).toFixed(2) + "M"
  : Math.abs(n) >= 1e4 ? (n / 1e3).toFixed(1) + "K" : Math.round(n).toLocaleString();
const dur = s => {
  if (s == null || !isFinite(s)) return "–";
  s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${x}s` : `${x}s`;
};
const clock = s => { s = Math.floor(s); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };

function currentLevel() { return levelManual || level; }

function overlayHTML() {
  const S = tracker.stats(), lv = currentLevel();
  const pct = S.pct;
  let expTxt = status.text, warn = !!status.text;
  if (!warn) {
    if (pct == null) { expTxt = "Reading…"; }
    else if (S.exp == null) {
      const need = expNeeded(lv);
      expTxt = need ? `EXP ~${fmt(pct / 100 * need)} [${pct.toFixed(2)}%]` : `EXP [${pct.toFixed(2)}%]`;
    } else expTxt = `EXP ${S.exp.toLocaleString()} [${pct.toFixed(2)}%]`;
  }
  let expHr = S.expHr, gain = S.gain, last5 = S.last5, est = "";
  if (S.pctOnly && expNeeded(lv)) {               // only % visible: estimate EXP from the level's total
    const need = expNeeded(lv);
    expHr = S.pctHr / 100 * need; est = "~";
    gain = null; last5 = null;
  }
  const tiles = String(lv || "?").split("").map(d => `<span>${d}</span>`).join("");
  const mesoOpen = S.mesos != null || tracker.mesoLast != null;
  const st = !S.running ? `<span class="paused">PAUSED</span>` : status.kind === "ok" ? `<span class="ok">TRACKING</span>` : `<span class="wait">WAITING</span>`;
  const cell = (k, v, dim) => `<div class="c"><div class="k">${k}</div><div class="v${dim ? " dim" : ""}">${v}</div></div>`;
  return `
  <div class="hd">◆ EXP TRACKER<span class="ver">v${VERSION}</span><span class="sp"></span>
    <button data-act="toggle" title="${S.running ? "Pause" : "Resume"}">${S.running ? "❚❚" : "▶"}</button>
    <button data-act="reset" title="Reset session">↻</button></div>
  <div class="bar"><span class="lvt">LV.</span><span class="tiles">${tiles}</span>
    <div class="gauge"><div class="fill" style="width:${warn || pct == null ? 0 : Math.min(100, pct)}%"></div>
    <div class="gtxt${warn ? " warn" : ""}">${expTxt}</div></div></div>
  <div class="st">${S.running ? `<span class="rec">● REC</span>` : ""}${st}</div>
  <div class="grid">
    ${cell(`EXP/H${S.windowMin ? " · " + S.windowMin + "M" : ""}`, expHr == null ? "–" : est + fmt(expHr))}
    ${cell("%/H", S.pctHr ? S.pctHr.toFixed(2) + "%" : "0.00%")}
    ${cell(`TO LV. ${lv ? lv + 1 : "?"}`, dur(S.ttl))}
    ${cell("TIME", clock(S.trainS))}
    ${cell("MESOS/H", mesoOpen ? fmt(S.mesoHr) : "open inv.", !mesoOpen)}
    ${cell("SESSION MESOS", mesoOpen ? fmt(S.mesoGain) : "–", !mesoOpen)}
    ${cell("SESSION EXP", S.pctOnly ? (S.pctHr != null ? "+" + (tracker.totalPct).toFixed(2) + "%" : "–") : "+" + fmt(gain))}
    ${cell("LAST 5 MIN", last5 == null ? "–" : "+" + fmt(last5))}
  </div>`;
}

function render() {
  const html = overlayHTML();
  for (const el of overlays()) {
    if (el.innerHTML !== html) el.innerHTML = html;
    el.style.opacity = opacity / 100;
  }
  if (pipVideo) drawPipCanvas();
}

function overlays() {
  const list = [$("overlay")];
  if (pipWin && !pipWin.closed) { const e = pipWin.document.getElementById("overlay"); if (e) list.push(e); }
  return list;
}

function onOverlayClick(e) {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  if (b.dataset.act === "toggle") tracker.running ? tracker.stop() : tracker.start();
  if (b.dataset.act === "reset") { tracker.reset(); lastMesoT = 0; }
  render();
}
$("overlay").addEventListener("click", onOverlayClick);

// keep timers on screen moving even between frames
setInterval(render, 1000);

// ---------------------------------------------------------------- pop-out window
async function popOut() {
  if ("documentPictureInPicture" in window) {
    if (pipWin && !pipWin.closed) { pipWin.focus(); return; }
    pipWin = await documentPictureInPicture.requestWindow({ width: 440, height: 214 });
    const link = pipWin.document.createElement("link");
    link.rel = "stylesheet"; link.href = new URL("style.css?" + VERSION, location.href).href;
    pipWin.document.head.append(link);
    pipWin.document.title = "MSCW Tracker";
    pipWin.document.body.className = "pip";
    const el = pipWin.document.createElement("div");
    el.id = "overlay"; el.className = "ov";
    el.addEventListener("click", onOverlayClick);
    pipWin.document.body.append(el);
    pipWin.addEventListener("pagehide", () => { pipWin = null; });
    render();
    return;
  }
  // Safari / Firefox: a video picture-in-picture of the stats (view only)
  const c = document.createElement("canvas");
  c.width = 880; c.height = 428;
  pipVideo = document.createElement("video");
  pipVideo.muted = true; pipVideo.srcObject = c.captureStream(2);
  pipVideo._canvas = c;
  drawPipCanvas();
  await pipVideo.play();
  await pipVideo.requestPictureInPicture();
}

function drawPipCanvas() {
  const c = pipVideo._canvas, g = c.getContext("2d"), S = tracker.stats(), lv = currentLevel();
  g.fillStyle = "#eadcc0"; g.fillRect(0, 0, c.width, c.height);
  g.fillStyle = "#b9874a"; g.fillRect(0, 0, c.width, 56);
  g.fillStyle = "#fff8ec"; g.font = "bold 28px system-ui"; g.fillText(`◆ EXP TRACKER   LV ${lv || "?"}`, 20, 38);
  g.fillStyle = "#2e2a25"; g.fillRect(16, 70, c.width - 32, 50);
  g.fillStyle = "#79b62b"; g.fillRect(16, 70, (c.width - 32) * Math.min(1, (S.pct || 0) / 100), 50);
  g.fillStyle = "#fff"; g.font = "bold 26px system-ui"; g.textAlign = "center";
  g.fillText(status.text || (S.pct != null ? `${S.exp != null ? S.exp.toLocaleString() + " " : ""}[${S.pct.toFixed(2)}%]` : "Reading…"), c.width / 2, 105);
  g.textAlign = "left";
  const items = [["EXP/H", fmt(S.expHr)], ["%/H", (S.pctHr || 0).toFixed(2) + "%"], ["TO LV", dur(S.ttl)], ["TIME", clock(S.trainS)],
    ["MESOS/H", S.mesos != null ? fmt(S.mesoHr) : "–"], ["SESSION MESOS", fmt(S.mesoGain)], ["SESSION EXP", "+" + fmt(S.gain)], ["LAST 5 MIN", "+" + fmt(S.last5)]];
  items.forEach(([k, v], i) => {
    const x = 20 + (i % 4) * 215, y = 170 + Math.floor(i / 4) * 125;
    g.fillStyle = "#7a6040"; g.font = "bold 18px system-ui"; g.fillText(k, x, y);
    g.fillStyle = "#3b2a1a"; g.font = "800 36px system-ui"; g.fillText(v, x, y + 46);
  });
}

// ---------------------------------------------------------------- preview (debug)
function drawPreview() {
  const p = $("preview"), g = p.getContext("2d");
  if (!canvas.width || !p.offsetParent) return;
  p.height = Math.round(p.width * canvas.height / canvas.width);
  const s = p.width / canvas.width;
  g.drawImage(canvas, 0, 0, p.width, p.height);
  g.lineWidth = 2;
  if (exp.band) { g.strokeStyle = "#3f3"; const b = exp.band; g.strokeRect((b.x - b.h * 8) * s, (b.y - 2) * s, (b.x1 - b.x + b.h * 8) * s, (b.h + 4) * s); }
  if (meso.box) { g.strokeStyle = "#fc0"; const [x0, y0, x1, y1] = meso.box; g.strokeRect(x0 * s, y0 * s, (x1 - x0) * s, (y1 - y0) * s); }
}

// ---------------------------------------------------------------- wiring
$("share").addEventListener("click", share);
$("unshare").addEventListener("click", unshare);
$("pip").addEventListener("click", () => popOut().catch(e => { $("diag").textContent = "Pop-out failed: " + e.message; }));
document.querySelectorAll(".version").forEach(e => { e.textContent = "v" + VERSION; });
$("opacity").value = opacity;
$("opacity-val").textContent = opacity + "%";
$("opacity").addEventListener("input", e => {
  opacity = parseInt(e.target.value, 10);
  $("opacity-val").textContent = opacity + "%";
  try { localStorage.setItem("mscw.opacity", String(opacity)); } catch {}
  render();
});
$("level").addEventListener("input", e => { levelManual = parseInt(e.target.value, 10) || null; render(); });
if (!navigator.mediaDevices?.getDisplayMedia) {
  $("share").disabled = true;
  $("err").textContent = "This browser can't share a window. Use Chrome or Edge on a computer.";
}
render();
