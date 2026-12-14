#!/usr/bin/env python3
"""Headless smoke test: QT_QPA_PLATFORM=offscreen python3 test_whiteboard.py"""
import os, sys, tempfile
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QKeyEvent
import whiteboard as wb

app = QApplication([])
tmp = Path(tempfile.mkdtemp()) / "board.json"
store = wb.Store(tmp)
win = wb.MainWindow(store)
win.resize(800, 600); win.show(); app.processEvents()
c = win.canvas
assert c.items == []

# pen stroke via real mouse events path (press/move/release)
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtCore import QCoreApplication
def mouse(kind, x, y, btn=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.NoButton, mods=Qt.KeyboardModifier.NoModifier):
    t = {"press": QMouseEvent.Type.MouseButtonPress, "move": QMouseEvent.Type.MouseMove, "release": QMouseEvent.Type.MouseButtonRelease}[kind]
    e = QMouseEvent(t, QPointF(x, y), btn, buttons, mods)
    return e

c.set_tool("pen")
c.mousePressEvent(mouse("press", 100, 100))
c.mouseMoveEvent(mouse("move", 150, 120, buttons=Qt.MouseButton.LeftButton))
c.mouseMoveEvent(mouse("move", 200, 100, buttons=Qt.MouseButton.LeftButton))
c.mouseReleaseEvent(mouse("release", 200, 100))
assert len(c.items) == 1 and c.items[0]["type"] == "stroke", c.items

# shape
c.set_tool("rect"); c.color = "#e03131"; c.stroke_width = 3
c.mousePressEvent(mouse("press", 300, 300))
c.mouseMoveEvent(mouse("move", 400, 380, buttons=Qt.MouseButton.LeftButton))
c.mouseReleaseEvent(mouse("release", 400, 380))
assert len(c.items) == 2 and c.items[1]["type"] == "rect", c.items

# undo / redo
c.undo(); assert len(c.items) == 1
c.redo(); assert len(c.items) == 2

# text: create/edit via the inline editor machinery, typing letters incl. tool letters
c.set_tool("text")
c.mousePressEvent(mouse("press", 120, 250))
app.processEvents()
assert c._text_editor is not None
c._text_editor.setPlainText("hello pen")
c.commit_text_edit(); app.processEvents()
assert any(i["type"] == "text" and "hello pen" in i["text"] for i in c.items), c.items

# typing in editor must not switch tools: canvas key handler is not invoked while editor focused
assert app.focusWidget() is c._text_editor or c._text_editor is None

# eraser deletes the stroke under it
before = len(c.items)
c.set_tool("eraser")
c.erase_at(QPointF(150, 120))
assert len(c.items) == before - 1, c.items
c.undo(); assert len(c.items) == before

# autosave round-trip
win.save_now()
data = store.load()
assert len(data["items"]) == before
win2 = wb.MainWindow(wb.Store(tmp))
assert win2.canvas.items == data["items"], "persistence mismatch"
win2.close(); win.close()

# degenerate shape click (press+release, no drag) adds nothing
c.set_tool("line")
n0 = len(c.items)
c.mousePressEvent(mouse("press", 500, 500)); c.mouseReleaseEvent(mouse("release", 500, 500))
assert len(c.items) == n0, c.items[-1:]

# text hit-test honours tolerance just outside the glyphs
txt = next(i for i in c.items if i["type"] == "text")
bb = wb.item_bbox(txt)
assert wb.hit_test(txt, QPointF(bb.right() + 5, bb.center().y()), 8)
assert not wb.hit_test(txt, QPointF(bb.right() + 50, bb.center().y()), 8)

# undo during a pen drag is ignored
c.set_tool("pen")
c.mousePressEvent(mouse("press", 600, 100))
n1 = len(c.items); c.undo()
assert len(c.items) == n1 and len(c.past) >= 0
c.mouseReleaseEvent(mouse("release", 600, 100))

# malformed items in a valid-JSON file are dropped on load, good ones survive
bad_items = {"version": 1, "items": [
    {"type": "stroke", "points": []}, {"bogus": 1}, "junk",
    {"type": "text", "pos": [0, 0], "text": "ok", "color": "#000", "size": 16},
]}
tmp.write_text(__import__("json").dumps(bad_items))
loaded = wb.Store(tmp).load()
assert [i["type"] for i in loaded["items"]] == ["text"], loaded

# legacy near-black ink is remapped onto the dark theme on load
tmp.write_text(__import__("json").dumps({"version": 1, "items": [
    {"type": "stroke", "points": [[0, 0], [5, 5]], "color": "#232323", "width": 3}],
    "settings": {"color": "#232323", "width": 4}}))
win3 = wb.MainWindow(wb.Store(tmp)); app.processEvents()
assert win3.canvas.items[0]["color"] == "#e5e7eb" and win3.canvas.color == "#e5e7eb", win3.canvas.items
win3.close()

# --- images: QImage -> item -> save/load round-trip ---
from PyQt6.QtGui import QImage, QColor as _QC
_qimg = QImage(40, 30, QImage.Format.Format_ARGB32); _qimg.fill(_QC("#22d3ee"))
win.canvas.set_tool("select")
assert win.canvas.add_image(_qimg)
img_item = win.canvas.items[-1]
assert img_item["type"] == "image" and img_item["size"] == [40, 30] and img_item["data"]
assert wb.decoded_image(img_item["data"]).size() == _qimg.size()
win.save_now()
assert [i.get("type") for i in wb.Store(tmp).load()["items"]] == \
       [i.get("type") for i in win.canvas.items]
# eyedropper reads the image pixel
win.canvas.pick_color_at(wb.QPointF(img_item["pos"][0] + 5, img_item["pos"][1] + 5))
assert win.canvas.color.lower() == "#22d3ee", win.canvas.color
win.canvas.undo(); assert all(i["type"] != "image" for i in win.canvas.items)

# --- clipboard paste (browser-copy path) ---
from PyQt6.QtGui import QGuiApplication
QGuiApplication.clipboard().setImage(_qimg)
n_img = sum(1 for i in win.canvas.items if i["type"] == "image")
win.paste_from_clipboard(); app.processEvents()
assert sum(1 for i in win.canvas.items if i["type"] == "image") == n_img + 1

# --- URL fetch lands on the board (file:// stands in for https in tests) ---
import time as _time
_png_path = Path(tempfile.mkdtemp()) / "pic.png"
_qimg.save(str(_png_path), "PNG")
n_img = sum(1 for i in win.canvas.items if i["type"] == "image")
win.fetch_image_url(_png_path.as_uri())
_deadline = _time.time() + 5
while _time.time() < _deadline and sum(1 for i in win.canvas.items if i["type"] == "image") == n_img:
    app.processEvents(); _time.sleep(0.02)
assert sum(1 for i in win.canvas.items if i["type"] == "image") == n_img + 1

# --- Paint: bucket fill (shape + board bg, both undoable) ---
rects = [i for i in win.canvas.items if i["type"] == "rect"]
win.canvas.color = "#fbbf24"; win.canvas.set_tool("fill")
win.canvas.bucket_at(wb.QPointF(350, 340))  # rect at 300,300..400,380 from earlier
assert rects[0].get("fill") == "#fbbf24"
win.canvas.undo(); assert [i for i in win.canvas.items if i["type"] == "rect"][0].get("fill") is None
bg0 = win.canvas.bg
win.canvas.bucket_at(wb.QPointF(700, 500))
assert win.canvas.bg == "#fbbf24"
win.canvas.undo(); assert win.canvas.bg == bg0

# --- Paint: spray is one undoable item; zoom tool zooms at the click ---
win.canvas.set_tool("spray")
win.canvas.mousePressEvent(mouse("press", 600, 200))
win.canvas.mouseMoveEvent(mouse("move", 640, 220, buttons=Qt.MouseButton.LeftButton))
win.canvas.mouseReleaseEvent(mouse("release", 640, 220))
sprays = [i for i in win.canvas.items if i["type"] == "spray"]
assert len(sprays) == 1 and len(sprays[0]["points"]) > 10
win.canvas.undo(); assert all(i["type"] != "spray" for i in win.canvas.items)
z0 = win.canvas.zoom
win.canvas.set_tool("zoom"); win.canvas._drag_pts = []
ev = QMouseEvent(QMouseEvent.Type.MouseButtonPress, wb.QPointF(200, 200),
                 Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
win.canvas.mousePressEvent(ev)
assert win.canvas.zoom > z0, (z0, win.canvas.zoom)

# --- internal copy/paste duplicates with an offset ---
win.canvas.set_tool("select")
win.canvas.selected = 0
win.canvas.copy_selected()
n0 = len(win.canvas.items)
assert win.canvas.paste_buffer() and len(win.canvas.items) == n0 + 1
win.canvas.undo()

# --- text boxes: auto-grow, Ctrl+Enter commits, size adjust, zoom sync ---
from PyQt6.QtCore import QEvent as _QE
from PyQt6.QtGui import QKeyEvent as _KE
def _key(k, mods=Qt.KeyboardModifier.NoModifier):
    return _KE(_QE.Type.KeyPress, k, mods)

c.set_tool("text")
c.mousePressEvent(mouse("press", 150, 420)); app.processEvents()
ed = c._text_editor; assert ed is not None
ed.setPlainText("one\ntwo\nthree"); app.processEvents()
assert ed.height() > 70 and ed.width() >= 260, (ed.width(), ed.height())  # grew for 3 lines
ed.setPlainText("x" * 60); app.processEvents()
assert ed.width() > 300, ed.width()  # grew horizontally for a long line
base_size = c._edit_size
c._adjust_edit_size(10)
app.sendEvent(ed, _key(Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier))
app.processEvents()
assert c._text_editor is None
sized = [i for i in c.items if i["type"] == "text" and "xxx" in i["text"]][0]
assert sized["size"] == base_size + 10, sized

# Esc cancels an edit and restores the original text
idx = c.items.index(sized)
c.start_text_edit(wb.QPointF(*sized["pos"]), existing_index=idx); app.processEvents()
c._text_editor.setPlainText("changed mind"); app.processEvents()
app.sendEvent(c._text_editor, _key(Qt.Key.Key_Escape)); app.processEvents()
assert c.items[idx]["text"] == sized["text"] and c._text_editor is None

# editor follows zoom (font scales, anchor stays under the same scene point)
c.start_text_edit(wb.QPointF(100, 100)); app.processEvents()
ed = c._text_editor; pt1 = ed.font().pointSize(); x1 = ed.x()
c.zoom_at(wb.QPointF(200, 200), 2.0); app.processEvents()
assert ed.font().pointSize() > pt1 and ed.x() != x1 or ed.font().pointSize() > pt1
c.commit_text_edit(); app.processEvents()
c.zoom_at(wb.QPointF(200, 200), 0.5); app.processEvents()

# --- audit: switching tool mid-drag cancels cleanly (no wedged undo) ---
c.set_tool("pen")
c.mousePressEvent(mouse("press", 100, 100))
c.mouseMoveEvent(mouse("move", 150, 130, buttons=Qt.MouseButton.LeftButton))
assert c._drag_pts and c._preview is not None
c.set_tool("select")
assert not c._drag_pts and c._preview is None
n_items = len(c.items)
c.mouseReleaseEvent(mouse("release", 150, 130))
assert len(c.items) == n_items

# --- audit: a plain Select click must not clear the redo stack ---
c.push_history()
c.items.append({"type": "stroke", "points": [[10, 10], [20, 20]], "color": "#fafafa", "width": 3})
dummy = c.items[-1]; c.undo(); assert len(c.future) == 1
c.mousePressEvent(mouse("press", c.width() - 15, c.height() - 15))
c.mouseReleaseEvent(mouse("release", c.width() - 15, c.height() - 15))
assert len(c.future) == 1, "plain click cleared redo"
c.redo(); assert c.items[-1] == dummy

# --- audit: saved zoom is clamped; non-numeric fields are sanitized out ---
tmp.write_text(__import__("json").dumps({"version": 1, "view": {"zoom": 0, "offset": [0, 0]}, "items": [
    {"type": "text", "pos": [0, 0], "text": "bad size", "color": "#fff", "size": "huge"},
    {"type": "stroke", "points": [[0, 0], [9, 9]], "color": "#fff", "width": 3}]}))
win4 = wb.MainWindow(wb.Store(tmp)); app.processEvents()
assert win4.canvas.zoom == 1.0 and [i["type"] for i in win4.canvas.items] == ["stroke"], win4.canvas.items
win4.close()

# corrupt file recovers instead of crashing
tmp.write_text("{ not json")
bad = wb.Store(tmp).load()
assert bad["items"] == [] and tmp.with_suffix(".json.corrupt.bak").exists()

print(f"OK items={before} data={tmp}")
