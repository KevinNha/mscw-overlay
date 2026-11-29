"""MSCW Tracker - local EXP / mesos tracker for MapleStory Classic.

Runs a small web dashboard at http://localhost:8765 (opens automatically).
It screenshots the MapleStory window and reads the status bar, minimap and
inventory meso field with OCR. It never reads game memory, injects anything,
sends input, or touches game files. MeowDB is contacted only for map drops.
"""

import difflib
import json
import os
import re
import sys

import numpy as np
import threading
import time
import traceback
import webbrowser
from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import debuglog
import meowdb
import readers
from tracker import Tracker, level_from_exp, exp_needed
from web import INDEX_HTML

PORT = 8765
POLL_SECONDS = 0.35
JOBS = ["Beginner", "Warrior", "Fighter", "Page", "Spearman", "Crusader", "White Knight", "Dragon Knight",
        "Magician", "Wizard", "Cleric", "Mage", "Priest", "Archer", "Hunter", "Crossbowman", "Ranger", "Sniper",
        "Rogue", "Assassin", "Bandit", "Hermit", "Chief Bandit"]

LOCK = threading.Lock()
STATE = {"status": "Starting…", "status_kind": "warn", "stats": {}, "warn": None, "debug": None,
         "char": {"name": None, "job": None, "level": None},
         "map": {"ocr": None, "id": None, "name": None}}
CTRL = deque()
OVERLAY_RECT = [None]          # screen rect of our own overlay, masked out of every capture
TRACKER = Tracker()
TLOCK = threading.Lock()      # guards TRACKER between the worker and web requests
MAP_CACHE = {}          # map_id -> detail dict
MAP_LIST = {"maps": None, "error": None}


def set_state(**kw):
    with LOCK:
        if sys.platform == "darwin" and "status" in kw and kw["status"] != STATE.get("status"):
            readers.mac_log(f"status: {kw['status']}")       # Mac diagnostics: every status change
        STATE.update(kw)


# ---------------------------------------------------------------- map resolution
def _maps():
    if MAP_LIST["maps"] is None:
        try:
            MAP_LIST["maps"] = meowdb.map_list()
            MAP_LIST["error"] = None
        except Exception as e:
            MAP_LIST["error"] = str(e)
            return []
    return MAP_LIST["maps"]


def _norm(s):
    return re.sub(r"\s*\((town|hidden street)\)\s*", " ", s.lower()).strip()


ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


def _suffix_num(s):
    """Trailing map number: 'Thicket Around the Beach II' -> 2, '... 3' -> 3, none -> 0."""
    t = re.sub(r"\s*\((town|hidden street)\)\s*$", "", s.strip(), flags=re.I)
    m = re.search(r"\s([IVXl|1]{1,4}|\d{1,2})$", t)
    if not m:
        return 0
    tok = m.group(1)
    if tok.isdigit() and len(tok) <= 2 and not re.fullmatch(r"[1l|]+", tok):
        return int(tok)
    tok = tok.replace("l", "I").replace("|", "I").replace("1", "I")   # OCR often reads I as l / 1 / |
    return ROMAN.get(tok, 0)


def _numbers(s):
    """All map numbers in a name: 'Line 2 <Area 3>' -> (2, 3); 'Beach II' -> (2,); used to tell
    near-identical maps apart, since fuzzy text matching sees them as almost the same."""
    nums = [int(x) for x in re.findall(r"\d+", s)]
    r = _suffix_num(s)
    if r and not re.search(r"\d\s*$", re.sub(r"\s*\((town|hidden street)\)\s*$", "", s.strip(), flags=re.I)):
        nums.append(r)
    return tuple(nums)


def match_minimap(variants):
    """Match OCR'd minimap lines [street, map] against MeowDB's list.
    The map line decides; the street line and the map numbers break ties. Doesn't rely on
    MeowDB's street grouping (its headings may not match the minimap's street line)."""
    maps = _maps()
    if not maps or not variants:
        return None, None
    scored = []
    for lines in variants:
        if not re.search(r"[A-Za-z]{3}", " ".join(lines)):
            continue                                  # Korean client: can't match English names
        if len(lines) < 2:
            continue                                  # need both the street line and the map line
        street = lines[0].lower()
        name = lines[-1].lower()
        nums = _numbers(lines[-1])
        for m in maps:
            ns = difflib.SequenceMatcher(None, _norm(m["name"]), name).ratio()
            ms = (m.get("street") or "").lower()
            ss = difflib.SequenceMatcher(None, ms, street).ratio() if (street and ms) else 0.0
            same_nums = _numbers(m["name"]) == nums
            score = ns + 0.25 * ss + (0.2 if same_nums else -0.3)
            scored.append((score, ns, ss, same_nums, m))
    if not scored:
        return None, None
    scored.sort(key=lambda x: -x[0])
    best = scored[0]
    _debug_map(variants, scored[:5])
    score, ns, ss, same_nums, m = best
    # the map name must read well, or the street must confirm a weaker name read
    if same_nums and (ns >= 0.75 or (ns >= 0.45 and ss >= 0.75)):
        return m["id"], m["name"]
    return None, None


def _debug_map(variants, top):
    """Write what was read and the closest MeowDB names, to help fix a wrong match."""
    try:
        with open(os.path.join(meowdb.data_dir(), "map_debug.txt"), "w", encoding="utf-8") as f:
            f.write("minimap read: " + repr(variants) + "\n")
            for score, ns, ss, same, m in top:
                f.write(f"{score:.2f}  name={ns:.2f} street={ss:.2f} nums={'ok' if same else 'x'}  "
                        f"{m.get('street')} / {m['name']} ({m['id']})\n")
    except Exception:
        pass


def resolve_map(ocr_name, variants=None):
    """Return (id, name) for the minimap: remembered pick first, then a MeowDB name match."""
    saved = meowdb.load_assignments()
    if ocr_name in saved:
        return saved[ocr_name]["id"], saved[ocr_name]["name"]
    same_nums = [(k, v) for k, v in saved.items() if _numbers(k) == _numbers(ocr_name)]
    best = max(same_nums, key=lambda kv: difflib.SequenceMatcher(None, kv[0], ocr_name).ratio(), default=None)
    if best and difflib.SequenceMatcher(None, best[0], ocr_name).ratio() >= 0.75:
        return best[1]["id"], best[1]["name"]
    if variants:
        mid, name = match_minimap(variants)
        if mid:
            return mid, name
    return None, None


def load_map_detail(map_id):
    if map_id in MAP_CACHE:
        return MAP_CACHE[map_id]
    MAP_CACHE[map_id] = {"loading": True}
    try:
        MAP_CACHE[map_id] = meowdb.map_detail(map_id)
    except Exception as e:
        MAP_CACHE[map_id] = {"error": str(e)}
    return MAP_CACHE[map_id]


# ---------------------------------------------------------------- capture worker
def _stats(tracker):
    with TLOCK:
        return tracker.stats()


def vote(counter, value):
    if value:
        counter[value] += 1
    return counter.most_common(1)[0][0] if counter else None


class SlowReads:
    """Level badge, name/job and minimap are read on their own thread, a few times a second at most.
    These use Tesseract (slow, especially on Windows), and running them in the main loop made EXP and
    meso updates wait ~2 s each round."""

    def __init__(self):
        self.lock = threading.Lock()
        self.lv_votes, self.name_votes, self.job_votes = deque(maxlen=7), Counter(), Counter()
        self.latest = None
        self.ev = threading.Event()

    def start(self, exp, info):
        self.exp, self.info = exp, info
        threading.Thread(target=self._run, daemon=True).start()

    def offer(self, img, r, level_known):
        self.latest = (img, r, level_known)
        self.ev.set()

    def _run(self):
        t_lv = t_name = t_map = 0.0
        name_fails = 0
        map_key, map_votes = None, Counter()
        while True:
            self.ev.wait()
            self.ev.clear()
            img, r, level_known = self.latest
            now = time.time()
            try:
                # LV badge: only needed when EXP can't give the level (e.g. % only on screen)
                with self.lock:
                    n_lv = len(self.lv_votes)
                if now - t_lv > (60 if level_known or n_lv >= 5 else 3):
                    t_lv = now
                    lv = self.exp.read_level(img)
                    with self.lock:
                        if lv:
                            self.lv_votes.append(lv)
                    if debuglog.enabled():
                        debuglog.log("level", lv, f"exp-table={level_from_exp(*r)}", "",
                                     getattr(self.exp, "last_level_crop", None))
                with self.lock:
                    n_name = sum(self.name_votes.values())
                wait = 120 if n_name >= 4 else (30 if name_fails >= 10 else 2)
                if now - t_name > wait:
                    t_name = now
                    name, job = self.info.read_name_job(img)
                    if job:
                        m = difflib.get_close_matches(job, JOBS, n=1, cutoff=0.6)
                        job = m[0] if m else None
                    name_fails = 0 if name else name_fails + 1
                    with self.lock:
                        if name:
                            vote(self.name_votes, name)
                        vote(self.job_votes, job)
                if now - t_map > 2.5:                 # cheap when the minimap hasn't changed
                    t_map = now
                    t = self.info.read_map(img)
                    if t:
                        if map_key is None or difflib.SequenceMatcher(None, map_key, t).ratio() < 0.6:
                            map_votes.clear()            # looks like a different map
                        map_key = vote(map_votes, t)
                        with LOCK:
                            cur = dict(STATE["map"])
                        if cur.get("ocr") != map_key:
                            mid, mname = resolve_map(map_key, getattr(self.info, "map_variants", None))
                            if debuglog.enabled():
                                debuglog.log("map", map_key, mname or "unknown",
                                             repr(getattr(self.info, "map_variants", None)),
                                             getattr(self.info, "last_map_crop", None))
                            if mid or not cur.get("manual"):
                                cur = {"ocr": map_key, "id": mid, "name": mname}
                            else:
                                cur["ocr"] = map_key
                            cur["seen"] = None
                            set_state(map=cur)
            except Exception:
                traceback.print_exc()
            time.sleep(0.5)


SLOW = SlowReads()


def _mac_no_app_nap():
    """Stop macOS from throttling us (App Nap) while the game, not the tracker, is the active app."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSProcessInfo
        # NSActivityUserInitiatedAllowingIdleSystemSleep | NSActivityLatencyCritical
        tok = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(0x00FFFFFF & ~(1 << 20) | 0xFF00000000,
                                                                           "Reading the game screen")
        globals()["_NAP_TOKEN"] = tok                  # keep it alive for the whole run
    except Exception as e:
        readers.mac_log(f"couldn't disable App Nap: {e!r}")


def worker(tracker):
    _mac_no_app_nap()
    try:
        ocr = readers.make_backend()
    except Exception as e:
        set_state(status=f"OCR engine missing: {e}", status_kind="err")
        return
    exp = readers.ExpReader(ocr)
    info = readers.InfoReader(ocr, exp)
    # self-check: the digit templates must be present (a build that misses them silently gets worse)
    missing = [n for n, f in (("EXP digits", readers.glyphs), ("meso digits", readers.meso_glyphs)) if not f()]
    if missing:
        with LOCK:
            STATE["selfcheck"] = "Missing " + " and ".join(missing) + " templates: rebuild the app"
    prev, fails, polls = None, 0, 0
    SLOW.start(exp, info)
    known_level = None                       # last confirmed level; never goes back to "?"
    last_mesos, meso_streak = None, 0
    last_meso_t, after_gap = 0.0, False
    saved_levels = {}
    shown = None
    off = None

    while True:
        while CTRL:
            if CTRL.popleft() == "recal":
                exp.anchor = None

        if not readers.mac_can_capture():
            set_state(status="Allow Screen Recording for MSCWTracker in System Settings, then quit and reopen it",
                      status_kind="warn", stats=_stats(tracker))
            time.sleep(2)
            continue
        rect = readers.find_game_client_rect()
        if not rect:
            if readers.IS_MAC and time.time() - globals().get("_MAC_NF_LOG", 0) > 20:
                globals()["_MAC_NF_LOG"] = time.time()
                readers.mac_log_windows()
            set_state(status="MapleStory window not found" + (" (allow Screen Recording)" if readers.IS_MAC else ""),
                      status_kind="warn", stats=_stats(tracker))
            time.sleep(POLL_SECONDS)
            continue
        off = readers.offscreen(rect) if polls % 10 == 0 or off is None else off
        with LOCK:
            STATE["warn"] = ("Game window is partly off-screen: resize it to fit" if off
                             else STATE.get("selfcheck"))
        try:
            img = readers.grab(rect)
            ov = OVERLAY_RECT[0]
            if ov and not readers.WINDOW_ONLY[0]:    # never read our own overlay's numbers
                from PIL import ImageDraw
                ImageDraw.Draw(img).rectangle((ov[0] - rect[0] - 4, ov[1] - rect[1] - 4,
                                               ov[2] - rect[0] + 4, ov[3] - rect[1] + 4), fill=(0, 0, 0))
            r = exp.read(img)
            if debuglog.enabled():
                debuglog.log("exp", r, "", f"conf={getattr(exp, 'last_conf', 0):.2f}",
                             getattr(exp, "last_crop", None))
        except Exception as e:
            r = None
            set_state(status=f"Capture error: {e}", status_kind="warn")
            img = None

        # mesos: every round, independent of the EXP reading (EXP changes constantly while hunting)
        if img is not None:
            try:
                ms = info.read_mesos(img)               # every round (fast when unchanged)
                if ms is None and debuglog.enabled() and info.meso_miss:
                    debuglog.log("meso-miss", info.meso_miss, "", "", getattr(info, "last_meso_crop", None))
                now_t = time.time()
                if ms is not None:
                    with TLOCK:
                        if now_t - last_meso_t > 20 and tracker.meso_last is not None:
                            tracker.note_meso_gap()     # inventory was closed for a while
                        tracker.feed_mesos(ms, after_gap=now_t - last_meso_t > 20)
                        if debuglog.enabled():
                            debuglog.log("meso", ms, f"balance={tracker.meso_last} session=+{tracker.meso_gain}",
                                         f"recent={list(tracker._mh)} conf={getattr(info, 'last_meso_conf', 0):.2f} "
                                         f"{'RUNNING' if tracker.running else 'STOPPED'}",
                                         getattr(info, "last_meso_crop", None))
                    last_meso_t = now_t
            except Exception:
                traceback.print_exc()

        # accept a confident template read straight away; otherwise wait for a repeat
        if r and (r == prev or getattr(exp, "last_conf", 0) >= 0.85):
            fails = 0
            polls += 1
            levels_before = tracker.levels
            with TLOCK:
                tracker.feed(*r)
                leveled = tracker.levels > levels_before
                need = exp_needed(known_level) if (r[0] is None and known_level) else None
            if leveled:
                with SLOW.lock:
                    SLOW.lv_votes.clear()
                if known_level:
                    known_level += 1                 # show the new level right away; badge read confirms it
            SLOW.offer(img, r, known_level is not None and r[0] is not None)
            with SLOW.lock:                          # snapshot what the slow thread has read so far
                name_votes, job_votes, lv_votes = Counter(SLOW.name_votes), Counter(SLOW.job_votes), list(SLOW.lv_votes)
            cname = name_votes.most_common(1)[0][0] if name_votes else None
            if known_level is None and cname:
                known_level = load_level(cname)      # remembered from last time
            exact = level_from_exp(*r) if r[0] is not None else None   # from EXP and %
            if exact:
                known_level = exact
            elif len(lv_votes) >= 2:                 # otherwise the LV badge reading
                lv, n = Counter(lv_votes).most_common(1)[0]
                if n >= 2 and not (known_level and lv < known_level):
                    known_level = lv
            level = known_level
            if cname and level and saved_levels.get(cname) != level:
                save_level(cname, level)
                saved_levels[cname] = level
            stats = _stats(tracker)
            stats["exp"], stats["pct"] = r
            if r[0] is None and need:
                # % only on screen: estimate amounts from the EXP needed for this level
                stats["exp"] = int(r[1] / 100 * need)
                stats["exp_est"] = True
                if stats.get("pct_hr") is not None:
                    stats["exp_hr"] = stats["pct_hr"] / 100 * need
                stats["exp_to_level"] = int((100 - r[1]) / 100 * need)
                g = tracker.total_pct
                stats["gain"] = g / 100 * need if g else 0
            shown = r
            set_state(status="Tracking" if tracker.running else "Stopped", status_kind="ok",
                      stats=stats,
                      char={"name": name_votes.most_common(1)[0][0]
                            if name_votes and name_votes.most_common(1)[0][1] >= 2 else None,
                            "job": job_votes.most_common(1)[0][0] if job_votes else None,
                            "level": level})
        elif not r:
            fails += 1
            if fails >= 5:
                exp.anchor = None
                if sys.platform == "darwin" and time.time() - globals().get("_MAC_FAIL_LOG", 0) > 20:
                    globals()["_MAC_FAIL_LOG"] = time.time()
                    try:
                        a = np.asarray(img.convert("L").resize((160, 90)), dtype=np.float32)
                        readers.mac_log(f"can't read EXP: rect={rect} image={img.size} window_only="
                                        f"{readers.WINDOW_ONLY[0]} brightness={a.mean():.0f} contrast={a.std():.0f}")
                    except Exception as e:
                        readers.mac_log(f"can't read EXP: {e!r}")
                set_state(status="Can't read the EXP bar — is it covered?", status_kind="warn",
                          stats=_stats(tracker))
        elif shown and STATE.get("status_kind") == "ok":
            # EXP mid-change this round: still refresh mesos / timers on screen
            st = _stats(tracker)
            st["exp"], st["pct"] = shown
            if shown[0] is None:
                st["exp"] = None
            with LOCK:
                STATE["stats"] = st
        prev = r
        time.sleep(POLL_SECONDS)


def _levels_path():
    return os.path.join(meowdb.data_dir(), "levels.json")


def load_level(name):
    try:
        with open(_levels_path(), encoding="utf-8") as f:
            return json.load(f).get(name)
    except Exception:
        return None


def save_level(name, level):
    try:
        try:
            with open(_levels_path(), encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            d = {}
        d[name] = level
        with open(_levels_path(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass


def mark_problem():
    """User pressed 'Mark problem now': log a marker plus the current numbers."""
    with LOCK:
        st = dict(STATE.get("stats") or {})
        mp = dict(STATE.get("map") or {})
    debuglog.log("MARK", "user marked a problem", f"exp={st.get('exp')} pct={st.get('pct')} "
                 f"mesos={st.get('mesos')} session_mesos={st.get('meso_gain')}", repr(mp), only_on_change=False)


def toggle_debug():
    debuglog.set_enabled(not debuglog.enabled())
    with LOCK:
        STATE["debug"] = debuglog.folder() if debuglog.enabled() else None


def control(cmd, source="?"):
    debuglog.log("control", cmd, f"from {source}", "", only_on_change=False)
    with TLOCK:
        getattr(TRACKER, cmd)()
        stats = TRACKER.stats()
    with LOCK:
        STATE["stats"] = stats
        if STATE["status_kind"] == "ok":
            STATE["status"] = "Tracking" if stats["running"] else "Stopped"


def current_drops():
    """Drops for the current map without blocking the overlay (loads in the background)."""
    with LOCK:
        mid = STATE["map"].get("id")
    if not mid:
        return None
    if mid not in MAP_CACHE:
        MAP_CACHE[mid] = {"loading": True}
        threading.Thread(target=lambda: MAP_CACHE.update({mid: _fetch_detail(mid)}), daemon=True).start()
    return MAP_CACHE[mid]


def _fetch_detail(mid):
    try:
        return meowdb.map_detail(mid)
    except Exception as e:
        return {"error": str(e)}


def snapshot():
    with LOCK:
        return json.loads(json.dumps(STATE))


# ---------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = INDEX_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/state":
            with LOCK:
                self._json(STATE)
        elif self.path == "/api/maps":
            maps = _maps()
            self._json({"maps": maps} if maps else {"error": MAP_LIST["error"] or "no maps"})
        elif self.path == "/api/mapinfo":
            with LOCK:
                mid = STATE["map"].get("id")
            if not mid:
                self._json({"error": "no map selected"})
            else:
                self._json(load_map_detail(mid))
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}") if n else {}
        cmd = self.path.rsplit("/", 1)[-1]
        if cmd in ("start", "stop", "reset"):
            control(cmd, "dashboard")
            self._json({"ok": True})
        elif cmd == "recal":
            CTRL.append(cmd)
            self._json({"ok": True})
        elif cmd == "map":
            mid, name = str(data.get("id", "")), data.get("name", "")
            with LOCK:
                cur = dict(STATE["map"])
            if cur.get("ocr"):
                meowdb.save_assignment(cur["ocr"], mid, name)   # remember for next time
            cur.update({"id": mid, "name": name, "manual": True})
            set_state(map=cur)
            threading.Thread(target=load_map_detail, args=(mid,), daemon=True).start()
            self._json({"ok": True})
        elif cmd == "quit":
            self._json({"ok": True})
            threading.Timer(0.3, lambda: os._exit(0)).start()
        else:
            self.send_error(404)


def main():
    threading.Thread(target=worker, args=(TRACKER,), daemon=True).start()
    server, port = None, PORT
    for port in range(PORT, PORT + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    url = f"http://localhost:{port}" if server else None
    if server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"MSCW Tracker dashboard: {url}")

    try:
        from overlay import Overlay
        ov = Overlay(get_state=snapshot, action=control,
                     open_dashboard=lambda: url and webbrowser.open(url),
                     quit_app=lambda: os._exit(0), get_drops=current_drops,
                     report_rect=lambda r: OVERLAY_RECT.__setitem__(0, r),
                     toggle_debug=toggle_debug, mark_problem=mark_problem)
    except Exception as e:                     # no display / tkinter: dashboard only
        print("Overlay unavailable:", e)
        if not url:
            sys.exit(1)
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    ov.run()
    os._exit(0)


if __name__ == "__main__":
    main()
