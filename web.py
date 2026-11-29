INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MSCW Tracker</title>
<style>
  :root{
    --sky:#7cc7ef; --sky-d:#3a9fd6; --sky-l:#e8f6fd; --ink:#1f2a37; --muted:#6b7a8c;
    --card:#ffffff; --line:#dbe9f3; --orange:#f5901d; --green:#8fd12e; --gold:#e8b21a; --bg:#f3f9fd;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,"Malgun Gothic",sans-serif;color:var(--ink);
       background:linear-gradient(180deg,#bfe5f8 0,#e4f4fc 220px,var(--bg) 420px)}
  header{display:flex;align-items:center;gap:14px;padding:14px 26px;background:rgba(255,255,255,.75);
         backdrop-filter:blur(6px);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
  .logo{font-weight:800;font-size:19px;letter-spacing:.2px;display:flex;align-items:center;gap:8px}
  .logo span{color:var(--sky-d)}
  .pill{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;background:#eef2f6;color:var(--muted);display:flex;align-items:center;gap:6px}
  .pill i{width:8px;height:8px;border-radius:50%;background:#aab5c2;display:inline-block}
  .pill.on{background:#e7f8e0;color:#3d8b18}.pill.on i{background:#4cc21a;box-shadow:0 0 0 3px #c9efb6}
  .pill.warn{background:#fff3e0;color:#b86200}.pill.warn i{background:#f5901d}
  .sp{flex:1}
  button{font:inherit;font-weight:700;border:0;border-radius:10px;padding:9px 16px;cursor:pointer;transition:.15s}
  .btn-go{background:var(--sky-d);color:#fff;box-shadow:0 2px 0 #2a7fae}
  .btn-go:hover{filter:brightness(1.07)}
  .btn-stop{background:#ef5a4c;color:#fff;box-shadow:0 2px 0 #b8392d}
  .btn-ghost{background:#fff;color:var(--ink);border:1px solid var(--line)}
  .btn-ghost:hover{background:var(--sky-l)}
  main{max-width:1180px;margin:0 auto;padding:22px 26px 40px;display:grid;grid-template-columns:1.55fr 1fr;gap:18px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 20px;box-shadow:0 6px 18px rgba(58,159,214,.08)}
  .full{grid-column:1/-1}
  h3{margin:0 0 12px;font-size:13px;letter-spacing:.8px;text-transform:uppercase;color:var(--muted)}
  /* character */
  .char{display:flex;align-items:center;gap:18px}
  .avatar{width:64px;height:64px;border-radius:16px;background:linear-gradient(135deg,var(--sky),var(--sky-d));
          color:#fff;font-weight:800;font-size:28px;display:grid;place-items:center;box-shadow:inset 0 -4px 0 rgba(0,0,0,.12)}
  .cname{font-size:26px;font-weight:800;line-height:1.1}
  .cmeta{display:flex;align-items:center;gap:10px;margin-top:6px;color:var(--muted);font-weight:600;flex-wrap:wrap}
  .lv{display:inline-flex;align-items:center;gap:3px;background:#2f333a;border-radius:8px;padding:3px 6px 3px 8px}
  .lv b{color:#fff;font-style:italic;font-size:13px;margin-right:3px}
  .lv span{background:var(--orange);color:#fff;font-weight:800;border-radius:4px;padding:0 5px;font-size:14px;box-shadow:inset 0 -2px 0 #c76c08}
  .map{display:flex;align-items:center;gap:8px;margin-top:10px;font-weight:700}
  .map small{color:var(--muted);font-weight:600}
  .link{color:var(--sky-d);cursor:pointer;font-weight:700;font-size:13px;text-decoration:none}
  /* exp bar */
  .bar{position:relative;height:30px;border-radius:9px;background:#22262c;border:2px solid #5c626b;overflow:hidden;margin:4px 0 14px}
  .fill{position:absolute;inset:0 auto 0 0;width:0;background:linear-gradient(180deg,#c7ef6a,var(--green) 55%,#6fb318);transition:width .6s}
  .bartxt{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#fff;font-weight:800;font-size:14px;text-shadow:0 1px 2px #000}
  .bartxt em{color:#f6e27a;margin-right:8px}
  .big{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
  .stat{background:var(--sky-l);border-radius:12px;padding:12px 14px}
  .stat label{display:block;font-size:11px;font-weight:800;letter-spacing:.6px;color:var(--muted);text-transform:uppercase}
  .stat b{display:block;font-size:24px;margin-top:4px}
  .stat b small{font-size:13px;color:var(--muted);font-weight:700}
  .grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:12px}
  .grid4 .stat b{font-size:20px}
  .meso b{color:#a77600}
  canvas{width:100%;height:150px;display:block}
  .hint{font-size:12px;color:var(--muted);margin-top:8px}
  /* drops */
  .mon{display:flex;gap:14px;padding:12px 0;border-top:1px solid var(--line)}
  .mon:first-of-type{border-top:0}
  .mon img{width:56px;height:56px;object-fit:contain;image-rendering:pixelated;background:var(--sky-l);border-radius:12px;padding:4px}
  .mon h4{margin:2px 0 6px;font-size:15px}
  .drops{display:flex;flex-wrap:wrap;gap:6px}
  .drop{font-size:12px;background:#f6f8fa;border:1px solid var(--line);border-radius:999px;padding:3px 9px}
  .drop b{color:var(--sky-d)}
  .picker{display:flex;gap:8px;margin-bottom:10px}
  .picker input{flex:1;font:inherit;padding:9px 12px;border-radius:10px;border:1px solid var(--line)}
  .muted{color:var(--muted)}
  footer{grid-column:1/-1;text-align:center;font-size:12px;color:var(--muted)}
  @media(max-width:900px){main{grid-template-columns:1fr}.grid4{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<header>
  <div class="logo">🍁 MSCW <span>Tracker</span></div>
  <div id="pill" class="pill"><i></i><span id="status">Starting…</span></div>
  <div class="sp"></div>
  <button id="toggle" class="btn-stop" onclick="toggle()">Stop</button>
  <button class="btn-ghost" onclick="api('reset')">Reset</button>
  <button class="btn-ghost" onclick="if(confirm('Quit the tracker?'))api('quit')">Quit</button>
</header>

<main>
  <section class="card">
    <div class="char">
      <div class="avatar" id="avatar">?</div>
      <div>
        <div class="cname" id="name">—</div>
        <div class="cmeta"><span class="lv"><b>LV.</b><span id="lv">?</span></span><span id="job">—</span></div>
        <div class="map">📍 <span id="mapname">—</span> <a class="link" onclick="showPicker()">change</a></div>
      </div>
    </div>
  </section>

  <section class="card">
    <h3>Session</h3>
    <div class="big" style="grid-template-columns:1fr 1fr">
      <div class="stat"><label>Time training</label><b id="train">0:00:00</b></div>
      <div class="stat"><label>Levels gained</label><b id="levels">0</b></div>
    </div>
  </section>

  <section class="card full">
    <h3>Experience</h3>
    <div class="bar"><div class="fill" id="fill"></div><div class="bartxt"><em>EXP</em><span id="exptxt">—</span></div></div>
    <div class="big">
      <div class="stat"><label>EXP / hour <span id="win"></span></label><b id="exphr">—</b></div>
      <div class="stat"><label>Next level in</label><b id="ttl">—</b></div>
      <div class="stat"><label>% / hour</label><b id="pcthr">—</b></div>
    </div>
    <div class="grid4">
      <div class="stat"><label>Last 5 min</label><b id="last5">—</b></div>
      <div class="stat"><label>Session EXP</label><b id="gain">—</b></div>
      <div class="stat meso"><label>Mesos / hour</label><b id="mesohr">—</b></div>
      <div class="stat meso"><label>Session mesos</label><b id="mesogain">—</b></div>
    </div>
    <div class="hint" id="mesohint">Mesos are read whenever your inventory window is open: open it now and then (and right after shopping) to update.</div>
  </section>

  <section class="card">
    <h3>EXP this session</h3>
    <canvas id="chart" width="700" height="150"></canvas>
  </section>

  <section class="card">
    <h3>Monsters on this map <span class="muted" style="text-transform:none;letter-spacing:0">· MeowDB</span></h3>
    <div class="picker" id="picker" style="display:none">
      <input id="mapq" list="maplist" placeholder="Search MeowDB maps…">
      <datalist id="maplist"></datalist>
      <button class="btn-go" onclick="pickMap()">Use</button>
    </div>
    <div id="drops" class="muted">Pick your map to see its monsters (with links to their Classic drops).</div>
  </section>

  <footer>Reads screen pixels only — never the game itself. Monster and drop info: MeowDB. Fan-made, not affiliated with Nexon.</footer>
</main>

<script>
let S = {}, maps = [], mapLoadedFor = null;
const $ = id => document.getElementById(id);
const fmt = (n, sign) => {
  if (n === null || n === undefined) return "—";
  const p = sign && n > 0 ? "+" : "";
  const a = Math.abs(n);
  if (a >= 1e9) return p + (n/1e9).toFixed(2) + "B";
  if (a >= 1e6) return p + (n/1e6).toFixed(2) + "M";
  if (a >= 1e4) return p + (n/1e3).toFixed(1) + "K";
  return p + Math.round(n).toLocaleString();
};
const hms = s => { s = Math.floor(s||0); const h = Math.floor(s/3600), m = Math.floor(s%3600/60), x = s%60;
  return h + ":" + String(m).padStart(2,"0") + ":" + String(x).padStart(2,"0"); };
const ttl = s => { if (s === null || s === undefined || !isFinite(s) || s > 999*3600) return "—";
  s = Math.floor(s); const h = Math.floor(s/3600), m = Math.floor(s%3600/60);
  return h ? `${h}h ${String(m).padStart(2,"0")}m` : `${m}m ${String(s%60).padStart(2,"0")}s`; };

async function api(path, body) {
  const r = await fetch("/api/" + path, {method: body === undefined && path === "state" ? "GET" : "POST",
    headers: {"Content-Type": "application/json"}, body: body ? JSON.stringify(body) : undefined});
  return r.json().catch(() => ({}));
}
function toggle(){ api(S.stats && S.stats.running ? "stop" : "start"); }

function render() {
  const st = S.stats || {}, ch = S.char || {}, mp = S.map || {};
  const pill = $("pill");
  pill.className = "pill " + (S.status_kind === "ok" ? (st.running ? "on" : "") : "warn");
  $("status").textContent = (S.warn ? "⚠ " + S.warn + " · " : "") + (S.status || "");
  const tg = $("toggle");
  tg.textContent = st.running ? "Stop" : "Start";
  tg.className = st.running ? "btn-stop" : "btn-go";

  $("name").textContent = ch.name || "—";
  $("avatar").textContent = (ch.name || "?").slice(0,1).toUpperCase();
  $("lv").textContent = ch.level || "?";
  $("job").textContent = ch.job || "—";
  $("mapname").innerHTML = mp.name ? esc(mp.name) + (mp.seen && mp.seen !== mp.name ? ` <small>(${esc(mp.seen)})</small>` : "")
                                   : (mp.seen ? esc(mp.seen) + " <small>(pick on MeowDB →)</small>"
                                              : "Unknown map <small>(pick it →)</small>");

  $("fill").style.width = (st.pct || 0) + "%";
  $("exptxt").textContent = st.pct === null || st.pct === undefined ? "—"
    : (st.exp === null || st.exp === undefined ? `[${st.pct.toFixed(2)}%]`
       : `${st.exp_est ? "~" : ""}${st.exp.toLocaleString()} [${st.pct.toFixed(2)}%]`);
  $("exphr").textContent = fmt(st.exp_hr);
  $("win").textContent = st.window_min ? `· ${st.window_min}m` : "";
  $("ttl").innerHTML = ttl(st.ttl) + (st.exp_to_level ? ` <small>${fmt(st.exp_to_level)} to go</small>` : "");
  $("pcthr").textContent = st.pct_hr !== undefined ? st.pct_hr.toFixed(2) + "%" : "—";
  $("last5").textContent = fmt(st.last5, true);
  $("gain").textContent = fmt(st.gain, true);
  $("mesohr").textContent = st.mesos !== null && st.mesos !== undefined ? fmt(st.meso_hr) : "—";
  $("mesogain").textContent = st.mesos !== null && st.mesos !== undefined ? fmt(st.meso_gain, true) : "—";
  $("mesohint").style.display = st.mesos === null || st.mesos === undefined ? "" : "none";
  $("train").textContent = hms(st.train_s);
  $("levels").textContent = st.levels || 0;
  drawChart(st.series || []);
  if (mp.id && mapLoadedFor !== mp.id) loadDrops();
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

function drawChart(pts) {
  const c = $("chart"), g = c.getContext("2d"), W = c.width, H = c.height;
  g.clearRect(0,0,W,H);
  g.strokeStyle = "#e3eef6"; g.lineWidth = 1;
  for (let i = 1; i < 4; i++) { g.beginPath(); g.moveTo(0, H*i/4); g.lineTo(W, H*i/4); g.stroke(); }
  if (pts.length < 2) { g.fillStyle = "#9aa9b8"; g.font = "13px Segoe UI"; g.fillText("Chart appears after a minute of training", 12, H/2); return; }
  const t0 = pts[0][0], t1 = pts[pts.length-1][0] || 1, v1 = Math.max(1, ...pts.map(p => p[1]));
  const X = t => 8 + (W-16) * (t - t0) / Math.max(1, t1 - t0), Y = v => H - 10 - (H-24) * v / v1;
  const grad = g.createLinearGradient(0,0,0,H); grad.addColorStop(0,"rgba(124,199,239,.45)"); grad.addColorStop(1,"rgba(124,199,239,0)");
  g.beginPath(); g.moveTo(X(pts[0][0]), H);
  pts.forEach(p => g.lineTo(X(p[0]), Y(p[1]))); g.lineTo(X(pts[pts.length-1][0]), H); g.closePath();
  g.fillStyle = grad; g.fill();
  g.beginPath(); pts.forEach((p,i) => i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1])));
  g.strokeStyle = "#3a9fd6"; g.lineWidth = 2.5; g.stroke();
  g.fillStyle = "#6b7a8c"; g.font = "bold 12px Segoe UI"; g.fillText(fmt(v1, true), 12, 16);
}

async function showPicker() {
  $("picker").style.display = "flex";
  $("mapq").focus();
  if (!maps.length) {
    $("drops").textContent = "Loading MeowDB map list…";
    const r = await fetch("/api/maps").then(r => r.json()).catch(() => ({error: "offline"}));
    if (r.error) { $("drops").textContent = "Couldn't reach MeowDB: " + r.error; return; }
    maps = r.maps;
    $("maplist").innerHTML = maps.map(m => `<option value="${esc(m.name)}${m.street ? " — " + esc(m.street) : ""}">`).join("");
    $("drops").textContent = "Type to search, then press Use.";
  }
}
async function pickMap() {
  const q = $("mapq").value.trim().toLowerCase();
  const m = maps.find(m => (m.name + (m.street ? " — " + m.street : "")).toLowerCase() === q)
         || maps.find(m => m.name.toLowerCase().includes(q.split(" — ")[0]));
  if (!m) { $("drops").textContent = "No map matches that name."; return; }
  $("picker").style.display = "none";
  mapLoadedFor = null;
  await api("map", {id: m.id, name: m.name});
}
async function loadDrops() {
  const id = S.map.id; mapLoadedFor = id;
  $("drops").textContent = "Loading monsters and drops…";
  const r = await fetch("/api/mapinfo").then(r => r.json()).catch(() => ({error: "offline"}));
  if (r.loading) { mapLoadedFor = null; return; }          // still fetching: try again next refresh
  if (r.error) { $("drops").textContent = "Couldn't load from MeowDB: " + r.error; mapLoadedFor = null; return; }
  if (!r.monsters || !r.monsters.length) {
    $("drops").innerHTML = `No monsters listed for this map. <a class="link" target="_blank" href="${r.url}">Open on MeowDB</a>`; return; }
  $("drops").className = "";
  $("drops").innerHTML = r.monsters.map(m => `
    <div class="mon"><img src="${m.sprite}" alt="" onerror="this.style.visibility='hidden'">
      <div><h4><a class="link" style="font-size:15px;color:inherit" target="_blank" href="${m.url}">${esc(m.name || "Monster #" + m.id)}</a></h4>
      <a class="link" style="font-size:12px" target="_blank" href="${m.url}">Classic drops on MeowDB ↗</a></div></div>`).join("")
    + `<div class="hint"><a class="link" target="_blank" href="${r.url}">Full map page on MeowDB ↗</a></div>`;
}

async function loop() {
  try { S = await api("state"); render(); } catch (e) { $("status").textContent = "Tracker not running"; $("pill").className = "pill warn"; }
  setTimeout(loop, 1000);
}
loop();
</script>
</body>
</html>
"""
