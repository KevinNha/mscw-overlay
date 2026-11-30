"""Always-on-top overlay window (tkinter). Reads the shared tracker state; no game access."""

import json
import os
import sys
import time
import tkinter as tk

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
FONT = "Segoe UI" if IS_WIN else "Helvetica Neue"
W_UI, H_UI = 440, 214
MAX_MONS = 5
OPACITY_STEPS = (100, 90, 80, 70, 60, 50, 40, 30)    # % shown in the Transparency menu
DEFAULT_OPACITY = 94

C = {
    "key": "#ff00fe",            # transparent colour for rounded corners (Windows)
    "frame": "#7a5634", "body": "#f1e4c8", "header": "#a87a4c", "header_hi": "#bf9161",
    "title": "#fff7e6", "diamond": "#ffb547", "sub": "#f3dcb8",
    "band": "#2f333a", "band_edge": "#1d2025",
    "tile": "#f5901d", "tile_edge": "#c76c08",
    "track": "#1c1f24", "track_edge": "#5c626b", "fill": "#8fd12e", "fill_hi": "#b3e55a",
    "exp_lbl": "#f6e27a", "label": "#8a7458", "value": "#2a2620", "meso": "#9a6a00",
    "divider": "#d6c4a0", "warn": "#c0392b", "ok": "#3d8b18",
}


def fmt_num(n, sign=False):
    if n is None:
        return "-"
    n = float(n)
    pre = "+" if sign and n > 0 else ""
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(n) >= div:
            return f"{pre}{n / div:.1f}{unit}"
    return f"{pre}{n:,.0f}"


def fmt_ttl(sec):
    if sec is None or sec != sec or sec > 999 * 3600:
        return "-"
    sec = int(sec)
    h, m = divmod(sec // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {sec % 60:02d}s"


def fmt_hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def rrect(cv, x0, y0, x1, y1, r, **kw):
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
           x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return cv.create_polygon(pts, smooth=True, **kw)


def _pos_file():
    d = os.path.join(os.path.expanduser("~"), ".mscw-tracker")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "overlay.json")


class Overlay:
    """get_state() -> dict snapshot; action(name) for start/stop/reset; open_dashboard(); quit()."""

    def __init__(self, get_state, action, open_dashboard, quit_app, get_drops=None, report_rect=None,
                 toggle_debug=None, mark_problem=None):
        self.toggle_debug = toggle_debug or (lambda: None)
        self.mark_problem = mark_problem or (lambda: None)
        self.report_rect = report_rect or (lambda r: None)
        self.get_state, self.action, self.open_dashboard, self.quit_app = get_state, action, open_dashboard, quit_app
        self.get_drops = get_drops or (lambda: None)
        self.show_drops = False
        self.height = H_UI
        self.root = root = tk.Tk()
        root.title("MSCW Tracker")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        self.opacity = tk.IntVar(value=self._load_opacity())
        root.attributes("-alpha", self.opacity.get() / 100)
        bg = C["key"]
        if IS_WIN:
            root.attributes("-transparentcolor", C["key"])
        elif IS_MAC:
            try:
                root.attributes("-transparent", True)
                bg = "systemTransparent"
            except tk.TclError:
                bg = C["body"]
        root.configure(bg=bg)
        self.cv = tk.Canvas(root, width=W_UI, height=H_UI, bg=bg, highlightthickness=0, bd=0)
        self.cv.pack()
        x, y = self._load_pos()
        root.geometry(f"{W_UI}x{H_UI}+{x}+{y}")
        if IS_MAC:
            root.update_idletasks()
            self._mac_float()
        if self.show_drops:
            self._resize(self._drops_height(None))

        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="Start / Stop", command=lambda: self._toggle("menu"))
        self.menu.add_command(label="Reset session", command=lambda: self.action("reset", "menu"))
        self.menu.add_command(label="Open dashboard", command=self.open_dashboard)
        self.opacity_menu = tk.Menu(self.menu, tearoff=0)
        for pct in OPACITY_STEPS:
            self.opacity_menu.add_radiobutton(label=f"{pct}% opaque", variable=self.opacity, value=pct,
                                              command=self._set_opacity)
        self.menu.add_cascade(label="Transparency", menu=self.opacity_menu)
        self.menu.add_separator()
        self.menu.add_command(label="Debug log: start / stop", command=self._toggle_debug)
        self.menu.add_command(label="Mark problem now", command=self.mark_problem)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self._quit)
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<ButtonRelease-1>", self._release)
        for btn in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
            self.cv.bind(btn, lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        self.buttons = []
        self.tick()

    # ---- position memory
    def _load_pos(self):
        try:
            with open(_pos_file()) as f:
                p = json.load(f)
            return int(p["x"]), int(p["y"])
        except Exception:
            sw = self.root.winfo_screenwidth()
            return max(0, sw - W_UI - 40), 80

    @staticmethod
    def _load_opacity():
        try:
            with open(_pos_file()) as f:
                return max(OPACITY_STEPS[-1], min(100, int(json.load(f)["opacity"])))
        except Exception:
            return DEFAULT_OPACITY

    def _set_opacity(self):
        self.root.attributes("-alpha", self.opacity.get() / 100)
        self._save_pos()

    def _save_pos(self):
        try:
            with open(_pos_file(), "w") as f:
                json.dump({"x": self.root.winfo_x(), "y": self.root.winfo_y(), "drops": self.show_drops,
                           "opacity": self.opacity.get()}, f)
        except Exception:
            pass

    # ---- interaction
    def _hit(self, e):
        for x0, y0, x1, y1, fn in self.buttons:
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                return fn
        return None

    def _press(self, e):
        # buttons fire on release (see _release), so grabbing the title bar to drag can't hit them
        self._pressed_btn = self._hit(e)
        self._moved = False
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _release(self, e):
        btn = getattr(self, "_pressed_btn", None)
        self._pressed_btn = None
        if btn and not self._moved and self._hit(e) is btn:
            btn()
        else:
            self._save_pos()

    def _drag(self, e):
        if getattr(self, "_dx", None) is not None:
            nx, ny = e.x_root - self._dx, e.y_root - self._dy
            if abs(nx - self.root.winfo_x()) + abs(ny - self.root.winfo_y()) > 3:
                self._moved = True
            if self._moved:
                self.root.geometry(f"+{nx}+{ny}")

    def _toggle(self, source="overlay button"):
        st = self.get_state().get("stats") or {}
        self.action("stop" if st.get("running", True) else "start", source)

    def _toggle_drops(self):
        self.show_drops = not self.show_drops
        self._save_pos()
        self.tick(once=True)

    def _resize(self, h):
        if h != self.height:
            self.height = h
            self.cv.config(height=h)
            self.root.geometry(f"{W_UI}x{h}")

    @staticmethod
    def _drops_height(info):
        mons = (info or {}).get("monsters") or []
        return H_UI + 30 + max(1, min(len(mons), MAX_MONS)) * 34 + 8

    def _toggle_debug(self):
        self.toggle_debug()
        st = self.get_state()
        if st.get("debug"):
            self.root.after(100, lambda: self._flash("Debug log ON - saving to " + st["debug"]))
        self.tick(once=True)

    def _flash(self, text):
        self._flash_text, self._flash_until = text, __import__("time").time() + 4
        self.tick(once=True)

    def _quit(self):
        self._save_pos()
        self.quit_app()

    def _button(self, cx, cy, text, fn, size=11, color=None):
        self.cv.create_text(cx, cy, text=text, fill=color or C["title"], font=(FONT, size, "bold"))
        self.buttons.append((cx - 11, cy - 11, cx + 11, cy + 11, fn))

    # ---- drawing
    def draw(self, S):
        cv = self.cv
        cv.delete("all")
        self.buttons = []
        st, ch, mp = S.get("stats") or {}, S.get("char") or {}, S.get("map") or {}
        running = st.get("running", True)

        rrect(cv, 1, 1, W_UI - 2, self.height - 2, 14, fill=C["body"], outline=C["frame"], width=2)
        # header: title, character, buttons
        rrect(cv, 3, 3, W_UI - 4, 34, 12, fill=C["header"], outline="")
        cv.create_rectangle(4, 22, W_UI - 5, 34, fill=C["header"], outline="")
        cv.create_line(14, 6, W_UI - 14, 6, fill=C["header_hi"])
        cv.create_polygon(14, 18, 19, 13, 24, 18, 19, 23, fill=C["diamond"], outline="")
        name = ch.get("name") or "EXP TRACKER"
        t = cv.create_text(31, 18, text=name, anchor="w", fill=C["title"], font=(FONT, 11, "bold"))
        if ch.get("job"):
            cv.create_text(cv.bbox(t)[2] + 8, 19, text=ch["job"], anchor="w", fill=C["sub"], font=(FONT, 9, "bold"))
        self._button(W_UI - 104, 18, "❚❚" if running else "▶", self._toggle, 10)
        self._button(W_UI - 77, 18, "↻", lambda: self.action("reset", "overlay button"), 12)
        self._button(W_UI - 50, 18, "↗", self.open_dashboard, 12)
        self._button(W_UI - 23, 18, "✕", self._quit, 10)

        # LV + EXP bar band
        rrect(cv, 10, 42, W_UI - 11, 82, 8, fill=C["band"], outline=C["band_edge"], width=2)
        cv.create_text(20, 62, text="LV.", anchor="w", fill="#ffffff", font=(FONT, 12, "bold italic"))
        x = 50
        for d in str(ch.get("level") or "?"):
            rrect(cv, x, 51, x + 18, 73, 4, fill=C["tile"], outline=C["tile_edge"])
            cv.create_text(x + 9, 62, text=d, fill="#ffffff", font=(FONT, 12, "bold"))
            x += 21
        gx0, gx1 = max(x + 8, 100), W_UI - 19
        rrect(cv, gx0, 51, gx1, 73, 5, fill=C["track"], outline=C["track_edge"])
        pct = st.get("pct")
        if pct:
            fx = gx0 + 2 + (gx1 - gx0 - 4) * min(pct, 100) / 100
            if fx - gx0 > 8:
                rrect(cv, gx0 + 2, 53, fx, 71, 4, fill=C["fill"], outline="")
                cv.create_line(gx0 + 6, 55, fx - 4, 55, fill=C["fill_hi"])
        mid = (gx0 + gx1) / 2
        kind = S.get("status_kind")
        if kind != "ok" or st.get("pct") is None:
            cv.create_text(mid, 62, text=(S.get("status") or "")[:44], fill="#ffd9a0", font=(FONT, 9, "bold"))
        else:
            if st.get("exp") is None:
                txt = f"[{pct:.2f}%]"                      # only the % is shown in game
            else:
                txt = ("~" if st.get("exp_est") else "") + f"{st['exp']:,} [{pct:.2f}%]"
            tid = cv.create_text(mid + 14, 62, text=txt, fill="#ffffff", font=(FONT, 10, "bold"))
            cv.create_text(cv.bbox(tid)[0] - 6, 62, text="EXP", anchor="e", fill=C["exp_lbl"],
                           font=(FONT, 9, "bold italic"))

        # map + status line
        mname = mp.get("name") or mp.get("seen") or "Unknown map (pick on dashboard ↗)"
        warn = S.get("warn")
        cv.create_text(14, 95, text=("⚠ " + warn if warn else "◉ " + mname)[:52], anchor="w",
                       fill=C["warn"] if warn else C["label"], font=(FONT, 9, "bold"))
        if S.get("debug"):
            cv.create_oval(W_UI - 120, 91, W_UI - 112, 99, fill="#d63a2f", outline="")
            cv.create_text(W_UI - 108, 95, text="REC", anchor="w", fill="#d63a2f", font=(FONT, 7, "bold"))
        if getattr(self, "_flash_until", 0) > __import__("time").time():
            cv.create_text(W_UI / 2, H_UI - 8, text=self._flash_text[:70], fill=C["label"], font=(FONT, 7))
        state_txt, state_col = ("TRACKING", C["ok"]) if running and kind == "ok" else \
                               ("STOPPED", C["warn"]) if not running else ("WAITING", C["warn"])
        cv.create_text(W_UI - 14, 95, text=state_txt, anchor="e", fill=state_col, font=(FONT, 8, "bold"))
        cv.create_line(12, 106, W_UI - 12, 106, fill=C["divider"])

        # stats: 2 rows x 3
        has_meso = st.get("mesos") is not None
        win = st.get("window_min")
        nxt = f"TO LV. {ch['level'] + 1}" if ch.get("level") else "NEXT LEVEL"
        rows = [
            [(f"EXP/H \u00b7 {win}M" if win else "EXP/H", fmt_num(st.get("exp_hr")), C["value"]),
             ("%/H", f"{st['pct_hr']:.2f}%" if st.get("pct_hr") is not None else "-", C["value"]),
             (nxt, fmt_ttl(st.get("ttl")), C["value"]),
             ("TIME", fmt_hms(st.get("train_s")), C["value"])],
            [("MESOS/H", fmt_num(st.get("meso_hr")) if has_meso else "open inv.", C["meso"]),
             ("SESSION MESOS", fmt_num(st.get("meso_gain"), sign=True) if has_meso else "-", C["meso"]),
             ("SESSION EXP", fmt_num(st.get("gain"), sign=True), C["value"]),
             ("LAST 5 MIN", fmt_num(st.get("last5"), sign=True), C["value"])],
        ]
        cw = (W_UI - 20) / 4
        for r, row in enumerate(rows):
            y = 118 + r * 47
            for i, (lbl, val, col) in enumerate(row):
                cx = 10 + cw * i
                if i:
                    cv.create_line(cx, y, cx, y + 36, fill=C["divider"])
                cv.create_text(cx + 8, y + 6, text=lbl, anchor="w", fill=C["label"], font=(FONT, 7, "bold"))
                small = val in ("open inv.",)
                cv.create_text(cx + 8, y + 25, text=val, anchor="w", fill=col,
                               font=(FONT, 9 if small else 13, "bold"))

    def draw_drops(self, info, has_map):
        cv = self.cv
        y = H_UI - 6
        cv.create_line(12, y, W_UI - 12, y, fill=C["divider"])
        cv.create_text(14, y + 14, text="MAP DROPS", anchor="w", fill=C["label"], font=(FONT, 8, "bold"))
        cv.create_text(W_UI - 14, y + 14, text="MeowDB reference rates", anchor="e", fill=C["label"],
                       font=(FONT, 7))
        y += 30
        if not has_map:
            cv.create_text(14, y + 10, text="Pick your map on the dashboard (\u2197) to see drops.",
                           anchor="w", fill=C["value"], font=(FONT, 9))
            return
        if not info or info.get("loading"):
            cv.create_text(14, y + 10, text="Loading from MeowDB\u2026", anchor="w", fill=C["value"], font=(FONT, 9))
            return
        if info.get("error"):
            cv.create_text(14, y + 10, text="Couldn't reach MeowDB", anchor="w", fill=C["warn"], font=(FONT, 9))
            return
        mons = info.get("monsters") or []
        if not mons:
            cv.create_text(14, y + 10, text="No monsters listed for this map.", anchor="w", fill=C["value"],
                           font=(FONT, 9))
            return
        for mon in mons[:MAX_MONS]:
            cv.create_text(14, y + 8, text=(mon.get("name") or "Monster")[:30], anchor="w", fill=C["value"],
                           font=(FONT, 9, "bold"))
            drops = mon.get("drops") or []
            line = "   ".join(f"{d['item']} {d['rate']}" for d in drops[:4]) or "no reference rates"
            # trim to fit the width
            while len(line) > 8:
                t = cv.create_text(14, y + 24, text=line, anchor="w", fill=C["label"], font=(FONT, 8))
                if cv.bbox(t)[2] <= W_UI - 14:
                    break
                cv.delete(t)
                line = line[:-6].rstrip() + "\u2026"
            y += 34

    def _mac_log(self, msg):
        try:
            d = os.path.join(os.path.expanduser("~"), ".mscw-tracker")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "overlay-mac.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    def _mac_float(self):
        """macOS ignores Tk's -topmost once another app (the game) is in front. Raise our window to the
        floating level, keep it visible when we're not the active app, and show it on every Space and
        over full-screen windows. Anything odd goes to ~/.mscw-tracker/overlay-mac.log."""
        try:
            from AppKit import NSApp
            app = NSApp()
            if not getattr(self, "_mac_accessory", False):
                # only "accessory" apps (no Dock icon) may float over another app's full-screen game
                app.setActivationPolicy_(1)
                self._mac_accessory = True
            wins = [w for w in app.windows() if w.isVisible() and w.className() == "TKWindow"]   # not menus
            first = not getattr(self, "_mac_logged", False)
            for w in wins:
                lvl = w.level()
                if lvl != 101:
                    if not first:
                        self._mac_log(f"level was reset to {lvl} on {w.className()} - raising again")
                    w.setLevel_(101)                    # pop-up menu level: above every normal window
                    w.setHidesOnDeactivate_(False)
                    w.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 6) | (1 << 8))
                    w.orderFrontRegardless()
                if first:
                    self._mac_log(f"window {w.className()} level {lvl} -> {w.level()} "
                                  f"hidesOnDeactivate={w.hidesOnDeactivate()} frame={tuple(w.frame())}")
            if first and wins:
                self._mac_logged = True
                self._mac_log(f"activation policy {app.activationPolicy()}, {len(wins)} visible window(s)")
        except Exception as e:
            if not getattr(self, "_mac_err", False):
                self._mac_err = True
                self._mac_log(f"can't float window: {e!r}")

    def tick(self, once=False):
        if IS_MAC and not once:
            self._mac_ticks = getattr(self, "_mac_ticks", 0) + 1
            self._mac_float()                          # cheap: only re-raises if something lowered us
        try:
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            self.report_rect((rx, ry, rx + W_UI, ry + self.height))   # so captures can skip us
            S = self.get_state()
            info = self.get_drops() if self.show_drops else None
            self._resize(self._drops_height(info) if self.show_drops else H_UI)
            self.draw(S)
            if self.show_drops:
                self.draw_drops(info, bool((S.get("map") or {}).get("id")))
        except Exception as e:                    # never let a drawing error kill the overlay
            print("overlay:", e)
        if not once:
            self.root.after(400, self.tick)

    def run(self):
        self.root.mainloop()
