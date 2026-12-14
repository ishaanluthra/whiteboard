# agent.md — whiteboard

Personal brainstorming whiteboard. **One board, forever.** No open/save dialogs for
boards, no multiple documents. Run it, draw, close it — everything is auto-saved.

## Run

```bash
whiteboard                 # the installed command (~/.local/bin/whiteboard -> whiteboard.py)
python3 whiteboard.py      # same thing, from this folder
whiteboard --reset         # erase the saved board, start empty
whiteboard --data PATH     # use PATH as the board file (tests/dev)
```

## Architecture (single file: `whiteboard.py`, PyQt6 — no other deps)

- `Canvas` (QWidget): owns the item list, tools, pan/zoom, undo stacks, inline text editor.
  Coordinates: `scene = widget/zoom + offset`; painting uses one QTransform
  (`scale(zoom)` then `translate(-offset)`) so stroke widths are in scene units.
- Items are plain dicts (JSON-native): `stroke{points,color,width}`,
  `text{pos,text,color,size}`, `line{p1,p2,...}`, `rect|ellipse{rect:[x,y,w,h],...}`.
- `Store`: single JSON file at `$XDG_DATA_HOME/whiteboard/board.json`
  (default `~/.local/share/whiteboard/board.json`), atomic save (tmp + `os.replace`).
  Corrupt file → renamed to `board.json.corrupt.bak`, board starts empty. Never crashes on load:
  items are shape-checked by `_valid_item`.
- Autosave: `Canvas.changed` → debounced 250 ms `MainWindow.save_now`
  (items + view offset/zoom + settings + window geometry). Also saved on close.
- Theme: monochrome graphite HUD (`#0c0c0e` canvas, zinc-gray chrome, silver accents,
  glowing stroke underlay drawn in `draw_item`). No blue anywhere in the UI — keep it that way.
  Legacy ink `#232323` is remapped to `#e5e7eb` on load (`LEGACY_INK_MAP`), and a saved
  blue-black bg `#0a0e13` migrates to `#0c0c0e` — keep those when touching colors.
- Text editing: ONE persistent `_TextEditor` widget, shown/hidden per edit (never
  destroyed mid-event-loop — that aborted; see progress.md). The box auto-grows to fit
  content (`_fit_editor`, font-metrics based — do NOT trust the editor document's
  `size()`, it reported 3px height for 3 lines offscreen), wraps only past 85% of the
  canvas width, and stays anchored to its scene point through pan/zoom/resize
  (`_sync_editor`). Enter = newline, Ctrl+Enter = done, Esc = cancel, click-away commits,
  Ctrl++/Ctrl+-/Ctrl+wheel changes text size mid-edit (`_edit_size`). Editing existing
  text puts the cursor at the end (no select-all) and preserves its color/size unless changed.
  Canvas keyboard shortcuts never see editor keystrokes because they live in
  `Canvas.keyPressEvent` and the editor takes focus. Switching tools commits an open edit.

## Controls

| Tool | Key | Notes |
|---|---|---|
| Select | V | drag to move, double-click text to edit, Del deletes |
| Pen | P | freehand; click = dot |
| Eraser | E | drag over items to delete (size follows SIZE slider) |
| Text | T | click to place/edit inline |
| Line / Rect / Ellipse | L / R / O | Shift = snap 45° / square / circle |
| Fill (bucket) | B | inside a Rect/Ellipse fills it; on empty canvas sets board bg |
| Spray | S | drag for scattered dots (one undoable item per drag) |
| Pick (eyedropper) | I | click anything to steal its colour — Alt+click works in any tool |
| Zoom (magnifier) | Z | click zooms in at cursor, right-click zooms out |

## Images

- **Ctrl+V** pastes a clipboard image (copy one in the browser first), or a copied
  http(s) image URL (downloaded in a background thread), or duplicates a Ctrl+C'd item.
- **Drag & drop** image files or web images straight onto the canvas.
- **IMAGE** toolbar button opens a local image file.
- Stored *inside* the item as downscaled (≤1600px) base64 PNG — still one board file,
  no sidecar images. Display size clamped on insert; move/select/erase/undo/export all work.
- Decoding is cached (`decoded_image`) — never decode per paint. Downloads happen on a
  `QThreadPool` worker (`_ImageFetch`); decoding/adding happens on the GUI thread via signal.
- Ctrl+C on an image item also puts it on the system clipboard for other apps.

## Board background & fills

- `canvas.bg` (hex) is the board background: bucket on empty canvas sets it. It is part of
  undo snapshots and saved in `settings.bg`; PNG export uses it. Paint fills itself with it.
- Rect/Ellipse items may carry `"fill"`. The glow underlay is drawn unfilled, the core pass
  filled — see `draw_item`/`_draw_geometry(filled=...)`.

Pan: middle/right-drag or Space+drag · Zoom: wheel at cursor, Ctrl +/-/0 ·
Undo/redo Ctrl+Z / Ctrl+Shift+Z · Fit F · Export PNG Ctrl+E · Save Ctrl+S (autosave anyway)

## Gotchas (learned the hard way — don't reintroduce)

- **Never name an attribute `width`/`height` on a QWidget subclass** — it shadows
  `QWidget.width()` and paint aborts. Stroke size is `stroke_width`; `"width"` dict
  keys for items are fine.
- **Exceptions inside `paintEvent` abort the process** (no traceback through the Qt
  event loop). Debug painting by calling `canvas.paintEvent(None)` directly.
  Size args need `QSizeF`, `drawText` needs a `QPointF` (and draw text line-by-line).
- Qt's `QRectF(p, p)` zero-size rects are "empty" and vanish in unions — compute
  stroke bboxes from min/max instead. (Fixed in `item_bbox`.)
- Tkinter is unusable on this machine (`libtk8.6.so` missing) — that's why PyQt6.
- Toolbar buttons are `Qt.NoFocus` on purpose so canvas shortcuts keep working
  after a toolbar click. Dialogs (color/export) call `canvas.setFocus()` on return.

## Test

```bash
QT_QPA_PLATFORM=offscreen python3 test_whiteboard.py   # headless smoke + regression tests
```

Covers: pen/shape/text creation via real mouse events, undo/redo, eraser, autosave
round-trip, degenerate-shape rejection, text hit tolerance, undo-during-drag guard,
malformed-item sanitizing, legacy ink remap, corrupt-file recovery.
For a visual check, render offscreen and `grab()` the window to a PNG.
