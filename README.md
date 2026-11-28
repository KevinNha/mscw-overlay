# MapleStory Classic EXP Overlay

Small always-on-top window showing EXP/hour, %/hour, time to next level and session totals.

It only takes screenshots of the game window and reads the EXP text with OCR.
It does not read game memory, inject anything, send input, or touch game files.

## Download
Actions tab -> latest "Build overlay" run -> Artifacts:
- `MapleExpOverlay-windows` -> `MapleExpOverlay.exe`
- `MapleExpOverlay-mac` -> `MapleExpOverlay.app` (Apple Silicon)

## Use
- Run the game in windowed / borderless mode.
- Drag the overlay to move it; keep it off the EXP bar.
- Right-click (Mac: two-finger / Ctrl-click) for Reset, Recalibrate, Quit.

### Windows
SmartScreen may warn because the exe isn't signed: More info -> Run anyway.

### Mac
The app isn't signed. If macOS says it's damaged or can't be opened, run once in Terminal:

    xattr -cr /path/to/MapleExpOverlay.app

Then allow it under System Settings -> Privacy & Security -> Screen Recording, and reopen it.
