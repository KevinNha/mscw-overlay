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
import threading
import time
import traceback
import webbrowser
from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import meowdb
import readers
from tracker import Tracker, level_from_exp
from web import INDEX_HTML

PORT = 8765
POLL_SECONDS = 0.6
JOBS = ["Beginner", "Warrior", "Fighter", "Page", "Spearman", "Crusader", "White Knight", "Dragon Knight",
        "Magician", "Wizard", "Cleric", "Mage", "Priest", "Archer", "Hunter", "Crossbowman", "Ranger", "Sniper",
        "Rogue", "Assassin", "Bandit", "Hermit", "Chief Bandit"]

LOCK = threading.Lock()
STATE = {"status": "Starting…", "status_kind": "warn", "stats": {}, "warn": None,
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
    The street line reads reliably, so it narrows the list; the map line then only has to be close."""
    maps = _maps()
    if not maps or not variants:
        return None, None
    best, best_score = None, 0.0
    for lines in variants:
        if not re.search(r"[A-Za-z]{3}", " ".join(lines)):
            continue                                  # Korean client: can't match English names
        street = lines[0].lower() if len(lines) > 1 else ""
        name = lines[-1].lower()
        for m in maps:
            ns = difflib.SequenceMatcher(None, _norm(m["name"]), name).ratio()
            ss = difflib.SequenceMatcher(None, (m.get("street") or "").lower(), street).ratio() if street else 0.5
            score = ns * 0.65 + ss * 0.35
            # "Beach I" vs "Beach II" differ by one letter: compare the map number exactly
            score += 0.15 if _numbers(m["name"]) == _numbers(lines[-1]) else -0.15
            if ss >= 0.75 and score > best_score:
                best, best_score = m, score
            # fallback when MeowDB groups the map under a different street name:
            # compare "street + map" text as a whole (e.g. "Kerning City Subway Line 2 <Area 3>")
            full = difflib.SequenceMatcher(None, _norm((m.get("street") or "") + " " + m["name"]),
                                           " ".join(lines).lower()).ratio()
            full2 = difflib.SequenceMatcher(None, _norm(m["name"]), " ".join(lines).lower()).ratio()
            fs = max(full, full2) + (0.1 if _numbers(m["name"]) == _numbers(lines[-1]) else -0.1)
            if fs >= 0.85 and fs > best_score:
                best, best_score = m, fs
    if best and best_score >= 0.6:
        return best["id"], best["name"]
    return None, None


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


def worker(tracker):
    try:
        ocr = readers.make_backend()
    except Exception as e:
        set_state(status=f"OCR engine missing: {e}", status_kind="err")
        return
    exp = readers.ExpReader(ocr)
    info = readers.InfoReader(ocr, exp)
    prev, fails, polls = None, 0, 0
    lv_votes, name_votes, job_votes = deque(maxlen=7), Counter(), Counter()
    known_level = None                       # last confirmed level; never goes back to "?"
    last_mesos, meso_streak = None, 0
    saved_levels = {}
    shown = None
    off = None
    map_key, map_votes = None, Counter()

    while True:
        while CTRL:
            if CTRL.popleft() == "recal":
                exp.anchor = None

        rect = readers.find_game_client_rect()
        if not rect:
            set_state(status="MapleStory window not found" + (" (allow Screen Recording)" if readers.IS_MAC else ""),
                      status_kind="warn", stats=_stats(tracker))
            time.sleep(POLL_SECONDS)
            continue
        off = readers.offscreen(rect) if polls % 10 == 0 or off is None else off
        with LOCK:
            STATE["warn"] = "Game window is partly off-screen: resize it to fit" if off else None
        try:
            img = readers.grab(rect)
            ov = OVERLAY_RECT[0]
            if ov:                                   # never read our own overlay's numbers
                from PIL import ImageDraw
                ImageDraw.Draw(img).rectangle((ov[0] - rect[0] - 4, ov[1] - rect[1] - 4,
                                               ov[2] - rect[0] + 4, ov[3] - rect[1] + 4), fill=(0, 0, 0))
            r = exp.read(img)
        except Exception as e:
            r = None
            set_state(status=f"Capture error: {e}", status_kind="warn")
            img = None

        # mesos: every round, independent of the EXP reading (EXP changes constantly while hunting)
        if img is not None:
            try:
                ms = info.read_mesos(img)               # every round (fast when unchanged)
                meso_streak = meso_streak + 1 if (ms is not None and ms == last_mesos) else 1
                last_mesos = ms
                if ms is not None:
                    prev_ms = tracker.meso_last
                    # a misread usually adds/drops a digit; a real pickup or sale keeps the digit count
                    # close, so only a change in digit count needs an extra confirmation
                    odd = prev_ms is not None and abs(len(str(ms)) - len(str(prev_ms))) >= 1 and \
                        abs(ms - prev_ms) > max(5000, prev_ms * 0.5)
                    # ordinary increases (pickups while looting) count straight away; the value changes
                    # every round while you loot, so waiting for a repeat would never catch up.
                    # Drops and odd jumps still need repeats (the tracker ignores flicker dips anyway).
                    plain_gain = prev_ms is not None and 0 < ms - prev_ms <= 5000 and \
                        len(str(ms)) == len(str(prev_ms))
                    need = 1 if plain_gain else (3 if odd else 2)
                    if meso_streak >= need:
                        with TLOCK:
                            tracker.feed_mesos(ms)
            except Exception:
                traceback.print_exc()

        if r and r == prev:                    # two identical reads in a row
            fails = 0
            polls += 1
            levels_before = tracker.levels
            with TLOCK:
                tracker.feed(*r)
                leveled = tracker.levels > levels_before
            try:
                if leveled:
                    lv_votes.clear()
                    if known_level:
                        known_level += 1             # show the new level right away; badge read confirms it
                if len(lv_votes) < 5 or polls % 50 == 0:
                    lv = exp.read_level(img)
                    if lv:
                        lv_votes.append(lv)
                if sum(name_votes.values()) < 4 or polls % 200 == 0:
                    name, job = info.read_name_job(img)
                    if job:
                        m = difflib.get_close_matches(job, JOBS, n=1, cutoff=0.6)
                        job = m[0] if m else None
                    if name:
                        vote(name_votes, name)
                    vote(job_votes, job)
                if polls % 12 == 1:
                    t = info.read_map(img)
                    if t:
                        if map_key is None or difflib.SequenceMatcher(None, map_key, t).ratio() < 0.6:
                            map_votes.clear()            # looks like a different map
                        map_key = vote(map_votes, t)
                        with LOCK:
                            cur = dict(STATE["map"])
                        if cur.get("ocr") != map_key:
                            mid, mname = resolve_map(map_key, getattr(info, "map_variants", None))
                            if mid or not cur.get("manual"):
                                cur = {"ocr": map_key, "id": mid, "name": mname}
                            else:
                                cur["ocr"] = map_key
                            # only show the raw minimap text when it reads cleanly
                            cur["seen"] = None
                            set_state(map=cur)
            except Exception:
                traceback.print_exc()
            cname = name_votes.most_common(1)[0][0] if name_votes else None
            if known_level is None and cname:
                known_level = load_level(cname)      # remembered from last time
            exact = level_from_exp(*r)               # from EXP and %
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
                set_state(status="Can't read the EXP bar — is it covered?", status_kind="warn",
                          stats=_stats(tracker))
        elif shown and STATE.get("status_kind") == "ok":
            # EXP mid-change this round: still refresh mesos / timers on screen
            st = _stats(tracker)
            st["exp"], st["pct"] = shown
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


def control(cmd):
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
            control(cmd)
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
                     report_rect=lambda r: OVERLAY_RECT.__setitem__(0, r))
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
