# whiteboard

One persistent brainstorming whiteboard. No files to open, no multiple documents,
no accounts — just run it, draw, close it. Everything auto-saves to a single board
and is exactly where you left it next time.

![whiteboard screenshot](screenshot.png)

Dark monochrome (graphite) UI, glowing strokes, infinite canvas.

## Install & run

Requires Python 3.10+ and PyQt6 (`pip install PyQt6`).

```bash
# run it directly
python3 whiteboard.py

# or install the `whiteboard` command into ~/.local/bin
ln -s "$PWD/whiteboard.py" ~/.local/bin/whiteboard
chmod +x whiteboard.py
whiteboard            # from then on, just this
whiteboard --reset    # erase the saved board and start empty
whiteboard --data PATH  # use a different board file
```

Your board lives at `~/.local/share/whiteboard/board.json`
(`$XDG_DATA_HOME/whiteboard/board.json`). Saves are atomic (temp file + rename)
and debounced; a corrupted board file is backed up to `board.json.corrupt.bak`
and you start fresh instead of crashing.

## Tools

| Tool | Key | Notes |
|---|---|---|
| Select | V | drag to move · double-click text to edit · Del deletes |
| Pen | P | freehand; click = dot |
| Eraser | E | drag over items to delete |
| Text | T | inline auto-growing box (see below) |
| Line / Rect / Ellipse | L / R / O | Shift = snap 45° / square / circle |
| Fill | B | click inside a shape to fill it · empty canvas sets board background |
| Spray | S | the classic can |
| Pick | I | eyedropper — Alt+click works from any tool |
| Zoom | Z | click zooms in, right-click zooms out |

Pan: middle/right-drag or Space+drag · Zoom: mouse wheel at cursor ·
Undo/redo: Ctrl+Z / Ctrl+Shift+Z · Fit: F · Export PNG: Ctrl+E

## Text boxes

Click with the Text tool and type — the box grows with your text and stays
anchored while you pan/zoom. **Enter** = new line, **Ctrl+Enter** = done,
**Esc** = cancel, click away = commit, **Ctrl+/− or Ctrl+wheel** resizes the text.
Double-click existing text to edit it (cursor at end, color/size preserved).

## Images

- **Ctrl+V** pastes an image from the clipboard (copy one in your browser first),
  or a copied image URL (downloaded in the background)
- **Drag & drop** image files or web images straight onto the canvas
- **IMAGE** button opens a local file

Images are stored inside the board file (downscaled base64 PNG) — still one board,
fully persistent, undoable, and included in PNG exports.
Ctrl+C/V duplicates items on the board; Ctrl+C on an image also copies it to the
system clipboard.

## Test

```bash
QT_QPA_PLATFORM=offscreen python3 test_whiteboard.py
```

Headless tests drive real mouse/keyboard events through creation, undo, eraser,
paste, URL fetch (via `file://`), fills, spray, text editing, persistence
round-trips, and corrupt/malformed board recovery.

## Project notes

- [`agent.md`](agent.md) — architecture and the gotchas (some learned by crashing)
- [`progress.md`](progress.md) — changelog and every bug found in audits

Single file (`whiteboard.py`), PyQt6 only, no build step, no dependencies beyond that.
