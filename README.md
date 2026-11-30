# MSCW Tracker

A local EXP / mesos tracker for MapleStory Classic that runs a dashboard in your browser at `http://localhost:8765`.

It shows your character name, job, level and map, the EXP bar, EXP/h, %/h, time to next level, time training, mesos/h, a session chart, and the monsters and drops for your map (from MeowDB). You can start and stop it.

It only takes screenshots of the game window and reads them with OCR. It doesn't read game memory, inject anything, send input, or touch game files. The only website it contacts is MeowDB, for map drops, and those pages are cached for a week.

## Browser version (nothing to install)
Open https://kevinnha.github.io/mscw-overlay/ in Chrome or Edge, click **Share game window**, pick the
MapleStory window, then **Pop out overlay** for a small always-on-top window. Everything runs in the tab and
nothing is uploaded. It reads EXP and mesos; map, character name and MeowDB drops are desktop-only.

## Download
Go to the Actions tab, open the latest "Build tracker" run, and download from Artifacts:
- `MSCWTracker-windows` contains `MSCWTracker.exe`
- `MSCWTracker-mac` contains `MSCWTracker.app` (Apple Silicon only)

## Use
1. Run the game in windowed or borderless mode.
2. Start the tracker. A small always-on-top overlay appears. Drag it anywhere. Its buttons are pause/start, reset, open the browser dashboard (map drops and a chart), and close. Right-click the overlay and choose **Transparency** to make it see-through (100% down to 30% opaque); the choice is remembered.
3. **Mesos:** read whenever the inventory window is open. You don't need to keep it open; open it now and then (and right after shopping) and the tracker adds what you picked up in between.
4. **Map:** the first time you're on a map, click **change** next to the map name and pick it from the MeowDB list. The tracker remembers your choice for that map. With an English game client it usually finds the map by itself.

Saved data (cache and map choices) lives in `~/.mscw-tracker`.

### Windows
SmartScreen may warn because the exe isn't signed. Click More info, then Run anyway.

### Mac
The app isn't signed. If macOS says it's damaged, run this once in Terminal:

    xattr -cr /path/to/MSCWTracker.app

Then allow it under System Settings, Privacy & Security, Screen Recording, and reopen it.

## Debug log
Right-click the overlay and choose **Debug log: start / stop**. While it's on, the overlay shows a red **REC** dot, and the tracker saves the small crops it reads (EXP text, meso box, minimap, level tiles) plus what it read and counted to `~/.mscw-tracker/debug/<date-time>/` (a `log.csv` and PNGs, capped at 3,000 images). It never saves full screenshots. When something looks wrong, right-click and choose **Mark problem now** to add a marker to the log.

## Notes
- Drop rates are MeowDB's "OSMLib reference" rates. MeowDB notes they may differ in Classic World. Community drops are on the linked MeowDB pages.
- This is a fan-made tool, not affiliated with Nexon.
