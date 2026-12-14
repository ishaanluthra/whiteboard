# progress.md — whiteboard

Personal persistent brainstorming whiteboard: one board, auto-saved, opens in a
window, run via the `whiteboard` command (`~/.local/bin/whiteboard` → `whiteboard.py`).
Monochrome graphite HUD theme (gray, no blue). Python + PyQt6, single file, no build step.

## Status: done (v1.2 — grayscale theme)

- [x] Infinite canvas, dot grid, pan (middle/right/Space-drag), wheel-zoom at cursor
- [x] Tools: Select (move, double-click text edit, Del), Pen, Eraser, Text (inline editor),
      Line, Rect, Ellipse (Shift constraints)
- [x] MS Paint tools: Fill bucket (shapes + board background), Spray can, eyedropper (I / Alt+click),
      magnifier zoom (Z, right-click zooms out)
- [x] Images: Ctrl+V pastes clipboard images (copied from the browser) or image URLs (background
      download), drag & drop files/web images, IMAGE button for local files. Stored as base64 PNG
      inside the board item (≤1600px), cached decoding, fully persistent/undoable/exportable.
      Ctrl+C/V also duplicates non-image items; Ctrl+C on an image fills the system clipboard.
- [x] Colors (8 neon swatches + custom picker), SIZE slider (stroke width; text size grows with it)
- [x] Undo/redo (100-deep snapshots), Clear (confirm, undoable), Fit (F), Export PNG (Ctrl+E)
- [x] Persistence: single board file `~/.local/share/whiteboard/board.json`, atomic autosave
      (items + view + settings + window geometry), corrupt-file recovery with `.corrupt.bak`
- [x] `whiteboard` command installed in `~/.local/bin`; `--reset` and `--data` flags
- [x] Headless regression tests (`test_whiteboard.py`) + offscreen screenshot check

## Bugs found & fixed during review

1. `QRectF(QPointF, QSize)` TypeError in `paintEvent` → abort. Use `QSizeF`.
2. Attribute named `width` shadowed `QWidget.width()` → crashes in paint/fit. Renamed `stroke_width`.
3. `drawText(float, float, str)` invalid overload → use `QPointF` baseline; fixed again when
   multi-line text rendered on one line (draw per-line). (2)+(3) were invisible without
   calling `paintEvent` directly — exceptions in paint abort silently in the event loop.
4. Stroke bbox used zero-size rect unions (Qt treats them as empty) → eraser missed strokes. Min/max now.
5. Text hit-test ignored tolerance; single-point dots drew as unfilled rings; bare clicks saved
   degenerate lines; toolbar `Fit` didn't persist view; wheel-zoom left status % stale;
   undo mid-drag corrupted drag state; editing text recolored it; load trusted item shapes.
6. Focused-editor `deleteLater()` during commit aborted on deferred deletion → one persistent
   reused editor widget instead (hidden/shown, never destroyed).
7. Theme migration: pre-theme near-black ink (`#232323`) remapped to light ink on load.

## Verification

- `QT_QPA_PLATFORM=offscreen python3 test_whiteboard.py` — passes (mouse-event level tests,
  persistence round-trip, sanitizing, migration, corrupt recovery).
- Real launch on DISPLAY stayed alive 3 s under timeout (exit 124), no traceback.
- Offscreen screenshot eyeballed: HUD theme, glow strokes, 2-line text, selection box.
- v1.1: tests extended (clipboard paste, URL fetch via file://, bucket fill + bg undo, spray,
  magnifier, image pixel eyedropper, copy-buffer duplicate) — all pass. Real HTTPS fetch verified
  against a live PNG URL. Screenshot re-checked with filled shapes, spray, and a pasted image.
  Note: toolbar (now 15 controls) overflows into `»` below ~1150px window width; default 1240 fits.

## Deliberate non-features (keep it minimal)

No multiple boards/files, no accounts/sync, no multiplayer, no image import,
no layers, no installer/packaging. Export PNG covers "get it out".
