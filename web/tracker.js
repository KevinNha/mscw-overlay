// Session maths (same rules as tracker.py): EXP/mesos gained, rates, time to level, start/stop.

const RATE_WINDOW = 1800, LAST_GAIN = 300, SERIES_STEP = 20, SERIES_MAX = 360;

export const EXP_TABLE = (() => {
  const t = {};
  for (let lv = 1; lv <= 5; lv++) t[lv] = (Math.floor((lv * lv) / 2) + 15) * lv;
  for (let lv = 6; lv <= 50; lv++) { const q = Math.floor((lv * lv) / 3); t[lv] = (q + 19) * q; }
  // big numbers above level 90 pass 2^53, so use BigInt for the integer maths
  let prev = BigInt(t[50]);
  for (let lv = 51; lv <= 89; lv++) { prev = (prev * 10548n) / 10000n; t[lv] = Number(prev); }
  for (let lv = 90; lv <= 99; lv++) { prev = (prev * 21n) / 10n; t[lv] = Number(prev); }
  return t;
})();

export const expNeeded = lv => EXP_TABLE[lv] ?? null;

export function levelFromExp(exp, pct) {
  if (exp == null || pct == null || pct < 0.2 || exp <= 0) return null;
  const lo = exp / ((pct + 0.01) / 100), hi = exp / (Math.max(pct - 0.01, 0.001) / 100);
  const hits = Object.keys(EXP_TABLE).map(Number).filter(lv => EXP_TABLE[lv] >= lo * 0.998 && EXP_TABLE[lv] <= hi * 1.002);
  return hits.length === 1 ? hits[0] : null;
}

const now = () => performance.now() / 1000;

export class Tracker {
  constructor() { this.reset(); }

  reset() {
    this.running = true; this.trainS = 0; this._tick = now();
    this.last = null; this.req = null; this.totalGain = 0; this.totalPct = 0; this.levels = 0;
    this.hist = []; this.rejects = 0; this.virtual = false;
    this.mesoLast = null; this._mh = []; this._mrep = 0; this._gapPending = false;
    this.mesoGain = 0; this.mesoNow = null; this.series = []; this._drop = null;
    this.events = this.events || [];
  }

  _advance() { const t = now(); if (this.running) this.trainS += t - this._tick; this._tick = t; }

  start() {
    this._advance();
    if (!this.running) {
      this.running = true; this.last = null;
      this.mesoLast = null; this._mh = []; this._mrep = 0; this.hist = [];
    }
  }

  stop() {
    this._advance();
    if (this.mesoLast != null && this._mh.length && this.mesoNow === this._mh[this._mh.length - 1] && this._mrep >= 1) {
      const d = this.mesoNow - this.mesoLast;
      if (d > 0 && d <= Math.max(10000, this.mesoLast * 0.02)) { this.mesoGain += d; this.mesoLast = this.mesoNow; }
    }
    this.running = false;
  }

  _updateReq(exp, pct) {
    if (pct >= 1) { const est = exp / (pct / 100); this.req = this.req == null ? est : 0.7 * this.req + 0.3 * est; }
  }

  feed(exp, pct) {
    this._advance();
    if (exp == null) {
      if (!this.virtual) { this.last = null; this.req = null; this.hist = []; }
      this.virtual = true; exp = Math.round(pct * 1000);
    } else if (this.virtual) { this.virtual = false; this.last = null; this.req = null; this.hist = []; }
    if (!this.running) { this.last = [exp, pct]; return true; }
    const ok = this._feed(exp, pct);
    if (ok) this.rejects = 0;
    else if (++this.rejects >= 3) { this.last = [exp, pct]; this.req = null; this.rejects = 0; this._updateReq(exp, pct); }
    return ok;
  }

  _feed(exp, pct) {
    if (!this.last) { this.last = [exp, pct]; this._updateReq(exp, pct); this._record(); return true; }
    const [pe, pp] = this.last;
    if (exp < pe && pct < pp - 15) {                  // level up
      if (this.req) this.totalGain += Math.max(0, this.req - pe) + exp;
      this.totalPct += 100 - pp + pct; this.levels++; this.req = null;
      this.leveledUp = true;
    } else {
      const de = exp - pe, dp = pct - pp;
      if ((de > 0) !== (dp > 0) && Math.abs(dp) >= 0.01) return false;
      if (this.req && this.req >= 2000 && Math.abs(dp) > 0.05 &&
          Math.abs((de / this.req) * 100 - dp) > Math.max(0.2, Math.abs(dp) * 0.5)) return false;
      if (dp > 30 || dp < -15) return false;
      this.totalGain += de; this.totalPct += dp;
    }
    this.last = [exp, pct]; this._updateReq(exp, pct); this._record();
    return true;
  }

  feedMesos(value, afterGap = false) {
    this._advance();
    this.mesoNow = value;
    if (!this.running) { this.mesoLast = value; this._mh = [value]; this._mrep = 0; return; }
    if (this.mesoLast == null) {
      if (this._mh.length && value === this._mh[this._mh.length - 1]) {
        this.mesoLast = value; this._mh = [value]; this._mrep = 0;
        this.log(`starting balance ${value.toLocaleString()}`);
      }
      else this._mh = [value];
      return;
    }
    if (afterGap) this._mh = [this.mesoLast];
    if (value !== this._mh[this._mh.length - 1]) { this._mh.push(value); this._mrep = 0; }
    else if (++this._mrep === 1) this._mh.push(value);
    this._mh = this._mh.slice(-3);
    if (this._mh.length < 3) return;
    const filt = [...this._mh].sort((a, b) => a - b)[1];
    const d = filt - this.mesoLast;
    if (d === 0) { this._drop = null; return; }
    if (d < 0 && -d < Math.max(200, this.mesoLast * 0.01)) return;
    // A big drop is usually a misread while the inventory opens or closes (digits half drawn).
    // Accepting it would make the real balance count as a huge "pickup" afterwards, so a drop
    // to under half the balance must hold steady for 3 seconds first.
    if (d < 0 && filt < this.mesoLast * 0.5) {
      const t = now();
      if (!this._drop || this._drop.val !== filt) { this._drop = { val: filt, since: t }; return; }
      if (t - this._drop.since < 3) return;
    }
    this._drop = null;
    let how;
    if (d > 0 && d <= Math.max(10000, this.mesoLast * 0.02)) { this.mesoGain += d; how = "counted"; }
    else if (d > 0 && this._gapPending && String(filt).length - String(this.mesoLast).length <= 1) { this.mesoGain += d; how = "counted (inventory was closed)"; }
    else how = d < 0 ? "spent - not counted" : "jump too big - not counted";
    this.log(`${this.mesoLast.toLocaleString()} → ${filt.toLocaleString()}: ${how}`);
    this._gapPending = false; this.mesoLast = filt; this._record();
  }

  log(msg) {
    const t = new Date().toLocaleTimeString();
    this.events.unshift(`${t}  ${msg}`);
    this.events.length = Math.min(this.events.length, 30);
  }

  noteMesoGap() { this._gapPending = true; }

  _record() {
    const t = this.trainS;
    this.hist.push([t, this.totalGain, this.totalPct, this.mesoGain]);
    while (this.hist.length && t - this.hist[0][0] > RATE_WINDOW) this.hist.shift();
    if (!this.series.length || t - this.series[this.series.length - 1][0] >= SERIES_STEP) {
      this.series.push([Math.round(t), this.totalGain]);
      if (this.series.length > SERIES_MAX) this.series = this.series.filter((_, i) => i % 2 === 0);
    }
  }

  _since(sec) {
    if (!this.hist.length) return [0, 0, 0, 0];
    const [t1, g1, p1, m1] = this.hist[this.hist.length - 1];
    const base = this.hist.find(h => t1 - h[0] <= sec) || this.hist[0];
    return [g1 - base[1], p1 - base[2], m1 - base[3], t1 - base[0]];
  }

  stats() {
    this._advance();
    const tr = Math.max(1, this.trainS);
    const s = { running: this.running, trainS: this.trainS, gain: this.totalGain, levels: this.levels,
      exp: this.last ? this.last[0] : null, pct: this.last ? this.last[1] : null,
      mesos: this.mesoNow, mesoGain: this.mesoGain, last5: this._since(LAST_GAIN)[0] };
    const [g, p, mg, span] = this._since(RATE_WINDOW);
    if (span >= 30) { s.expHr = (g / span) * 3600; s.pctHr = (p / span) * 3600; s.mesoHr = (mg / span) * 3600; }
    else { s.expHr = (this.totalGain / tr) * 3600; s.pctHr = (this.totalPct / tr) * 3600; s.mesoHr = (this.mesoGain / tr) * 3600; }
    s.windowMin = span ? Math.max(1, Math.round(Math.min(span, RATE_WINDOW) / 60)) : 0;
    s.ttl = this.last && s.pctHr > 0 ? ((100 - this.last[1]) / s.pctHr) * 3600 : null;
    if (this.virtual) { s.exp = null; s.gain = s.last5 = s.expHr = null; s.pctOnly = true; }
    s.series = this.series.slice(-180);
    return s;
  }
}
