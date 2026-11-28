r"""
MapleStory Classic EXP overlay (screen-reading only).

What it does:
  - Finds the MapleStory window by its title, screenshots ONLY the bottom
    strip of that window, and OCRs the "EXP 1234 [12.34%]" text.
  - Shows EXP/hour, %/hour, time to level, and session gain in a small
    always-on-top window.

What it does NOT do:
  - No memory reading, no DLL injection, no input sent to the game,
    no reading/writing of game files, no network traffic.

Resolution-independent: the EXP label is located by OCR inside the game
window's bottom strip, and its position is stored as a fraction of the
window size. If the window is resized, it re-locates automatically.

Packaged builds (Windows .exe / Mac .app) include Tesseract - nothing to install.
Running from source: pip install -r requirements.txt, plus Tesseract
(Windows: https://github.com/UB-Mannheim/tesseract/wiki, Mac: brew install tesseract).

Game must be in windowed or borderless-windowed mode.
Controls: drag to move, right-click for menu (reset / recalibrate / quit).
"""

import asyncio
import ctypes
import os
import queue
import shutil
import sys
import re
import threading
import time
import tkinter as tk
from collections import deque

from PIL import Image, ImageFilter, ImageGrab

POLL_SECONDS = 1.5
GLYPH_H = 64
TEXT_H_FRAC = 0.016            # status-bar text height / window height
RATE_WINDOW_SECONDS = 600        # "recent" rate uses the last 10 minutes
WINDOW_TITLE_HINT = "MapleStory"
STRIP_FRACTION = 0.07            # bottom 7% of the game window holds the status bar


# ---------------------------------------------------------------- game window
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

if IS_WIN:
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # physical pixels
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def _is_game_title(title):
    t = (title or "").lower()
    return WINDOW_TITLE_HINT.lower() in t and "overlay" not in t


def _find_rect_windows():
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if _is_game_title(buf.value):
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    rects = []
    for hwnd in found:
        r = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        pt = wt.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        rects.append((pt.x, pt.y, pt.x + r.right, pt.y + r.bottom))
    return rects


def _find_rect_mac():
    # Needs Screen Recording permission (System Settings > Privacy & Security).
    from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                        kCGWindowListExcludeDesktopElements, kCGWindowListOptionOnScreenOnly)
    wins = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID) or []
    rects = []
    for w in wins:
        if w.get("kCGWindowLayer", 0) != 0:
            continue
        if _is_game_title(w.get("kCGWindowName")) or _is_game_title(w.get("kCGWindowOwnerName")):
            b = w["kCGWindowBounds"]
            x, y, bw, bh = int(b["X"]), int(b["Y"]), int(b["Width"]), int(b["Height"])
            rects.append((x, y, x + bw, y + bh))
    return rects


def find_game_client_rect():
    """Return (left, top, right, bottom) of the game window in screen coords, or None."""
    rects = _find_rect_windows() if IS_WIN else _find_rect_mac() if IS_MAC else []
    rects = [r for r in rects if (r[2] - r[0]) > 200 and (r[3] - r[1]) > 200]
    return max(rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if rects else None


def grab(rect):
    if IS_WIN:
        return ImageGrab.grab(bbox=rect, all_screens=True)
    return ImageGrab.grab(bbox=rect)


# ---------------------------------------------------------------- OCR backends
class OcrBackend:
    def words(self, img):
        """Return list of (text, x, y, w, h)."""
        raise NotImplementedError

    def line(self, img):
        return " ".join(w[0] for w in self.words(img))


class WindowsOcr(OcrBackend):
    def __init__(self):
        try:
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
            from winrt.windows.storage.streams import DataWriter
        except ImportError:
            from winsdk.windows.media.ocr import OcrEngine
            from winsdk.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
            from winsdk.windows.storage.streams import DataWriter
        self.SoftwareBitmap, self.Fmt, self.Alpha, self.DataWriter = SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode, DataWriter
        self.engine = OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise RuntimeError("No Windows OCR language installed")
        self.loop = asyncio.new_event_loop()

    def words(self, img):
        img = img.convert("RGBA")
        dw = self.DataWriter()
        dw.write_bytes(bytearray(img.tobytes()))
        sb = self.SoftwareBitmap.create_copy_from_buffer(
            dw.detach_buffer(), self.Fmt.RGBA8, img.width, img.height, self.Alpha.STRAIGHT)
        res = self.loop.run_until_complete(self.engine.recognize_async(sb))
        out = []
        for line in res.lines:
            for w in line.words:
                r = w.bounding_rect
                out.append((w.text, int(r.x), int(r.y), int(r.width), int(r.height)))
        return out


def _resource_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _find_tesseract():
    exe = "tesseract.exe" if IS_WIN else "tesseract"
    bundled = os.path.join(_resource_dir(), "tesseract")
    if os.path.exists(os.path.join(bundled, exe)):
        os.environ["TESSDATA_PREFIX"] = os.path.join(bundled, "tessdata")
        return os.path.join(bundled, exe)
    for c in (shutil.which("tesseract"),
              r"C:\Program Files\Tesseract-OCR\tesseract.exe",
              "/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"):
        if c and os.path.exists(c):
            return c
    return None


class TesseractOcr(OcrBackend):
    def __init__(self):
        import pytesseract
        cmd = _find_tesseract()
        if not cmd:
            raise RuntimeError("Tesseract not found")
        pytesseract.pytesseract.tesseract_cmd = cmd
        pytesseract.get_tesseract_version()
        self.t = pytesseract

    def words(self, img):
        d = self.t.image_to_data(img, config="--psm 11", output_type=self.t.Output.DICT)
        return [(t, d["left"][i], d["top"][i], d["width"][i], d["height"][i])
                for i, t in enumerate(d["text"]) if t.strip()]

    def line(self, img):
        return self.t.image_to_string(img, config="--psm 7 -c tessedit_char_whitelist=0123456789.,%")


def make_backend():
    errors = []
    for cls in ((TesseractOcr, WindowsOcr) if IS_WIN else (TesseractOcr,)):
        try:
            return cls()
        except Exception as e:
            errors.append(f"{cls.__name__}: {e}")
    raise RuntimeError("No OCR engine available.\n" + "\n".join(errors))


# ---------------------------------------------------------------- EXP reading
def binarize(img, target_h=40, thresh=140):
    """Scale to a fixed text height and keep only bright text (black on white)."""
    from PIL import ImageChops
    scale = target_h / img.height
    img = img.convert("RGB").resize((max(1, int(img.width * scale)), target_h), Image.LANCZOS)
    r, g, b = img.split()
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)
    return darkest.point(lambda v: 0 if v > thresh else 255)


def split_fields(b):
    """Split binarized text into fields separated by wide gaps -> [(x0, x1), ...]."""
    W, H = b.size
    px = b.load()
    ink = [sum(1 for y in range(H) if px[x, y] == 0) > 2 for x in range(W)]
    toks, start = [], None
    for x, v in enumerate(ink + [False]):
        if v and start is None:
            start = x
        elif not v and start is not None:
            toks.append([start, x - 1])
            start = None
    # drop a leftover "." from the "EXP." label
    if len(toks) > 1 and toks[0][1] - toks[0][0] < 0.3 * H and toks[1][0] - toks[0][1] >= 0.15 * H:
        toks = toks[1:]
    fields = []
    for t in toks:
        if fields and t[0] - fields[-1][1] < 0.25 * H:
            fields[-1][1] = t[1]
        else:
            fields.append(list(t))
    if len(fields) < 2:
        return fields
    # percent part: merge following fields that are still close (e.g. a split decimal point)
    pct = fields[1]
    for f in fields[2:]:
        if f[0] - pct[1] < 0.5 * H:
            pct[1] = f[1]
        else:
            break
    return [fields[0], pct]


FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "S": "5", "s": "5", "l": "1",
                     "I": "1", "|": "1", "Z": "2", "z": "2", "B": "8", "g": "9"})


class ExpReader:
    def __init__(self, ocr):
        self.ocr = ocr
        self.anchor = None      # (fx, fy, fw, fh) of the number region, fractions of window
        self.anchor_size = None

    def candidates(self, win_img):
        """Find every OCR word starting with 'EXP' in the bottom strip -> anchors."""
        W, H = win_img.size
        y0 = int(H * (1 - STRIP_FRACTION))
        strip = win_img.crop((0, y0, W, H))
        # normalize so label text is ~30px tall whatever the resolution;
        # cap width (Windows OCR rejects images wider than ~2600px)
        s = min(2000 / H, 2590 / W)
        words = self.ocr.words(strip.resize((int(strip.width * s), int(strip.height * s)), Image.LANCZOS))
        out = []
        th = TEXT_H_FRAC * H                      # expected label text height (UI scales with window)
        for text, x, y, w, h in words:
            if text.upper().startswith("EXP"):
                x, cy = x / s, (y + h / 2) / s + y0   # trust left edge + vertical center only
                for dx in (1.9, 2.2, 1.6):            # where the number starts, in text heights
                    out.append(((x + dx * th) / W, (cy - th * 0.7) / H, (th * 7.5) / W, (th * 1.4) / H))
        return out

    def read_at(self, win_img, anchor):
        W, H = win_img.size
        fx, fy, fw, fh = anchor
        crop = win_img.crop((int(fx * W), int(fy * H), int((fx + fw) * W), int((fy + fh) * H)))
        b = binarize(crop)
        f = split_fields(b)
        if len(f) < 2:
            return None
        parts = []
        for x0, x1 in f:
            g = b.crop((x0, 0, x1 + 1, b.height))
            bbox = g.point(lambda v: 255 - v).getbbox()
            if bbox:
                g = g.crop(bbox)
            sc = GLYPH_H / g.height                     # normalize glyph height
            g = g.resize((max(1, int(g.width * sc)), GLYPH_H), Image.LANCZOS).point(lambda v: 0 if v < 128 else 255)
            g = g.filter(ImageFilter.MinFilter(3))       # join the dot-matrix pixels of the game font
            pad = Image.new("L", (g.width + GLYPH_H, GLYPH_H * 2), 255)
            pad.paste(g, (GLYPH_H // 2, GLYPH_H // 2))
            parts.append(self.ocr.line(pad).translate(FIX))
        num = re.sub(r"[^0-9]", "", parts[0])
        m = re.search(r"(\d{1,2})[.,](\d{1,2})", parts[1])
        if not num or not m:
            return None
        pct = float(f"{m.group(1)}.{m.group(2)}")
        if pct >= 100:
            return None
        return int(num), pct

    def read(self, win_img):
        size = win_img.size
        if self.anchor is not None and self.anchor_size == size:
            return self.read_at(win_img, self.anchor)
        for a in self.candidates(win_img):
            r = self.read_at(win_img, a)
            if r:
                self.anchor, self.anchor_size = a, size
                return r
        return None


# ---------------------------------------------------------------- stats
class Tracker:
    def __init__(self):
        self.reset()

    def reset(self):
        self.start = time.time()
        self.last = None            # (exp, pct)
        self.req = None             # estimated EXP needed for current level
        self.total_gain = 0
        self.total_pct = 0.0
        self.levels = 0
        self.hist = deque()         # (t, cumulative_gain, cumulative_pct)
        self.rejects = 0

    def _update_req(self, exp, pct):
        if pct >= 1.0:              # low % gives a poor estimate
            est = exp / (pct / 100)
            self.req = est if self.req is None else 0.7 * self.req + 0.3 * est

    def feed(self, exp, pct):
        ok = self._feed(exp, pct)
        if ok:
            self.rejects = 0
        else:
            self.rejects += 1
            if self.rejects >= 5:   # baseline was probably a misread: re-anchor, keep totals
                self.last, self.req, self.rejects = (exp, pct), None, 0
                self._update_req(exp, pct)
        return ok

    def _feed(self, exp, pct):
        now = time.time()
        if self.last is None:
            self.last = (exp, pct)
            self._update_req(exp, pct)
            self.hist.append((now, 0, 0.0))
            return True
        pe, pp = self.last
        if pct + 50 < pp and exp < pe:                      # level up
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
            if self.req and abs(dp) > 0.05:
                if abs(de / self.req * 100 - dp) > max(0.2, abs(dp) * 0.5):
                    return False
            if dp > 30 or dp < -15:       # bigger than any real gain/death penalty
                return False
            self.total_gain += de
            self.total_pct += dp
        self.last = (exp, pct)
        self._update_req(exp, pct)
        self.hist.append((now, self.total_gain, self.total_pct))
        while self.hist and now - self.hist[0][0] > RATE_WINDOW_SECONDS:
            self.hist.popleft()
        return True

    def stats(self):
        now = time.time()
        elapsed = max(1, now - self.start)
        s = {"elapsed": elapsed, "gain": self.total_gain, "levels": self.levels,
             "exp": self.last[0] if self.last else None,
             "pct": self.last[1] if self.last else None}
        if len(self.hist) >= 2 and self.hist[-1][0] - self.hist[0][0] >= 30:
            t0, g0, p0 = self.hist[0]
            t1, g1, p1 = self.hist[-1]
            span = t1 - t0
            s["exp_hr"] = (g1 - g0) / span * 3600
            s["pct_hr"] = (p1 - p0) / span * 3600
        else:
            s["exp_hr"] = self.total_gain / elapsed * 3600
            s["pct_hr"] = self.total_pct / elapsed * 3600
        s["avg_exp_hr"] = self.total_gain / elapsed * 3600
        if self.last and s["pct_hr"] > 0:
            s["ttl"] = (100 - self.last[1]) / s["pct_hr"] * 3600
        return s


# ---------------------------------------------------------------- worker
def worker(out_q, ctrl_q):
    try:
        reader = ExpReader(make_backend())
    except Exception as e:
        out_q.put(("error", str(e)))
        return
    tracker = Tracker()
    fails = 0
    prev = None
    while True:
        try:
            while True:
                cmd = ctrl_q.get_nowait()
                if cmd == "reset":
                    tracker.reset()
                elif cmd == "recal":
                    reader.anchor = None
                elif cmd == "quit":
                    return
        except queue.Empty:
            pass

        rect = find_game_client_rect()
        if not rect:
            out_q.put(("status", "MapleStory window not found" +
                          ("\n(Mac: allow Screen Recording for this app)" if IS_MAC else "")))
            time.sleep(POLL_SECONDS)
            continue
        try:
            img = grab(rect)
            r = reader.read(img)
        except Exception as e:
            r = None
            out_q.put(("status", f"capture error: {e}"))
        if r and r == prev:               # need 2 identical reads in a row (filters OCR flukes)
            fails = 0
            tracker.feed(*r)
            out_q.put(("stats", tracker.stats()))
        elif not r:
            fails += 1
            if fails >= 5:
                reader.anchor = None      # re-locate the EXP label
                out_q.put(("status", "Can't read EXP bar (is it covered?)"))
        prev = r
        time.sleep(POLL_SECONDS)


# ---------------------------------------------------------------- UI
def fmt_num(n):
    if n is None:
        return "-"
    n = float(n)
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(n) >= div:
            return f"{n / div:.2f}{unit}"
    return f"{n:,.0f}"


def fmt_time(sec):
    if sec is None or sec != sec or sec > 999 * 3600:
        return "-"
    sec = int(sec)
    h, m = divmod(sec // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {sec % 60:02d}s"


class Overlay:
    def __init__(self):
        self.out_q, self.ctrl_q = queue.Queue(), queue.Queue()
        self.root = root = tk.Tk()
        root.title("EXP Tracker Overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.85)
        root.configure(bg="#111")
        self.label = tk.Label(root, text="Starting...", font=("Consolas", 10), fg="#f5f5f5",
                              bg="#111", justify="left", padx=10, pady=6)
        self.label.pack()
        root.geometry("+40+40")

        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="Reset session", command=lambda: self.ctrl_q.put("reset"))
        self.menu.add_command(label="Recalibrate", command=lambda: self.ctrl_q.put("recal"))
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.quit)

        for w in (root, self.label):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._drag)
            for btn in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):   # Mac right-click variants
                w.bind(btn, lambda e: self.menu.tk_popup(e.x_root, e.y_root))

        threading.Thread(target=worker, args=(self.out_q, self.ctrl_q), daemon=True).start()
        root.after(300, self.poll)

    def _start_drag(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def quit(self):
        self.ctrl_q.put("quit")
        self.root.destroy()

    def poll(self):
        try:
            while True:
                kind, data = self.out_q.get_nowait()
                if kind == "stats":
                    s = data
                    self.label.config(fg="#f5f5f5", text=(
                        f"EXP        {fmt_num(s['exp'])}  ({s['pct']:.2f}%)\n"
                        f"EXP/hr     {fmt_num(s['exp_hr'])}   (avg {fmt_num(s['avg_exp_hr'])})\n"
                        f"%/hr       {s['pct_hr']:.2f}%\n"
                        f"Level in   {fmt_time(s.get('ttl'))}\n"
                        f"Session    +{fmt_num(s['gain'])}  {s['levels']} lvl  {fmt_time(s['elapsed'])}"))
                elif kind == "status":
                    self.label.config(fg="#ffb347", text=data)
                elif kind == "error":
                    self.label.config(fg="#ff6b6b", text=data)
        except queue.Empty:
            pass
        self.root.after(500, self.poll)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Overlay().run()
