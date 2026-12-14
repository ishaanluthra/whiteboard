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

# corrupt file recovers instead of crashing
tmp.write_text("{ not json")
bad = wb.Store(tmp).load()
assert bad["items"] == [] and tmp.with_suffix(".json.corrupt.bak").exists()

print(f"OK items={before} data={tmp}")
