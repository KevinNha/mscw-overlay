"""Screen readers for MapleStory Classic: finds the game window, screenshots it,
and OCRs the status bar (EXP, level, name/job), minimap (map name) and the
inventory meso field. Screen pixels only - never touches the game process or files."""

import ctypes
import os
import queue
import shutil
import sys
import re
import threading
import time
import traceback
from collections import deque

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageGrab

POLL_SECONDS = 1.5
GLYPH_H = 64
TEXT_H_FRAC = 0.016            # status-bar text height / window height
RATE_WINDOW_SECONDS = 1800       # EXP/h uses the last 30 minutes
LAST_GAIN_SECONDS = 300          # "last 5 min" gain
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
    _MAC_WIN.clear()
    me = os.getpid()
    for w in wins:
        # the game can move to a higher window layer while it's the active app, so don't require layer 0;
        # just skip menu-bar/system layers and our own overlay
        if not (0 <= w.get("kCGWindowLayer", 0) < 24) or w.get("kCGWindowOwnerPID") == me:
            continue
        owner, title = w.get("kCGWindowOwnerName") or "", w.get("kCGWindowName") or ""
        if "launcher" in (owner + " " + title).lower():   # the Nexon launcher is also called "MapleStory ..."
            continue
        if _is_game_title(title) or _is_game_title(owner):
            b = w["kCGWindowBounds"]
            x, y, bw, bh = int(b["X"]), int(b["Y"]), int(b["Width"]), int(b["Height"])
            rects.append((x, y, x + bw, y + bh))
            _MAC_WIN[(x, y, x + bw, y + bh)] = w.get("kCGWindowNumber")
            _MAC_INFO[w.get("kCGWindowNumber")] = (w.get("kCGWindowOwnerName"), w.get("kCGWindowName"))
    return _mac_pick(rects)


_MAC_INFO = {}
_MAC_PICK = {"key": None, "rects": []}


def mac_log(msg):
    try:
        d = os.path.join(os.path.expanduser("~"), ".mscw-tracker")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "overlay-mac.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def mac_log_windows():
    """Write every on-screen window (owner, title, layer, size) to the Mac log."""
    try:
        from Quartz import CGWindowListCopyWindowInfo, kCGNullWindowID, kCGWindowListOptionAll
        for w in CGWindowListCopyWindowInfo(kCGWindowListOptionAll, kCGNullWindowID) or []:
            b = w.get("kCGWindowBounds") or {}
            if b.get("Width", 0) < 200 or b.get("Height", 0) < 150:
                continue
            mac_log(f"  window {w.get('kCGWindowNumber')} owner={w.get('kCGWindowOwnerName')!r} "
                    f"title={w.get('kCGWindowName')!r} layer={w.get('kCGWindowLayer')} "
                    f"onscreen={w.get('kCGWindowIsOnscreen')} size={int(b.get('Width', 0))}x{int(b.get('Height', 0))}")
    except Exception as e:
        mac_log(f"window list failed: {e!r}")


def _mac_pick(rects):
    """Some Mac game wrappers add an extra, empty window with the same name while the game is focused.
    Keep only windows whose capture actually has a picture in it (checked once per set of windows)."""
    if len(rects) < 2:
        return rects
    key = tuple(sorted(_MAC_WIN.get(r) or 0 for r in rects))
    if key == _MAC_PICK["key"]:
        return _MAC_PICK["rects"]
    good = []
    for r in rects:
        wid = _MAC_WIN.get(r)
        sd = -1.0
        try:
            img = _grab_mac_window(wid)
            if img is not None:
                sd = float(np.asarray(img.resize((160, 90)).convert("L"), dtype=np.float32).std())
        except Exception:
            pass
        mac_log(f"window {wid} {_MAC_INFO.get(wid)} rect={r} contrast={sd:.1f}")
        if sd > 8:
            good.append(r)
    _MAC_PICK["key"], _MAC_PICK["rects"] = key, good or rects
    return _MAC_PICK["rects"]


_MAC_ACCESS = {"asked": False}


def mac_can_capture():
    """True when macOS allows us to read the screen. Asks once; never keeps capturing without permission
    (every blocked capture makes macOS show its permission prompt again)."""
    if not IS_MAC:
        return True
    try:
        from Quartz import CGPreflightScreenCaptureAccess, CGRequestScreenCaptureAccess
    except Exception:
        return True                                  # older macOS without these calls
    if CGPreflightScreenCaptureAccess():
        return True
    if not _MAC_ACCESS["asked"]:
        _MAC_ACCESS["asked"] = True
        CGRequestScreenCaptureAccess()               # shows the prompt once
    return False


_MAC_WIN = {}          # window rect -> macOS window number, for capturing just the game window
WINDOW_ONLY = [False]  # True when the last grab captured only the game window (our overlay can't be in it)


def _grab_mac_window(wid):
    """The game window alone, at full Retina resolution (Pillow's grab scales down to half and blurs the text)."""
    from Quartz import (CGWindowListCreateImage, CGRectNull, kCGWindowListOptionIncludingWindow,
                        kCGWindowImageBoundsIgnoreFraming, kCGWindowImageBestResolution,
                        CGImageGetWidth, CGImageGetHeight, CGImageGetBytesPerRow,
                        CGImageGetDataProvider, CGDataProviderCopyData)
    cg = CGWindowListCreateImage(CGRectNull, kCGWindowListOptionIncludingWindow, wid,
                                 kCGWindowImageBoundsIgnoreFraming | kCGWindowImageBestResolution)
    if cg is None:
        return None
    w, h, bpr = CGImageGetWidth(cg), CGImageGetHeight(cg), CGImageGetBytesPerRow(cg)
    if w < 200 or h < 200:
        return None
    data = bytes(CGDataProviderCopyData(CGImageGetDataProvider(cg)))
    return Image.frombuffer("RGBA", (w, h), data, "raw", "BGRA", bpr, 1).convert("RGB")


def find_game_client_rect():
    """Return (left, top, right, bottom) of the game window in screen coords, or None."""
    rects = _find_rect_windows() if IS_WIN else _find_rect_mac() if IS_MAC else []
    rects = [r for r in rects if (r[2] - r[0]) > 200 and (r[3] - r[1]) > 200]
    return max(rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if rects else None


def offscreen(rect):
    """True when part of the game window is outside the visible desktop (those pixels can't be read)."""
    try:
        if IS_WIN:
            gm = user32.GetSystemMetrics
            vx, vy, vw, vh = gm(76), gm(77), gm(78), gm(79)
        else:
            return False        # Mac captures the game window itself, so off-screen parts are still readable
        l, t, rr, b = rect
        return l < vx - 4 or t < vy - 4 or rr > vx + vw + 4 or b > vy + vh + 4
    except Exception:
        return False


def grab(rect):
    WINDOW_ONLY[0] = False
    if IS_WIN:
        return ImageGrab.grab(bbox=rect, all_screens=True)
    if IS_MAC and _MAC_WIN.get(tuple(rect)):
        try:
            img = _grab_mac_window(_MAC_WIN[tuple(rect)])
            if img is not None:
                WINDOW_ONLY[0] = True
                return img
        except Exception:
            traceback.print_exc()
    return ImageGrab.grab(bbox=rect)


# ---------------------------------------------------------------- OCR backends
class OcrBackend:
    modes = (None,)

    def words(self, img):
        """Return list of (text, x, y, w, h)."""
        raise NotImplementedError

    def line(self, img, mode=None):
        return " ".join(w[0] for w in self.words(img))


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

    modes = (7, 8)
    digit_modes = (10, 8)

    def line(self, img, mode=7):
        return self.t.image_to_string(img, config=f"--psm {mode} -c tessedit_char_whitelist=0123456789.,%")

    def text(self, img, lang="eng", psm=7):
        try:
            return self.t.image_to_string(img, lang=lang, config=f"--psm {psm}")
        except Exception:
            if lang != "eng":                        # language data missing -> English only
                return self.t.image_to_string(img, lang="eng", config=f"--psm {psm}")
            raise

    def langs(self):
        try:
            return set(self.t.get_languages(config=""))
        except Exception:
            return {"eng"}


def make_backend():
    errors = []
    for cls in (TesseractOcr,):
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


def split_fields(b, keep_all=False):
    """Split binarized text into fields separated by wide gaps -> [(x0, x1), ...]."""
    W, H = b.size
    px = b.load()
    # ignore rows that are mostly ink (gauge edges / borders), then count ink per column
    rows = [y for y in range(H) if sum(1 for x in range(W) if px[x, y] == 0) < 0.6 * W]
    ink = [sum(1 for y in rows if px[x, y] == 0) > 1 for x in range(W)]
    toks, start = [], None
    for x, v in enumerate(ink + [False]):
        if v and start is None:
            start = x
        elif not v and start is not None:
            toks.append([start, x - 1])
            start = None
    # drop a leftover "." from the "EXP." label
    if not keep_all and len(toks) > 1 and toks[0][1] - toks[0][0] < 0.3 * H and toks[1][0] - toks[0][1] >= 0.15 * H:
        toks = toks[1:]
    fields = []
    for t in toks:
        if fields and t[0] - fields[-1][1] < 0.25 * H:
            fields[-1][1] = t[1]
        else:
            fields.append(list(t))
    if keep_all or len(fields) < 2:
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


def _parse_int(t):
    d = re.sub(r"[^0-9]", "", t)
    return int(d) if d else None


def _parse_pct(t):
    m = re.search(r"(\d{1,2})[.,](\d{1,2})", t)
    if not m:
        return None
    v = float(f"{m.group(1)}.{m.group(2)}")
    return v if v < 100 else None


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
                # region from the label to well past the "[12.34%]" part
                out.append(((x - th * 0.5) / W, (cy - th * 1.0) / H, (th * 13) / W, (th * 2.0) / H))
        return out

    @staticmethod
    def _green_brackets(crop):
        """Columns/rows of the green '[' ']' around the EXP %. -> ((l0,l1),(r0,r1),(y0,y1)) or None"""
        px = crop.load()
        W, H = crop.size

        def green(p):
            r, g, b = p[:3]
            return g > 100 and g - r > 12 and g - b > 30

        row_hits = [sum(1 for x in range(W) if green(px[x, y])) for y in range(H)]
        # topmost band of green rows = the brackets (the EXP gauge fill sits below)
        band = []
        for y, n in enumerate(row_hits):
            if n:
                band.append(y)
            elif band:
                break
        if not band:
            return None
        rows = set(band)
        cols = {x for y in band for x in range(W) if green(px[x, y])}
        if not cols:
            return None
        runs, start, prev = [], None, None
        for x in sorted(cols):
            if start is None:
                start = prev = x
            elif x - prev > 2:
                runs.append((start, prev))
                start = x
            prev = x
        runs.append((start, prev))
        if len(runs) < 2:
            return None
        return runs[0], runs[1], (min(rows), max(rows))

    def _ocr_field(self, b, x0, x1, valid):
        """OCR one field a few ways and return the most common valid result.
        Reads whose character count matches the number of glyphs seen count double,
        which stops a dropped leading digit (45% -> 5%) from winning."""
        g = b.crop((x0, 0, x1 + 1, b.height))
        bbox = g.point(lambda v: 255 - v).getbbox()
        if not bbox:
            return None
        g = g.crop(bbox)
        ink = (np.asarray(g) < 128).any(axis=0)
        glyphs = int(np.count_nonzero(ink[1:] & ~ink[:-1]) + (1 if ink.size and ink[0] else 0))
        sc = GLYPH_H / g.height                     # normalize glyph height
        g = g.resize((max(1, int(g.width * sc)), GLYPH_H), Image.LANCZOS).point(lambda v: 0 if v < 128 else 255)
        votes = {}
        for k in (5, 3):                             # join the dot-matrix pixels of the game font
            gk = g.filter(ImageFilter.MinFilter(k))
            pad = Image.new("L", (gk.width + GLYPH_H, GLYPH_H * 2), 255)
            pad.paste(gk, (GLYPH_H // 2, GLYPH_H // 2))
            for mode in self.ocr.modes:
                raw = self.ocr.line(pad, mode).translate(FIX)
                v = valid(raw)
                if v is None:
                    continue
                w = 2 if len(re.sub(r"\s", "", raw)) == glyphs else 1
                votes[v] = votes.get(v, 0) + w
                if votes[v] >= 4:                    # two full-length reads agree: stop early
                    return v
        return max(votes, key=votes.get) if votes else None

    def read_at(self, win_img, anchor):
        W, H = win_img.size
        fx, fy, fw, fh = anchor
        crop = win_img.crop((int(fx * W), int(fy * H), int((fx + fw) * W), int((fy + fh) * H))).convert("RGB")
        # same pixels as last time -> same numbers, no OCR needed
        sig = crop.resize((48, 8)).convert("L").tobytes()
        if getattr(self, "_sig", None) is not None and self._sig[0] == anchor and self._sig[1] == sig:
            self.last_conf = self._sig[3] if len(self._sig) > 3 else 0.0
            return self._sig[2]
        self.last_crop = crop
        br = self._green_brackets(crop)
        if not br:
            return None
        (l0, l1), (r0, r1), (y0, y1) = br
        th = y1 - y0 + 1
        if r0 - l1 < th:                             # brackets too close: not "[x.xx%]"
            return None
        ox, oy = int(fx * W), int(fy * H)
        self.band = (ox, oy + y0, th)                # left edge of region, text top, text height (px)
        by0, by1 = y0, y1 + 1                         # exact bracket band (template reader)
        y0, y1 = max(0, y0 - 1), min(crop.height, y1 + 2)
        # number: every text field between the "EXP." label and '['.
        # The label is the field with a dark outline; digits have none.
        # (Taking only the last field dropped a leading "1": 123 -> 23, 71 -> 1.)
        left = crop.crop((max(0, l0 - th * 8), y0, l0, y1))
        bl = binarize(left)
        fl = split_fields(bl, keep_all=True)
        if not fl:
            return None
        sc = left.width / bl.width
        dark = np.asarray(left.convert("RGB"), dtype=np.int16).max(axis=2) < 35
        last_label = -1
        for i, (f0, f1) in enumerate(fl):
            seg = dark[:, int(f0 * sc): int(f1 * sc) + 1]
            if seg.size and seg.mean() >= 0.03:
                last_label = i
        digits = fl[last_label + 1:]
        if digits and digits[0][0] <= 2:              # cut off at the crop edge
            digits = digits[1:]
        # at high levels the game shows only "EXP. [84.67%]" - no number
        pct_only = not digits
        num = pct = None
        conf = 0.0
        gm = glyphs()
        if gm:
            # template reader on the raw (unscaled) pixels
            if not pct_only:
                label_right = int(digits[0][0] * sc) - 1
                band_l = crop.crop((max(0, l0 - th * 8), by0, l0, by1))
                t_num, s1 = gm.read(band_l, x0=max(0, label_right))
                t_num = (t_num or "").replace(".", "").replace(",", "")   # thousands separators (12,647)
                if t_num and s1 > 0.6 and re.fullmatch(r"\d+", t_num):
                    num = int(t_num)
                    conf = s1
            t_pct, s2 = gm.read(crop.crop((l1 + 1, by0, r0, by1)))
            if t_pct and s2 > 0.6:
                m = re.fullmatch(r"(\d{1,2})\.(\d{2})%", t_pct)
                if m:
                    pct = float(f"{m.group(1)}.{m.group(2)}")
                    conf = s2 if pct_only else (min(conf, s2) if num is not None else 0.0)
        if num is None and not pct_only:
            conf = 0.0                                 # OCR fallback: not trusted on a single read
            num = self._ocr_field(bl, digits[0][0], digits[-1][1], valid=_parse_int)
        if pct is None:
            conf = 0.0
            mid = crop.crop((l1 + 1, y0, r0, y1))
            bm = binarize(mid)
            fm = split_fields(bm, keep_all=True)
            if not fm:
                return None
            pct = self._ocr_field(bm, fm[0][0], fm[-1][1], valid=_parse_pct)
        if pct is None or (num is None and not pct_only):
            return None
        if pct >= 100:
            return None
        self.last_conf = conf
        self._sig = (anchor, sig, (num, pct), conf)
        return num, pct

    def read_level(self, win_img):
        """Read the orange 'LV.' digit tiles left of the EXP text. Needs a prior successful read()."""
        band = getattr(self, "band", None)
        if not band:
            return None
        x_right, top, th = band
        x0 = max(0, int(x_right - win_img.width * 0.4))
        y0, y1 = max(0, int(top - th * 1.5)), min(win_img.height, int(top + th * 3.0))
        if x_right - x0 < th * 2 or y1 - y0 < th:
            return None
        region = win_img.crop((x0, y0, x_right, y1)).convert("RGB")
        self.last_level_crop = region
        px = region.load()
        W, H = region.size

        def orange(p):
            r, g, b = p[:3]
            return r > 190 and 90 < g < 190 and b < 90 and r - g > 50

        cols = sorted({x for x in range(W) for y in range(H) if orange(px[x, y])})
        if not cols:
            return None
        # rightmost group of tiles (tiles of one number sit close together)
        groups, start, prev = [], cols[0], cols[0]
        for x in cols[1:]:
            if x - prev > th * 0.6:
                groups.append((start, prev))
                start = x
            prev = x
        groups.append((start, prev))
        pick = None
        for gx0, gx1 in reversed(groups):            # rightmost group shaped like digit tiles
            if gx1 - gx0 < th * 0.8:
                continue                             # stray orange pixels
            rows = [y for y in range(H) if any(orange(px[x, y]) for x in range(gx0, gx1 + 1))]
            hgt = max(rows) - min(rows) + 1
            if th * 0.9 <= hgt <= th * 3 and (gx1 - gx0) <= hgt * 4:
                pick = (gx0, gx1, rows)
                break
        if not pick:
            return None
        gx0, gx1, rows = pick
        self.lv_right = x0 + gx1                     # absolute x of the level tiles' right edge
        ty0, ty1 = min(rows), max(rows)
        # split into one tile per digit at the dark seams between tiles
        hgt = ty1 - ty0 + 1
        occ = [sum(1 for y in range(ty0, ty1 + 1) if orange(px[x, y])) for x in range(gx0, gx1 + 1)]
        tiles, start = [], None
        for i, n in enumerate(occ + [0]):
            if n > hgt * 0.3 and start is None:
                start = i
            elif n <= hgt * 0.3 and start is not None:
                if i - start >= hgt * 0.4:
                    tiles.append((gx0 + start, gx0 + i - 1))
                start = None
        if not tiles or len(tiles) > 3:
            return None
        from PIL import ImageChops
        votes = {}
        for thr in (170, 200):
            glyphs = []
            for x0_, x1_ in tiles:
                t = region.crop((x0_, ty0, x1_ + 1, ty1 + 1))
                r_, g_, b_ = t.split()
                bw = ImageChops.darker(ImageChops.darker(r_, g_), b_).point(lambda v, thr=thr: 0 if v > thr else 255)
                bbox = bw.point(lambda v: 255 - v).getbbox()
                if not bbox:
                    break
                g = bw.crop(bbox)
                g = g.resize((max(1, int(g.width * GLYPH_H / g.height)), GLYPH_H), Image.LANCZOS)
                glyphs.append(g.point(lambda v: 0 if v < 128 else 255))
            if len(glyphs) != len(tiles):
                continue
            gap = GLYPH_H // 3
            line = Image.new("L", (sum(g.width for g in glyphs) + gap * (len(glyphs) + 3), GLYPH_H * 2), 255)
            x = gap * 2
            for g in glyphs:
                line.paste(g, (x, GLYPH_H // 2))
                x += g.width + gap
            for k in (0, 3):
                img_k = line.filter(ImageFilter.MinFilter(k)) if k else line
                for mode in self.ocr.modes:
                    t = re.sub(r"[^0-9]", "", self.ocr.line(img_k, mode).translate(FIX))
                    if len(t) == len(tiles):             # must have one digit per tile
                        votes[t] = votes.get(t, 0) + 1
        if not votes:
            return None
        digits = max(votes, key=votes.get)
        lv = int(digits)
        lv = lv if 1 <= lv <= 250 else None
        return lv

    def _ocr_digit(self, g):
        sc = GLYPH_H / g.height
        g = g.resize((max(1, int(g.width * sc)), GLYPH_H), Image.LANCZOS).point(lambda v: 0 if v < 128 else 255)
        votes = {}
        for k in (0, 3, 5):
            gk = g.filter(ImageFilter.MinFilter(k)) if k else g
            pad = Image.new("L", (gk.width + GLYPH_H * 2, GLYPH_H * 2), 255)
            pad.paste(gk, (GLYPH_H, GLYPH_H // 2))
            for mode in getattr(self.ocr, "digit_modes", self.ocr.modes):
                t = re.sub(r"[^0-9]", "", self.ocr.line(pad, mode).translate(FIX))
                if len(t) == 1:
                    votes[t] = votes.get(t, 0) + 1
        return max(votes, key=votes.get) if votes else None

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





# ---------------------------------------------------------------- template digit reader
class GlyphMatcher:
    """Reads the status-bar digit font by matching each character against templates
    taken from real screenshots (crisp and window-scaled). Faster and far more reliable
    than general OCR for this pixel font (7/1/2 and 8/3/9 mix-ups)."""

    def __init__(self, G=None, dark=False):
        import base64, zlib
        if G is None:
            import glyph_templates as G             # plain imports so the packaged .exe includes them
        self.dark = dark
        self.TH, self.TW = G.TH, G.TW
        raw = np.frombuffer(zlib.decompress(base64.b64decode(G.DATA)), dtype=np.uint8)
        T = raw.reshape(-1, G.TH * G.TW).astype(np.float32) / 255.0
        T -= T.mean(axis=1, keepdims=True)
        T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
        self.T = T
        self.labels = np.array(list(G.LABELS))
        self.classes = sorted(set(G.LABELS))
        self.zones = {k: np.array(v) for k, v in G.ZONES.items()}

    @staticmethod
    def segments(gray, thr=130):
        ink = (gray > thr).any(axis=0)
        runs, s = [], None
        for x, v in enumerate(list(ink) + [False]):
            if v and s is None:
                s = x
            elif not v and s is not None:
                runs.append((s, x))
                s = None
        return runs

    def _cell(self, gray, s, e):
        sub = gray[:, max(0, s - 1): e + 1].astype(np.float32)
        sub = (sub - sub.min()) / (sub.max() - sub.min() + 1e-9)
        im = Image.fromarray((sub * 255).astype("uint8"))
        if im.height != self.TH:
            im = im.resize((max(1, round(im.width * self.TH / im.height)), self.TH), Image.BILINEAR)
        a = np.asarray(im, dtype=np.float32) / 255.0
        out = np.zeros((self.TH, self.TW), np.float32)
        w = min(self.TW, a.shape[1])
        off = (self.TW - w) // 2
        out[:, off:off + w] = a[:, :w]
        return out

    def _zones(self, v):
        cols = np.nonzero(v.max(axis=0) > 0.4)[0]
        if cols.size == 0:
            return np.zeros(15)
        g = v[:, cols[0]:cols[-1] + 1]
        rows = np.nonzero(g.max(axis=1) > 0.4)[0]
        g = g[rows[0]:rows[-1] + 1]
        return np.asarray(Image.fromarray((g * 255).astype("uint8")).resize((3, 5), Image.BOX)).flatten() / 255.0

    def classify(self, v):
        p = np.pad(v, 1)
        S = np.stack([p[1 + dy:1 + dy + self.TH, 1 + dx:1 + dx + self.TW].ravel()
                      for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
        S = S - S.mean(axis=1, keepdims=True)
        S /= np.linalg.norm(S, axis=1, keepdims=True) + 1e-9
        sc = (S @ self.T.T).max(axis=0)                     # best shift per template
        best = {c: float(sc[self.labels == c].max()) for c in self.classes}
        top = sorted(best, key=best.get, reverse=True)
        cands = [k for k in top[:3] if best[top[0]] - best[k] < 0.04]
        if len(cands) > 1 and self.zones:                   # close call: compare stroke layout
            zv = self._zones(v)
            pick = min(cands, key=lambda k: float(np.abs(zv - self.zones[k]).sum()))
        else:
            pick = top[0]
        return pick, best[pick]

    def read(self, img_rgb, x0=0):
        """Text of the glyphs in a band image (full text height). Returns (text, min_score) or (None, 0)."""
        a = np.asarray(img_rgb.convert("RGB"), dtype=np.int16)
        if self.dark:                                       # dark text on white: use darkness
            gray = 255 - a.max(axis=2)
            ink_rows = np.nonzero((gray > 110).any(axis=1))[0]
            if not ink_rows.size:
                return None, 0.0
            gray = gray[ink_rows[0]: ink_rows[-1] + 1]
        else:
            gray = a.min(axis=2)
        thr = 110 if self.dark else 130
        runs = [r for r in self.segments(gray, thr) if r[0] >= x0]
        if not runs:
            return None, 0.0
        out, worst = "", 1.0
        H = gray.shape[0]
        for s, e in runs:
            rows = np.nonzero((gray[:, s:e] > thr).any(axis=1))[0]
            if rows.size and (rows[-1] - rows[0] + 1) < 0.4 * H:
                out += "," if self.dark else "."
                continue
            ch, scv = self.classify(self._cell(gray, s, e))
            out += ch
            worst = min(worst, scv)
        return out, worst


_GLYPHS = None
_MESO_GLYPHS = None


def glyphs():
    global _GLYPHS
    if _GLYPHS is None:
        try:
            _GLYPHS = GlyphMatcher()
        except Exception:
            _GLYPHS = False
    return _GLYPHS or None


def meso_glyphs():
    global _MESO_GLYPHS
    if _MESO_GLYPHS is None:
        try:
            import glyph_templates_meso
            _MESO_GLYPHS = GlyphMatcher(glyph_templates_meso, dark=True)
        except Exception:
            _MESO_GLYPHS = False
    return _MESO_GLYPHS or None


# ---------------------------------------------------------------- helpers
def _components(mask, min_px=4):
    """Bounding boxes (x0, y0, x1, y1, count) of 4-connected True regions in a small bool array."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    boxes = []
    ys, xs = np.nonzero(mask)
    for y, x in zip(ys, xs):
        if seen[y, x]:
            continue
        stack = [(y, x)]
        seen[y, x] = True
        x0 = x1 = x
        y0 = y1 = y
        n = 0
        while stack:
            cy, cx = stack.pop()
            n += 1
            x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
            for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if n >= min_px:
            boxes.append((x0, y0, x1, y1, n))
    return boxes


def _bright_text(img, thresh=170, target_h=48, invert=False, main_band=False):
    """Light text on dark (or dark on light with invert) -> black text on white, scaled."""
    img = img.convert("RGB")
    sc = target_h / max(1, img.height)
    img = img.resize((max(1, int(img.width * sc)), target_h), Image.LANCZOS)
    r, g, b = img.split()
    if invert:
        v = ImageChops.lighter(ImageChops.lighter(r, g), b)       # darkest pixels = text
        out = v.point(lambda p: 0 if p < thresh else 255)
    else:
        v = ImageChops.darker(ImageChops.darker(r, g), b)         # brightest pixels = text
        out = v.point(lambda p: 0 if p > thresh else 255)
    if main_band:
        # keep only the tallest run of inked rows (drops bits of neighbouring lines)
        arr = np.asarray(out) < 128
        rows = arr.sum(axis=1) > 0
        best, start = (0, 0), None
        for y, v in enumerate(list(rows) + [False]):
            if v and start is None:
                start = y
            elif not v and start is not None:
                if y - start > best[1] - best[0]:
                    best = (start, y)
                start = None
        if best[1] > best[0]:
            out = out.crop((0, best[0], out.width, best[1]))
            cols = np.nonzero((np.asarray(out) < 128).sum(axis=0))[0]
            if cols.size:
                out = out.crop((cols[0], 0, cols[-1] + 1, out.height))
    pad = Image.new("L", (out.width + 40, out.height + 30), 255)
    pad.paste(out, (20, 15))
    return pad


def _clean(t):
    t = re.sub(r"[\r\n]+", " ", t or "")
    t = re.sub(r"[^\w\s\-:<>()'.,·&]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _strip_junk(t):
    """Remove stray 1-2 character bits at the ends of an OCR line ('x Victoria Road' -> 'Victoria Road'),
    keeping short tokens that carry numbers ('3>', 'II')."""
    toks = t.split()
    while toks and len(toks[0]) <= 2 and not re.search(r"\d", toks[0]) and toks[0] not in ("I", "II"):
        toks.pop(0)
    while toks and len(toks[-1]) <= 1 and not re.search(r"[\dIVX]", toks[-1]):
        toks.pop()
    return " ".join(toks)


def looks_like_map_name(t):
    """True for clean English ('East Entrance to Mushroom Town') or clean Hangul names; False for OCR junk."""
    if not t:
        return False
    if re.search(r"[ㄱ-ㅣ]", t):                     # stray Korean letter pieces = junk
        return False
    hangul = len(re.findall(r"[가-힣]", t))
    latin = len(re.findall(r"[A-Za-z]", t))
    if hangul and latin:                             # mixed scripts = junk
        return False
    if latin:
        words = re.findall(r"[A-Za-z]+", t)
        return latin >= 0.7 * len(t.replace(" ", "")) and sum(len(w) >= 3 for w in words) >= 2
    # Korean minimap text reads too unreliably to show (it can look clean and still be wrong);
    # Korean maps are shown by their MeowDB name once picked.
    return False


class InfoReader:
    """Name/job (status bar), map name (minimap) and mesos (inventory window)."""

    def __init__(self, ocr, exp_reader):
        self.ocr = ocr
        self.exp = exp_reader
        langs = ocr.langs() if hasattr(ocr, "langs") else {"eng"}
        self.lang = "kor+eng" if "kor" in langs else "eng"

    # ---- name / job: two lines just right of the LV tiles
    def read_name_job(self, img):
        band = getattr(self.exp, "band", None)
        lv_right = getattr(self.exp, "lv_right", None)
        if not band or lv_right is None:
            return None, None
        x_exp, top, th = band
        x0 = int(lv_right + th * 0.6)
        x1 = int(min(x_exp, lv_right + th * 13))
        y0, y1 = int(top - th * 1.0), int(top + th * 3.2)
        reg = img.crop((x0, max(0, y0), x1, min(img.height, y1))).convert("RGB")
        mid = reg.height // 2
        job = _clean(self.ocr.text(_bright_text(reg.crop((0, 0, reg.width, mid + 1)), main_band=True), "eng", 7))
        job = re.sub(r"[^A-Za-z ]", "", job or "").strip()
        name = self._read_name(reg.crop((0, mid - 1, reg.width, reg.height)))
        return (name or None), (job or None)

    def _read_name(self, low):
        """Read the name line several ways and keep the most common answer.
        Only returns something that looks like a real name (Latin letters/digits, or Hangul syllables)."""
        votes = {}
        wl = "-c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        for thr in (150, 170, 200):
            for h in (48, 64):
                b = _bright_text(low, thresh=thr, target_h=h, main_band=True)
                for k in (0, 3):
                    bb = b.filter(ImageFilter.MinFilter(k)) if k else b
                    t = self.ocr.t.image_to_string(bb, lang="eng", config=f"--psm 7 {wl}").strip()
                    if re.fullmatch(r"[A-Za-z0-9]{2,13}", t):
                        votes[t] = votes.get(t, 0) + 1
        if votes:
            best = max(votes, key=votes.get)
            if votes[best] >= 4:
                return best
        if "kor" in self.lang:                       # Korean character names
            for thr in (150, 200):
                t = self.ocr.text(_bright_text(low, thresh=thr, target_h=48, main_band=True), "kor", 7)
                t = re.sub(r"\s+", "", t or "")
                if re.fullmatch(r"[가-힣0-9]{2,8}", t):
                    votes[t] = votes.get(t, 0) + 3
        if votes:
            best = max(votes, key=votes.get)
            if votes[best] >= 3:
                return best
        return None

    # ---- map name: minimap window, located by its orange "WORLD" button
    def _world_button(self, img):
        W, H = img.size
        sub = img.crop((0, 0, W // 2, H // 2)).convert("RGB")
        a = np.asarray(sub.resize((sub.width // 2, sub.height // 2)), dtype=np.int16)
        r, g, b = a[..., 0], a[..., 1], a[..., 2]
        mask = (r > 190) & (g > 120) & (g < 210) & (b < 110) & (r - b > 110)
        best = None
        for x0, y0, x1, y1, n in _components(mask, 20):
            w, h = x1 - x0 + 1, y1 - y0 + 1
            if 2.4 <= w / max(h, 1) <= 5.5 and n > 0.35 * w * h and h >= 4:
                if best is None or y0 < best[1]:
                    best = (x0, y0, x1, y1)
        if not best:
            return None
        return tuple(v * 2 for v in best)

    def read_map(self, img):
        wb = self._world_button(img)
        if not wb:
            return None
        x0, y0, x1, y1 = wb
        bw, bh = x1 - x0, y1 - y0
        cands = []
        # expanded minimap: two text lines (street / map) under the title bar, right of the map icon
        # the minimap window widens for long names, so start wide and cut at the map icon's right edge
        body = img.crop((max(0, int(x1 - bw * 9)), int(y1 + bh * 0.4), min(img.width, int(x1 + bw * 0.25)),
                         int(y1 + bh * 5.8))).convert("RGB")
        dark = (np.asarray(body, dtype=np.int16).max(axis=2) < 70).mean(axis=0)
        icon_cols = np.nonzero(dark[: int(body.width * 0.6)] > 0.45)[0]
        if icon_cols.size:
            body = body.crop((int(icon_cols[-1]) + 4, 0, body.width, body.height))
        self.last_map_crop = body
        msig = body.resize((48, 10)).convert("L").tobytes() if body.width > 10 and body.height > 10 else None
        if msig and getattr(self, "_map_sig", None) and self._map_sig[0] == msig:
            self.map_variants = self._map_sig[1]
            return self._map_sig[2]
        self.map_variants = []
        if body.width > 10 and body.height > 10:
            for h, thr in ((96, 190), (72, 190), (96, 215)):
                im = body.resize((max(1, int(body.width * h / body.height)), h), Image.LANCZOS)
                a = np.asarray(im, dtype=np.int16)
                mask = (a[..., 0] > thr) & (a[..., 1] > thr) & (a[..., 2] > thr)   # white text only
                b = Image.fromarray(np.where(mask, 0, 255).astype("uint8"))
                pad = Image.new("L", (b.width + 40, b.height + 40), 255)
                pad.paste(b, (20, 20))
                lines = [_strip_junk(_clean(x)) for x in self.ocr.text(pad, self.lang, 6).splitlines()]
                # drop junk lines (e.g. the mouse cursor over the minimap); need street + map
                lines = [l for l in lines if len(re.findall(r"[A-Za-z가-힣]", l)) >= 3]
                if len(lines) >= 2:
                    self.map_variants.append(lines[:2])
            if self.map_variants:
                cands.append(" | ".join(self.map_variants[0]))
                self._map_sig = (msig, self.map_variants, cands[0])
        # collapsed minimap: name sits in the title bar, left of the buttons
        title = img.crop((max(0, int(x0 - bw * 5.0)), y0 - 2, int(x0 - bw * 0.9), y1 + 3))
        if title.width > 10:
            t = _clean(self.ocr.text(_bright_text(title, thresh=110, target_h=40, invert=True), self.lang, 7))
            t = re.sub(r"(?i)^\s*mini\s*ma[pr]\s*", "", t).strip()
            if len(t) >= 3:
                cands.append(t)
        return cands[0] if cands else None

    # ---- mesos: inventory window's meso field (gold coin + white box)
    def read_mesos(self, img):
        self.meso_miss = None
        box = getattr(self, "_meso_box", None)
        if box and box[2] <= img.width and box[3] <= img.height:
            field = img.crop(box)
            fa = np.asarray(field.convert("RGB"), dtype=np.int16)
            if (fa.min(axis=2) > 232).mean() > 0.35:            # white meso box still there
                sig = field.resize((40, 6)).convert("L").tobytes()
                if getattr(self, "_meso_sig", None) and self._meso_sig[0] == sig:
                    return self._meso_sig[1]                    # unchanged pixels: same amount
                val = self._ocr_meso_field(field)
                self.last_meso_crop = field
                if val is not None:
                    self._meso_sig = (sig, val)
                    return val
                self.meso_miss = "box found but digits unreadable"
            else:
                self.meso_miss = "meso box not where it was (moved/covered)"
                self.last_meso_crop = field
            self._meso_box = None
        # full search, at most twice a second while the inventory is closed
        now = time.time()
        if now - getattr(self, "_meso_search_t", 0) < 0.5:
            return None
        self._meso_search_t = now
        v = self._find_mesos(img)
        if v is None and self.meso_miss is None:
            self.meso_miss = "no meso box found on screen"
        return v

    def _ocr_meso_field(self, field):
        gm = meso_glyphs()
        if gm:
            t, s = gm.read(field)
            if t and s > 0.75 and re.fullmatch(r"\d{1,3}(,\d{3})*", t):
                self.last_meso_conf = s
                return int(t.replace(",", ""))
        self.last_meso_conf = 0.0
        bw = _bright_text(field, thresh=110, target_h=40, invert=True, main_band=True)
        f = split_fields(bw, keep_all=True)
        if not f:
            return None
        return self.exp._ocr_field(bw, f[0][0], f[-1][1], valid=_parse_int)

    def _find_mesos(self, img):
        W, H = img.size
        small = img.convert("RGB").resize((W // 2, H // 2))
        a = np.asarray(small, dtype=np.int16)
        r, g, b = a[..., 0], a[..., 1], a[..., 2]
        coin = (r > 170) & (g > 110) & (b < 90) & (r - b > 120)
        white = (r > 232) & (g > 232) & (b > 232)
        for x0, y0, x1, y1, n in _components(coin, 6):
            w, h = x1 - x0 + 1, y1 - y0 + 1
            if not (3 <= h <= 30 and 0.6 <= w / h <= 1.6):
                continue
            # full-resolution strip to the right of the coin, same rows as the coin
            fy0, fy1 = y0 * 2, y1 * 2 + 2
            sx0 = (x1 + 1) * 2
            strip = np.asarray(img.crop((sx0, fy0, min(W, sx0 + h * 2 * 40), fy1)).convert("RGB"), dtype=np.int16)
            if strip.shape[1] < h * 10:
                continue
            wfrac = (strip.min(axis=2) > 225).mean(axis=0)   # digits never fill a column, the label area has no white
            # the box starts where a long stretch of white begins (skips the coin's own highlight)
            st = next((i for i in range(0, min(h * 6, wfrac.size - h * 2))
                       if (wfrac[i:i + h * 2] > 0.6).all()), None)
            if st is None:
                continue
            end = st
            for i in range(st, wfrac.size - 4):
                if (wfrac[i:i + 4] < 0.05).all():           # 4 columns with no white: the box has ended
                    break
                end = i
            if end - st < h * 10:
                continue
            fx0 = sx0 + st + 2
            field = img.crop((fx0, fy0, sx0 + end, fy1))
            fx0 = fx0 - 2
            val = self._ocr_meso_field(field)
            self.last_meso_crop = field
            if val is not None:
                fx = fx0 + 2
                self._meso_box = (fx, fy0, fx + field.width, fy1)
                self._meso_sig = (field.resize((40, 6)).convert("L").tobytes(), val)
                return val
        return None
