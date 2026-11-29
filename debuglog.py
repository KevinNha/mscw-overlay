"""Optional debug log: saves the small crops the tracker reads (EXP text, meso box, minimap,
level tiles) plus what it read and what it counted, so misreads can be diagnosed.
Off by default; toggled from the overlay's right-click menu. Never saves full screenshots."""

import csv
import os
import threading
import time

MAX_FILES = 3000          # oldest crops are deleted beyond this
_lock = threading.Lock()
_state = {"on": False, "dir": None, "n": 0, "last": {}}


def base_dir():
    d = os.path.join(os.path.expanduser("~"), ".mscw-tracker", "debug")
    os.makedirs(d, exist_ok=True)
    return d


def enabled():
    return _state["on"]


def folder():
    return _state["dir"]


def set_enabled(on):
    with _lock:
        if on and not _state["on"]:
            d = os.path.join(base_dir(), time.strftime("%Y%m%d-%H%M%S"))
            os.makedirs(d, exist_ok=True)
            _state.update(on=True, dir=d, n=0, last={})
            with open(os.path.join(d, "log.csv"), "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(["time", "kind", "read", "result", "details", "image"])
        elif not on:
            _state["on"] = False


def _prune(d):
    files = sorted((f for f in os.listdir(d) if f.endswith(".png")),
                   key=lambda f: os.path.getmtime(os.path.join(d, f)))
    for f in files[:-MAX_FILES]:
        try:
            os.remove(os.path.join(d, f))
        except OSError:
            pass


def log(kind, read, result="", details="", image=None, only_on_change=True):
    """Record one reading. With only_on_change, repeats of the same reading are skipped."""
    if not _state["on"]:
        return
    key = (str(read), str(result))
    if only_on_change and _state["last"].get(kind) == key:
        return
    with _lock:
        d = _state["dir"]
        if not d:
            return
        _state["last"][kind] = key
        _state["n"] += 1
        name = ""
        if image is not None:
            name = f"{_state['n']:05d}_{kind}.png"
            try:
                image.save(os.path.join(d, name))
            except Exception:
                name = ""
        with open(os.path.join(d, "log.csv"), "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([time.strftime("%H:%M:%S") + f".{int(time.time() * 10) % 10}",
                                    kind, read, result, details, name])
        if _state["n"] % 200 == 0:
            _prune(d)
