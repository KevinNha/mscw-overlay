// Screen readers for the browser version: EXP / % from the status bar and mesos from the inventory.
// Same logic as readers.py (template matching on raw pixels), without Tesseract.
// A "frame" is {w, h, data} with RGBA bytes (an ImageData works).

import { EXP_GLYPHS, MESO_GLYPHS } from "./templates.js?0.40";

// ---------------------------------------------------------------- small image helpers
export function sub(fr, x0, y0, x1, y1) {            // crop [x0,x1) x [y0,y1)
  if (fr.sub) return fr.sub(x0, y0, x1, y1);         // canvas-backed frame in the browser
  x0 = Math.max(0, Math.floor(x0)); y0 = Math.max(0, Math.floor(y0));
  x1 = Math.min(fr.w, Math.floor(x1)); y1 = Math.min(fr.h, Math.floor(y1));
  const w = Math.max(0, x1 - x0), h = Math.max(0, y1 - y0);
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    const s = ((y0 + y) * fr.w + x0) * 4;
    data.set(fr.data.subarray(s, s + w * 4), y * w * 4);
  }
  return { w, h, data, x0, y0 };
}

function grayMin(fr) {                               // per-pixel min(R,G,B)
  const g = new Float32Array(fr.w * fr.h), d = fr.data;
  for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = Math.min(d[j], d[j + 1], d[j + 2]);
  return g;
}

function grayDark(fr) {                              // 255 - max(R,G,B): darkness of dark text
  const g = new Float32Array(fr.w * fr.h), d = fr.data;
  for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = 255 - Math.max(d[j], d[j + 1], d[j + 2]);
  return g;
}

function resizeBilinear(src, sw, sh, dw, dh) {       // float gray, area-aware when shrinking
  const out = new Float32Array(dw * dh);
  const sx = sw / dw, sy = sh / dh;
  const rx = Math.max(1, sx), ry = Math.max(1, sy);  // filter support (like PIL's antialiased bilinear)
  for (let y = 0; y < dh; y++) {
    const cy = (y + 0.5) * sy;
    const ya = Math.max(0, Math.floor(cy - ry)), yb = Math.min(sh - 1, Math.ceil(cy + ry));
    for (let x = 0; x < dw; x++) {
      const cx = (x + 0.5) * sx;
      const xa = Math.max(0, Math.floor(cx - rx)), xb = Math.min(sw - 1, Math.ceil(cx + rx));
      let acc = 0, wsum = 0;
      for (let yy = ya; yy <= yb; yy++) {
        const wy = Math.max(0, 1 - Math.abs(yy + 0.5 - cy) / ry);
        if (!wy) continue;
        for (let xx = xa; xx <= xb; xx++) {
          const wx = Math.max(0, 1 - Math.abs(xx + 0.5 - cx) / rx);
          if (!wx) continue;
          acc += src[yy * sw + xx] * wx * wy; wsum += wx * wy;
        }
      }
      out[y * dw + x] = wsum ? acc / wsum : 0;
    }
  }
  return out;
}

function boxResize(src, sw, sh, dw, dh) {            // plain area average
  const out = new Float32Array(dw * dh);
  for (let y = 0; y < dh; y++) {
    const ya = (y * sh) / dh, yb = ((y + 1) * sh) / dh;
    for (let x = 0; x < dw; x++) {
      const xa = (x * sw) / dw, xb = ((x + 1) * sw) / dw;
      let acc = 0, wsum = 0;
      for (let yy = Math.floor(ya); yy < Math.ceil(yb); yy++) {
        const wy = Math.min(yb, yy + 1) - Math.max(ya, yy);
        for (let xx = Math.floor(xa); xx < Math.ceil(xb); xx++) {
          const wx = Math.min(xb, xx + 1) - Math.max(xa, xx);
          acc += src[yy * sw + xx] * wx * wy; wsum += wx * wy;
        }
      }
      out[y * dw + x] = acc / wsum;
    }
  }
  return out;
}

function b64bytes(s) {
  if (typeof atob === "function") {
    const bin = atob(s), a = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
    return a;
  }
  return Uint8Array.from(Buffer.from(s, "base64"));
}

// ---------------------------------------------------------------- template matcher
class GlyphMatcher {
  constructor(G, dark = false) {
    this.dark = dark;
    this.TH = G.TH; this.TW = G.TW;
    const n = this.TH * this.TW, raw = b64bytes(G.data);
    this.labels = G.labels;
    this.N = G.labels.length;
    this.T = new Float32Array(this.N * n);
    for (let k = 0; k < this.N; k++) {
      let m = 0;
      for (let i = 0; i < n; i++) m += raw[k * n + i] / 255;
      m /= n;
      let nn = 0;
      for (let i = 0; i < n; i++) { const v = raw[k * n + i] / 255 - m; this.T[k * n + i] = v; nn += v * v; }
      nn = Math.sqrt(nn) + 1e-9;
      for (let i = 0; i < n; i++) this.T[k * n + i] /= nn;
    }
    this.classes = [...new Set(G.labels)].sort();
    this.zones = G.zones || {};
  }

  segments(gray, W, H, thr) {
    const runs = []; let s = null;
    for (let x = 0; x <= W; x++) {
      let ink = false;
      if (x < W) for (let y = 0; y < H; y++) if (gray[y * W + x] > thr) { ink = true; break; }
      if (ink && s === null) s = x;
      else if (!ink && s !== null) { runs.push([s, x]); s = null; }
    }
    return runs;
  }

  cell(gray, W, H, s, e) {
    const a = Math.max(0, s - 1), b = Math.min(W, e + 1), w = b - a;
    let mn = Infinity, mx = -Infinity;
    for (let y = 0; y < H; y++) for (let x = a; x < b; x++) { const v = gray[y * W + x]; if (v < mn) mn = v; if (v > mx) mx = v; }
    let c = new Float32Array(w * H);
    for (let y = 0; y < H; y++) for (let x = 0; x < w; x++) c[y * w + x] = (gray[y * W + a + x] - mn) / (mx - mn + 1e-9);
    let cw = w;
    if (H !== this.TH) {
      cw = Math.max(1, Math.round((w * this.TH) / H));
      c = resizeBilinear(c, w, H, cw, this.TH);
    }
    const out = new Float32Array(this.TH * this.TW);
    const ww = Math.min(this.TW, cw), off = Math.floor((this.TW - ww) / 2);
    for (let y = 0; y < this.TH; y++) for (let x = 0; x < ww; x++) out[y * this.TW + off + x] = c[y * cw + x];
    return out;
  }

  zoneVec(v) {
    const TH = this.TH, TW = this.TW;
    let c0 = -1, c1 = -1, r0 = -1, r1 = -1;
    for (let x = 0; x < TW; x++) for (let y = 0; y < TH; y++) if (v[y * TW + x] > 0.4) { if (c0 < 0) c0 = x; c1 = x; break; }
    if (c0 < 0) return new Float32Array(15);
    for (let y = 0; y < TH; y++) for (let x = c0; x <= c1; x++) if (v[y * TW + x] > 0.4) { if (r0 < 0) r0 = y; r1 = y; break; }
    const w = c1 - c0 + 1, h = r1 - r0 + 1, g = new Float32Array(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) g[y * w + x] = Math.round(v[(r0 + y) * TW + c0 + x] * 255) / 255;
    return boxResize(g, w, h, 3, 5);
  }

  classify(v) {
    const TH = this.TH, TW = this.TW, n = TH * TW;
    const best = {};
    for (const c of this.classes) best[c] = -Infinity;
    const S = new Float32Array(n);
    for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
      let m = 0;
      for (let y = 0; y < TH; y++) for (let x = 0; x < TW; x++) {
        const sy = y + dy, sx = x + dx;
        const val = sy >= 0 && sy < TH && sx >= 0 && sx < TW ? v[sy * TW + sx] : 0;
        S[y * TW + x] = val; m += val;
      }
      m /= n;
      let nn = 0;
      for (let i = 0; i < n; i++) { S[i] -= m; nn += S[i] * S[i]; }
      nn = Math.sqrt(nn) + 1e-9;
      for (let k = 0; k < this.N; k++) {
        let dot = 0; const o = k * n;
        for (let i = 0; i < n; i++) dot += S[i] * this.T[o + i];
        dot /= nn;
        const l = this.labels[k];
        if (dot > best[l]) best[l] = dot;
      }
    }
    const top = Object.keys(best).sort((a, b) => best[b] - best[a]);
    const cands = top.slice(0, 3).filter(k => best[top[0]] - best[k] < 0.04);
    let pick = top[0];
    if (cands.length > 1 && Object.keys(this.zones).length) {
      const zv = this.zoneVec(v);
      let bd = Infinity;
      for (const k of cands) {
        const z = this.zones[k]; if (!z) continue;
        let d = 0; for (let i = 0; i < 15; i++) d += Math.abs(zv[i] - z[i]);
        if (d < bd) { bd = d; pick = k; }
      }
    }
    return [pick, best[pick]];
  }

  read(fr, x0 = 0) {                                 // -> [text, worstScore]
    let W = fr.w, H = fr.h;
    let gray = this.dark ? grayDark(fr) : grayMin(fr);
    let thr = this.dark ? 110 : 130;
    if (this.dark) {
      // scaled-up windows (e.g. Retina Macs) draw the meso digits with grey, anti-aliased edges:
      // lower the ink threshold so those strokes stay connected
      let mx = 0;
      for (let i = 0; i < gray.length; i++) if (gray[i] > mx) mx = gray[i];
      thr = Math.min(110, Math.max(35, mx * 0.25));
    }
    if (this.dark) {                                 // trim to the rows that have ink
      let r0 = -1, r1 = -1;
      for (let y = 0; y < H; y++) { for (let x = 0; x < W; x++) if (gray[y * W + x] > thr) { if (r0 < 0) r0 = y; r1 = y; break; } }
      if (r0 < 0) return [null, 0];
      gray = gray.slice(r0 * W, (r1 + 1) * W); H = r1 - r0 + 1;
    }
    const runs = this.segments(gray, W, H, thr).filter(r => r[0] >= x0);
    if (!runs.length) return [null, 0];
    let out = "", worst = 1;
    for (const [s, e] of runs) {
      let r0 = -1, r1 = -1;
      for (let y = 0; y < H; y++) for (let x = s; x < e; x++) if (gray[y * W + x] > thr) { if (r0 < 0) r0 = y; r1 = y; break; }
      if (r0 >= 0 && r1 - r0 + 1 < 0.4 * H) { out += this.dark ? "," : "."; continue; }
      const [ch, sc] = this.classify(this.cell(gray, W, H, s, e));
      out += ch; worst = Math.min(worst, sc);
    }
    return [out, worst];
  }
}

let _exp = null, _meso = null;
const expGlyphs = () => (_exp ||= new GlyphMatcher(EXP_GLYPHS));
const mesoGlyphs = () => (_meso ||= new GlyphMatcher(MESO_GLYPHS, true));

// ---------------------------------------------------------------- connected components
function components(mask, w, h, minPx = 4) {
  const seen = new Uint8Array(w * h), boxes = [], stack = [];
  for (let i = 0; i < w * h; i++) {
    if (!mask[i] || seen[i]) continue;
    let x0 = w, x1 = -1, y0 = h, y1 = -1, n = 0;
    stack.push(i); seen[i] = 1;
    while (stack.length) {
      const p = stack.pop(), x = p % w, y = (p - x) / w;
      n++;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
      if (x > 0 && mask[p - 1] && !seen[p - 1]) { seen[p - 1] = 1; stack.push(p - 1); }
      if (x < w - 1 && mask[p + 1] && !seen[p + 1]) { seen[p + 1] = 1; stack.push(p + 1); }
      if (y > 0 && mask[p - w] && !seen[p - w]) { seen[p - w] = 1; stack.push(p - w); }
      if (y < h - 1 && mask[p + w] && !seen[p + w]) { seen[p + w] = 1; stack.push(p + w); }
    }
    if (n >= minPx) boxes.push({ x0, y0, x1, y1, n });
  }
  return boxes;
}

const isGreen = (d, j) => d[j + 1] > 100 && d[j + 1] - d[j] > 12 && d[j + 1] - d[j + 2] > 30;

// ---------------------------------------------------------------- EXP
// The status bar shows "EXP. 1,327 [77.33%]"; the brackets are green. Without OCR we find the
// bracket pair directly: two thin green strokes of text height, side by side, on the dark bar.
export function findBrackets(strip) {
  const { w, h, data } = strip, mask = new Uint8Array(w * h);
  for (let i = 0, j = 0; i < w * h; i++, j += 4) mask[i] = isGreen(data, j) ? 1 : 0;
  const comps = components(mask, w, h, 4).filter(c => {
    const cw = c.x1 - c.x0 + 1, ch = c.y1 - c.y0 + 1;
    return ch >= 6 && ch <= 80 && cw >= 1 && cw <= ch * 0.7 && c.n >= ch;
  });
  comps.sort((a, b) => a.x0 - b.x0);
  const found = [];
  for (let i = 0; i < comps.length; i++) for (let k = i + 1; k < comps.length; k++) {
    const a = comps[i], b = comps[k];
    const ha = a.y1 - a.y0 + 1, hb = b.y1 - b.y0 + 1;
    if (Math.abs(a.y0 - b.y0) > 2 || Math.abs(ha - hb) > 2) continue;
    const gap = b.x0 - a.x1;
    if (gap < 1.5 * ha || gap > 10 * ha) continue;
    // the rows just above the text are the grey status bar, not grass or sky
    const y = Math.max(0, Math.min(a.y0, b.y0) - 2);
    let dark = 0, tot = 0;
    for (let x = Math.max(0, a.x0 - 8 * ha); x <= b.x1; x++) {
      const j = (y * w + x) * 4; tot++;
      const mx = Math.max(data[j], data[j + 1], data[j + 2]), mn = Math.min(data[j], data[j + 1], data[j + 2]);
      if (mx < 160 && mx - mn < 30) dark++;          // the bar is dark grey (with a gradient), unlike sky or grass
    }
    if (dark / tot < 0.6) continue;
    // nothing green between them (the % text is white/yellow)
    let between = 0;
    for (const c of comps) if (c.x0 > a.x1 && c.x1 < b.x0 && c.y0 <= a.y1 && c.y1 >= a.y0) between++;
    if (between) continue;
    found.push({ l: [a.x0, a.x1], r: [b.x0, b.x1], y: [Math.min(a.y0, b.y0), Math.max(a.y1, b.y1)] });
  }
  // HP and MP use brackets too; EXP is the rightmost of the three, so try right to left
  return found.sort((p, q) => q.l[0] - p.l[0]);
}

export class ExpReader {
  constructor() { this.loc = null; this.lastConf = 0; this._sig = null; }

  // fr: the captured window (full frame). Returns [exp|null, pct] or null.
  read(fr) {
    if (this.loc) {                                  // look where it was last time first
      const { x0, y0, x1, y1 } = this.loc;
      const s = sub(fr, x0, y0, x1, y1);
      for (const br of findBrackets(s)) { const r = this.readPair(fr, br, s.x0, s.y0); if (r) return r; }
    }
    const s = sub(fr, 0, fr.h * 0.85, fr.w, fr.h);   // the status bar is at the bottom
    for (const br of findBrackets(s)) { const r = this.readPair(fr, br, s.x0, s.y0); if (r) return r; }
    this.loc = null;
    return null;
  }

  readPair(fr, br, ox, oy) {
    const L = [br.l[0] + ox, br.l[1] + ox], R = [br.r[0] + ox, br.r[1] + ox], Y = [br.y[0] + oy, br.y[1] + oy];
    const th = Y[1] - Y[0] + 1;
    // unchanged pixels -> unchanged numbers
    const region = sub(fr, L[0] - th * 8, Y[0], R[1] + 1, Y[1] + 1);
    const sig = quickSig(region);
    const key = `${L[0]},${Y[0]},${sig}`;
    if (this._sig && this._sig.key === key) { this.lastConf = this._sig.conf; return this._sig.val; }

    const gm = expGlyphs();
    // percent: between the brackets
    const [tp, s2] = gm.read(sub(fr, L[1] + 1, Y[0], R[0], Y[1] + 1));
    const m = tp && s2 > 0.6 ? tp.match(/^(\d{1,2})\.(\d{2})%$/) : null;
    if (!m) return null;
    const pct = parseFloat(`${m[1]}.${m[2]}`);
    if (pct >= 100) return null;
    // number: the text fields after the "EXP." label (the label has a dark outline, digits don't)
    const left = sub(fr, L[0] - th * 8, Y[0] - 1, L[0], Y[1] + 2);
    const fields = textFields(left, th);
    let lastLabel = -1;
    fields.forEach((f, i) => {
      let dark = 0, tot = 0;
      for (let y = 0; y < left.h; y++) for (let x = f[0]; x <= f[1]; x++) {
        const j = (y * left.w + x) * 4; tot++;
        if (Math.max(left.data[j], left.data[j + 1], left.data[j + 2]) < 35) dark++;
      }
      if (tot && dark / tot >= 0.03) lastLabel = i;
    });
    if (lastLabel < 0) return null;                  // no "EXP." label: these are the HP/MP brackets
    let digits = fields.slice(lastLabel + 1);
    if (digits.length && digits[0][0] <= 2) digits = digits.slice(1);
    let num = null, conf = s2;
    if (digits.length) {
      const band = sub(fr, L[0] - th * 8, Y[0], L[0], Y[1] + 1);
      const [tn, s1] = gm.read(band, Math.max(0, digits[0][0] - 1));
      const t = (tn || "").replace(/[.,]/g, "");
      if (!(t && s1 > 0.6 && /^\d+$/.test(t))) return null;
      num = parseInt(t, 10); conf = Math.min(s1, s2);
    }
    this.loc = { x0: L[0] - th * 10, y0: Y[0] - th, x1: R[1] + th * 2, y1: Y[1] + th };
    this.band = { x: L[0], y: Y[0], h: th, x1: R[1] };
    this.lastConf = conf;
    const val = [num, pct];
    this._sig = { key, val, conf };
    return val;
  }
}

function textFields(fr, th) {                        // bright text fields separated by wide gaps
  const { w, h, data } = fr, ink = new Array(w).fill(false);
  for (let x = 0; x < w; x++) {
    let n = 0;
    for (let y = 0; y < h; y++) { const j = (y * w + x) * 4; if (Math.min(data[j], data[j + 1], data[j + 2]) > 130) n++; }
    ink[x] = n >= 1;
  }
  const toks = []; let s = null;
  for (let x = 0; x <= w; x++) {
    const v = x < w && ink[x];
    if (v && s === null) s = x; else if (!v && s !== null) { toks.push([s, x - 1]); s = null; }
  }
  const gap = 0.25 * (th + 3), fields = [];
  for (const t of toks) {
    if (fields.length && t[0] - fields[fields.length - 1][1] < gap) fields[fields.length - 1][1] = t[1];
    else fields.push([t[0], t[1]]);
  }
  return fields;
}

function quickSig(fr) {                              // coarse 48x8 brightness signature
  const out = []; const W = 48, H = 8;
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const sx = Math.floor(((x + 0.5) * fr.w) / W), sy = Math.floor(((y + 0.5) * fr.h) / H);
    const j = (sy * fr.w + sx) * 4;
    out.push((fr.data[j] + fr.data[j + 1] + fr.data[j + 2]) >> 4);
  }
  return out.join(",");
}

// ---------------------------------------------------------------- mesos (inventory window)
export class MesoReader {
  constructor() { this.box = null; this.sig = null; this.searchT = 0; this.miss = null; }

  readField(field) {
    const [t, s] = mesoGlyphs().read(field);
    if (t && s > 0.65 && /^\d{1,3}(,\d{3})*$/.test(t)) return parseInt(t.replace(/,/g, ""), 10);
    return null;
  }

  // fr: full frame; half: the same frame at half size (for the search). Returns mesos or null.
  read(fr, getHalf, now) {
    this.miss = null;
    if (this.box) {
      const f = sub(fr, ...this.box);
      let white = 0;
      for (let j = 0; j < f.data.length; j += 4) if (Math.min(f.data[j], f.data[j + 1], f.data[j + 2]) > 232) white++;
      if (f.w && white / (f.w * f.h) > 0.35) {
        const sig = quickSig(f);
        if (this.sig && this.sig.sig === sig) return this.sig.val;
        const v = this.readField(f);
        if (v !== null) { this.sig = { sig, val: v }; return v; }
        this.miss = "box found but digits unreadable";
      } else this.miss = "inventory closed or covered";
      this.box = null;
    }
    if (now - this.searchT < 500) return null;      // full search at most twice a second
    this.searchT = now;
    const v = this.find(fr, getHalf());
    if (v === null && !this.miss) this.miss = "no meso box on screen";
    return v;
  }

  find(fr, half) {
    const { w, h, data } = half, coin = new Uint8Array(w * h);
    for (let i = 0, j = 0; i < w * h; i++, j += 4) {
      const r = data[j], g = data[j + 1], b = data[j + 2];
      coin[i] = r > 170 && g > 110 && b < 90 && r - b > 120 ? 1 : 0;
    }
    for (const c of components(coin, w, h, 6)) {
      const cw = c.x1 - c.x0 + 1, ch = c.y1 - c.y0 + 1;
      if (!(ch >= 3 && ch <= 30 && cw / ch >= 0.6 && cw / ch <= 1.6)) continue;
      const fy0 = c.y0 * 2, fy1 = c.y1 * 2 + 2, sx0 = (c.x1 + 1) * 2;
      const strip = sub(fr, sx0, fy0, Math.min(fr.w, sx0 + ch * 2 * 40), fy1);
      if (strip.w < ch * 10) continue;
      const wfrac = new Float32Array(strip.w);
      for (let x = 0; x < strip.w; x++) {
        let n = 0;
        for (let y = 0; y < strip.h; y++) { const j = (y * strip.w + x) * 4; if (Math.min(strip.data[j], strip.data[j + 1], strip.data[j + 2]) > 225) n++; }
        wfrac[x] = n / strip.h;
      }
      let st = null;
      for (let i = 0; i < Math.min(ch * 6, wfrac.length - ch * 2); i++) {
        let ok = true;
        for (let k = i; k < i + ch * 2; k++) if (wfrac[k] <= 0.6) { ok = false; break; }
        if (ok) { st = i; break; }
      }
      if (st === null) continue;
      let end = st;
      for (let i = st; i < wfrac.length - 4; i++) {
        if (wfrac[i] < 0.05 && wfrac[i + 1] < 0.05 && wfrac[i + 2] < 0.05 && wfrac[i + 3] < 0.05) break;
        end = i;
      }
      if (end - st < ch * 10) continue;
      const box = [sx0 + st + 2, fy0, sx0 + end, fy1];
      const f = sub(fr, ...box);
      const v = this.readField(f);
      if (v !== null) { this.box = box; this.sig = { sig: quickSig(f), val: v }; return v; }
    }
    return null;
  }
}
export const _dbg = { expGlyphs, mesoGlyphs, grayMin };
