"""Session maths: EXP/mesos gained, rates, time to level, training time, start/stop."""

import time
from collections import deque

RATE_WINDOW_SECONDS = 1800      # EXP/h and mesos/h use the last 30 minutes of training
LAST_GAIN_SECONDS = 300         # "last 5 min" figure
SERIES_STEP = 20                # chart point every 20 s of training
SERIES_MAX = 360                # = 2 hours of chart


def _build_exp_table():
    """EXP needed from level L to L+1 in MapleStory Classic World (MeowDB's published formulas)."""
    table = {}
    for lv in range(1, 6):
        table[lv] = (lv * lv // 2 + 15) * lv
    for lv in range(6, 51):
        q = lv * lv // 3
        table[lv] = (q + 19) * q
    for lv in range(51, 90):                         # trunc(previous x 1.0548)
        table[lv] = table[lv - 1] * 10548 // 10000
    for lv in range(90, 100):                        # trunc(previous x 2.1); level cap is 100
        table[lv] = table[lv - 1] * 21 // 10
    return table


EXP_TABLE = _build_exp_table()


def exp_needed(level):
    return EXP_TABLE.get(level)


def level_from_exp(exp, pct):
    """Work out the level from the status bar alone: EXP / % gives the level's EXP requirement,
    which is different for every level. Returns None when the % is too small to tell levels apart."""
    if exp is None or pct is None or pct < 0.2 or exp <= 0:
        return None
    lo = exp / ((pct + 0.01) / 100)                 # the % is shown to 2 decimals
    hi = exp / (max(pct - 0.01, 0.001) / 100)
    hits = [lv for lv, need in EXP_TABLE.items() if lo * 0.998 <= need <= hi * 1.002]
    return hits[0] if len(hits) == 1 else None


class Tracker:
    def __init__(self):
        self.reset()

    def reset(self):
        self.running = True
        self.train_s = 0.0          # training time (only counts while running)
        self._tick = time.time()
        self.last = None            # (exp, pct)
        self.req = None             # estimated EXP needed for the current level
        self.total_gain = 0
        self.total_pct = 0.0
        self.levels = 0
        self.hist = deque()         # (train_s, cumulative_gain, cumulative_pct, cumulative_mesos)
        self.rejects = 0
        self.virtual = False
        self.meso_last = None
        self._mh, self._mrep, self._gap_pending = [], 0, False
        self.meso_gain = 0
        self.meso_now = None
        self.series = []            # (train_s, cumulative_gain)

    # ---- clock / start-stop
    def _advance(self):
        now = time.time()
        if self.running:
            self.train_s += now - self._tick
        self._tick = now

    def start(self):
        self._advance()
        if not self.running:
            self.running = True
            self.last = None        # re-baseline: nothing gained while stopped counts
            self.meso_last, self._mh, self._mrep = None, [], 0
            self.hist.clear()

    def stop(self):
        self._advance()
        # count a pickup that was read the same way twice but not yet confirmed by the filter
        if self.meso_last is not None and self._mh and self.meso_now == self._mh[-1] and self._mrep >= 1:
            d = self.meso_now - self.meso_last
            if 0 < d <= max(10_000, self.meso_last * 0.02):
                self.meso_gain += d
                self.meso_last = self.meso_now
        self.running = False

    # ---- EXP
    def _update_req(self, exp, pct):
        if pct >= 1.0:              # low % gives a poor estimate
            est = exp / (pct / 100)
            self.req = est if self.req is None else 0.7 * self.req + 0.3 * est

    def feed(self, exp, pct):
        self._advance()
        if exp is None:                  # only the % is visible (high levels)
            if not self.virtual:
                self.last, self.req, self.hist = None, None, deque()
            self.virtual = True
            exp = int(round(pct * 1000))
        elif self.virtual:               # real numbers again: start over from here
            self.virtual = False
            self.last, self.req, self.hist = None, None, deque()
        if not self.running:
            self.last = (exp, pct)  # keep display current while stopped
            return True
        ok = self._feed(exp, pct)
        if ok:
            self.rejects = 0
        else:
            self.rejects += 1
            if self.rejects >= 3:   # baseline was probably a misread: re-anchor, keep totals
                self.last, self.req, self.rejects = (exp, pct), None, 0
                self._update_req(exp, pct)
        return ok

    def _feed(self, exp, pct):
        if self.last is None:
            self.last = (exp, pct)
            self._update_req(exp, pct)
            self._record()
            return True
        pe, pp = self.last
        if exp < pe and pct < pp - 15:                      # level up (a death costs at most ~10%)
            if self.req:
                self.total_gain += max(0, self.req - pe) + exp
            self.total_pct += (100 - pp) + pct
            self.levels += 1
            self.req = None
        else:
            de, dp = exp - pe, pct - pp
            # reject OCR glitches: EXP and % must move the same direction, plausibly
            if (de > 0) != (dp > 0) and abs(dp) >= 0.01:
                return False
            # cross-check EXP vs % only when numbers are big enough for the % rounding not to matter
            if self.req and self.req >= 2000 and abs(dp) > 0.05:
                if abs(de / self.req * 100 - dp) > max(0.2, abs(dp) * 0.5):
                    return False
            if dp > 30 or dp < -15:       # bigger than any real gain/death penalty
                return False
            self.total_gain += de
            self.total_pct += dp
        self.last = (exp, pct)
        self._update_req(exp, pct)
        self._record()
        return True

    # ---- mesos (from the inventory window, when it's open)
    def feed_mesos(self, value, after_gap=False):
        """Inventory meso readings -> session income.
        Raw readings go through a median of the last three different values, so a one-off
        misread (an 8 read as a 6, a dropped digit) never counts, up or down. A value that stays
        the same for a few rounds is confirmed on its own (no more pickups to compare with)."""
        self._advance()
        self.meso_now = value
        if not self.running:
            self.meso_last, self._mh, self._mrep = value, [value], 0
            return
        if self.meso_last is None:                    # starting balance: the same reading twice
            if self._mh and value == self._mh[-1]:
                self.meso_last, self._mh, self._mrep = value, [value], 0
            else:
                self._mh = [value]
            return
        if after_gap:
            self._mh = [self.meso_last]               # compare against the last confirmed balance only
        if value != self._mh[-1]:
            self._mh.append(value)
            self._mrep = 0
        else:
            self._mrep += 1
            if self._mrep == 1:                       # read the same twice in a row: confirm it
                self._mh.append(value)
        self._mh = self._mh[-3:]
        if len(self._mh) < 3:
            return
        filt = sorted(self._mh)[1]                    # median of the last three readings
        d = filt - self.meso_last
        if d == 0:
            return
        if d < 0 and -d < max(200, self.meso_last * 0.01):
            return                                    # tiny wobble from reading order, not spending
        if 0 < d <= max(10_000, self.meso_last * 0.02):
            self.meso_gain += d                       # pickups
        elif d > 0 and self._gap_pending and len(str(filt)) - len(str(self.meso_last)) <= 1:
            self.meso_gain += d                       # picked up while the inventory was closed
        # d < 0 (spent) or an implausible jump: start counting from the new balance
        self._gap_pending = False
        self.meso_last = filt
        self._record()

    def note_meso_gap(self):
        self._gap_pending = True

    def _record(self):
        t = self.train_s
        self.hist.append((t, self.total_gain, self.total_pct, self.meso_gain))
        while self.hist and t - self.hist[0][0] > RATE_WINDOW_SECONDS:
            self.hist.popleft()
        if not self.series or t - self.series[-1][0] >= SERIES_STEP:
            self.series.append((round(t), self.total_gain))
            if len(self.series) > SERIES_MAX:
                self.series = self.series[::2]

    def _since(self, seconds):
        if not self.hist:
            return 0, 0.0, 0, 0
        t1, g1, p1, m1 = self.hist[-1]
        base = next((h for h in self.hist if t1 - h[0] <= seconds), self.hist[0])
        return g1 - base[1], p1 - base[2], m1 - base[3], t1 - base[0]

    def stats(self):
        self._advance()
        tr = max(1.0, self.train_s)
        s = {"running": self.running, "train_s": self.train_s, "gain": self.total_gain,
             "levels": self.levels, "exp": self.last[0] if self.last else None,
             "pct": self.last[1] if self.last else None,
             "mesos": self.meso_now, "meso_gain": self.meso_gain}
        s["last5"] = self._since(LAST_GAIN_SECONDS)[0]
        g, p, mg, span = self._since(RATE_WINDOW_SECONDS)
        if span >= 30:
            s["exp_hr"], s["pct_hr"] = g / span * 3600, p / span * 3600
            s["meso_hr"] = mg / span * 3600
        else:
            s["exp_hr"] = self.total_gain / tr * 3600
            s["pct_hr"] = self.total_pct / tr * 3600
            s["meso_hr"] = self.meso_gain / tr * 3600
        s["window_min"] = max(1, round(min(span, RATE_WINDOW_SECONDS) / 60)) if span else 0
        s["ttl"] = (100 - self.last[1]) / s["pct_hr"] * 3600 if self.last and s["pct_hr"] > 0 else None
        s["exp_to_level"] = max(0, round(self.req - self.last[0])) if self.req and self.last else None
        if self.virtual:                 # EXP amounts unknown: only % based figures are meaningful
            s["exp"] = None
            for k in ("gain", "last5", "exp_hr", "exp_to_level"):
                s[k] = None
            s["pct_only"] = True
        s["series"] = self.series[-180:]
        return s
