"""Small, cached reader for MeowDB (https://meowdb.com/msclassic) map/monster pages.

Only public HTML pages are read, one at a time, and cached on disk for a week,
so a map's drops are fetched once rather than every session.
Drop rates come from MeowDB's "OSMLib reference" table, which MeowDB itself notes
may differ from MapleStory Classic World. Community drops load via JavaScript
on MeowDB and are not available here - the UI links to the page for those.
"""

import hashlib
import html
import json
import os
import re
import time
import urllib.request

BASE = "https://meowdb.com/msclassic"
CACHE_DAYS = 7
UA = "Mozilla/5.0 (mscw-tracker; personal local EXP tracker)"


def data_dir():
    d = os.path.join(os.path.expanduser("~"), ".mscw-tracker")
    os.makedirs(os.path.join(d, "cache"), exist_ok=True)
    return d


def _get(url):
    key = hashlib.sha1(url.encode()).hexdigest()
    path = os.path.join(data_dir(), "cache", key + ".html")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_DAYS * 86400:
        with open(path, encoding="utf-8") as f:
            return f.read()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode("utf-8", "replace")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    time.sleep(0.4)                       # be gentle with the site
    return body


def _text(fragment):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


# ---------------------------------------------------------------- maps
def map_list():
    """[{id, name, street}] for every map on the A-Z index page."""
    page = _get(f"{BASE}/maps/all")
    token = re.compile(
        r"<h[1-6][^>]*>(?P<h>.*?)</h[1-6]>"
        r"|<a[^>]+href=\"(?:https://meowdb\.com)?/msclassic/maps/(?P<id>\d{6,12})\"[^>]*>(?P<a>.*?)</a>",
        re.S | re.I)
    out, seen, street = [], set(), ""
    for m in token.finditer(page):
        if m.group("h") is not None:
            street = re.sub(r"\s*\(\d+\)\s*$", "", _text(m.group("h")))
            continue
        mid, name = m.group("id"), _text(m.group("a"))
        if not name or mid in seen:
            continue
        seen.add(mid)
        out.append({"id": mid, "name": name, "street": street})
    return out


def map_detail(map_id):
    """{id, name, url, monsters: [{id, name, url, sprite, drops: [{item, rate}]}]}"""
    url = f"{BASE}/maps/{map_id}"
    page = _get(url)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I)
    name = _text(h1.group(1)) if h1 else map_id
    mons, seen = [], set()
    for m in re.finditer(r"<a[^>]+href=\"(?:https://meowdb\.com)?/msclassic/monsters/(\d+)\"[^>]*>(.*?)</a>",
                         page, re.S | re.I):
        mid = m.group(1)
        label = _text(m.group(2))
        if not label:
            alt = re.search(r"alt=\"([^\"]+)\"", m.group(2))
            label = html.unescape(alt.group(1)) if alt else ""
        if mid in seen:
            # a later link may carry the name when the first was only an image
            for x in mons:
                if x["id"] == mid and not x["name"] and label:
                    x["name"] = label
            continue
        seen.add(mid)
        mons.append({"id": mid, "name": label, "url": f"{BASE}/monsters/{mid}",
                     "sprite": f"{BASE}/monsters/sprites/mob_{mid}.png"})
    for mon in mons[:12]:
        try:
            info = monster_drops(mon["id"])
            mon["drops"] = info["drops"]
            if not mon["name"]:
                mon["name"] = info["name"]
        except Exception:
            mon["drops"] = []
    return {"id": map_id, "name": name, "url": url, "monsters": mons[:12]}


def monster_drops(monster_id):
    """{name, drops: [{item, rate}]} from the OSMLib reference table on the monster page."""
    page = _get(f"{BASE}/monsters/{monster_id}")
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I)
    name = _text(h1.group(1)) if h1 else f"#{monster_id}"
    drops = []
    i = page.find("OSMLib")
    if i >= 0:
        chunk = page[i:i + 60000]
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", chunk, re.S | re.I)
        for row in rows:
            cells = [_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
            rate = next((c for c in cells if re.fullmatch(r"[\d.]+\s*%", c)), None)
            item = next((c for c in cells if c and not re.fullmatch(r"[\d.]+\s*%", c)), None)
            if rate and item:
                drops.append({"item": item, "rate": rate.replace(" ", "")})
        if not drops:                     # not a table: fall back to "Item ... 12%" text
            for item, rate in re.findall(r"([A-Za-z][A-Za-z0-9'’ .\-()]{2,40}?)\s*:?\s*(\d+(?:\.\d+)?%)",
                                         _text(chunk)[:4000]):
                drops.append({"item": item.strip(), "rate": rate})
    # keep it short: highest rates first
    def pct(d):
        try:
            return float(d["rate"].rstrip("%"))
        except ValueError:
            return 0.0
    drops.sort(key=pct, reverse=True)
    return {"name": name, "drops": drops[:15]}


# ---------------------------------------------------------------- remembered picks
def _assign_path():
    return os.path.join(data_dir(), "map_assignments.json")


def load_assignments():
    try:
        with open(_assign_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_assignment(ocr_name, map_id, map_name):
    a = load_assignments()
    a[ocr_name] = {"id": map_id, "name": map_name}
    with open(_assign_path(), "w", encoding="utf-8") as f:
        json.dump(a, f, ensure_ascii=False, indent=1)
