#!/usr/bin/env python3
"""whiteboard — one persistent brainstorming whiteboard. No files-to-open, no multiple boards.

Run it (`whiteboard`), draw/write, close it. Everything is auto-saved to a single
JSON file and restored exactly where you left it next time.

Data: $XDG_DATA_HOME/whiteboard/board.json  (default ~/.local/share/whiteboard/board.json)
Override for testing: WHITEBOARD_DATA=/path/to/board.json
"""
import argparse
import base64
import copy
import json
import math
import os
import random
import sys
from pathlib import Path
from urllib.request import Request, urlopen

from PyQt6.QtCore import (
    QBuffer, QByteArray, QIODevice, QObject, QPointF, QSizeF, Qt,
    QRectF, QRunnable, QThreadPool, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter,
    QPainterPath, QPen, QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication, QColorDialog, QFileDialog, QLabel, QMainWindow,
    QPlainTextEdit, QPushButton, QSlider, QToolBar, QWidget,
)

APP_NAME = "whiteboard"
FORMAT_VERSION = 1
BG = QColor("#0c0c0e")          # neutral charcoal, no blue cast
GRID = QColor("#26262b")
DEFAULT_INK = "#e5e7eb"
SWATCHES = ["#fafafa", "#d4d4d8", "#f87171", "#fbbf24", "#4ade80", "#fb923c", "#e879f9", "#a1a1aa"]
LEGACY_INK_MAP = {"#232323": "#e5e7eb"}  # pre-theme boards: near-black ink on dark canvas
TOOLS = [
    ("select", "Select", "V", Qt.CursorShape.ArrowCursor),
    ("pen", "Pen", "P", Qt.CursorShape.CrossCursor),
    ("eraser", "Eraser", "E", Qt.CursorShape.CrossCursor),
    ("text", "Text", "T", Qt.CursorShape.IBeamCursor),
    ("line", "Line", "L", Qt.CursorShape.CrossCursor),
    ("rect", "Rect", "R", Qt.CursorShape.CrossCursor),
    ("ellipse", "Ellipse", "O", Qt.CursorShape.CrossCursor),
    ("fill", "Fill", "B", Qt.CursorShape.CrossCursor),
    ("spray", "Spray", "S", Qt.CursorShape.CrossCursor),
    ("picker", "Pick", "I", Qt.CursorShape.CrossCursor),
    ("zoom", "Zoom", "Z", Qt.CursorShape.CrossCursor),
]


_IMAGE_CACHE: dict = {}


def decoded_image(data_b64: str) -> QImage:
    """Decode (once, cached) a stored base64 image. Painting must never re-decode per frame."""
    key = (len(data_b64), hash(data_b64))
    img = _IMAGE_CACHE.get(key)
    if img is None:
        if len(_IMAGE_CACHE) > 24:
            _IMAGE_CACHE.clear()
        img = QImage.fromData(base64.b64decode(data_b64))
        _IMAGE_CACHE[key] = img
    return img


def image_to_b64(img: QImage, max_dim: int = 1600) -> str:
    """Downscale huge pastes for storage, encode PNG, return base64."""
    if max(img.width(), img.height()) > max_dim:
        img = img.scaledToWidth(max_dim, Qt.TransformationMode.SmoothTransformation) \
            if img.width() >= img.height() else \
            img.scaledToHeight(max_dim, Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer(); buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG"); buf.close()
    return base64.b64encode(bytes(buf.data())).decode()


def fetch_image_bytes(url: str, limit: int = 25 * 1024 * 1024) -> bytes:
    if not url.startswith(("http://", "https://", "file://")):
        raise ValueError("only http(s) image URLs")
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) whiteboard/1.0"})
    with urlopen(req, timeout=15) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("image too large (>25 MB)")
    return data


class _FetchSignals(QObject):
    done = pyqtSignal(bytes, str)
    failed = pyqtSignal(str)


class _ImageFetch(QRunnable):
    """Download on a pool thread; bytes return via signal and are decoded/added
    on the GUI thread — nothing GUI is ever touched off-thread."""

    def __init__(self, url: str, signals: _FetchSignals):
        super().__init__()
        self.url, self.signals = url, signals

    def run(self):
        try:
            self.signals.done.emit(fetch_image_bytes(self.url), self.url)
        except Exception as e:  # surfaced in the status bar, never fatal
            self.signals.failed.emit(f"{self.url}: {e}")


def _mime_image(mime) -> QImage:
    """Best-effort QImage from mime data (browser drags usually carry URLs,
    handled in dropEvent; this covers in-app image drags)."""
    if mime.hasImage():
        data = mime.data("application/x-qt-image")
        if data:
            return QImage.fromData(bytes(data))
    return QImage()


def dist_point_segment(p: QPointF, a: QPointF, b: QPointF) -> float:
    ax, ay, bx, by, px, py = a.x(), a.y(), b.x(), b.y(), p.x(), p.y()
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def item_bbox(item: dict) -> QRectF:
    t = item["type"]
    if t == "stroke":
        pts = [QPointF(*p) for p in item["points"]]
        xs = [p.x() for p in pts]; ys = [p.y() for p in pts]
        r = QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        pad = item.get("width", 3) / 2 + 2
        return r.adjusted(-pad, -pad, pad, pad)
    if t in ("line",):
        (x1, y1), (x2, y2) = item["p1"], item["p2"]
        pad = item.get("width", 3) / 2 + 2
        return QRectF(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)).adjusted(-pad, -pad, pad, pad)
    if t in ("rect", "ellipse"):
        x, y, w, h = item["rect"]
        pad = item.get("width", 3) / 2 + 2
        return QRectF(x, y, w, h).adjusted(-pad, -pad, pad, pad)
    if t == "image":
        x, y = item["pos"]; w, h = item["size"]
        return QRectF(x, y, w, h)
    if t == "spray":
        pts = [QPointF(*pt) for pt in item["points"]]
        xs = [p.x() for p in pts]; ys = [p.y() for p in pts]
        rad = item.get("radius", 12)
        return QRectF(min(xs) - rad, min(ys) - rad, (max(xs) - min(xs)) + 2 * rad, (max(ys) - min(ys)) + 2 * rad)
    if t == "text":
        font = QFont("Sans Serif", item.get("size", 20))
        fm = QFontMetrics(font)
        lines = str(item.get("text", "")).split("\n") or [""]
        w = max((fm.horizontalAdvance(line) for line in lines), default=10)
        return QRectF(item["pos"][0], item["pos"][1], max(w, 10), fm.lineSpacing() * len(lines))
    return QRectF()


def hit_test(item: dict, scene_p: QPointF, tol: float) -> bool:
    t = item["type"]
    bb = item_bbox(item)
    if not bb.adjusted(-tol, -tol, tol, tol).contains(scene_p):
        return False
    if t == "stroke":
        pts = [QPointF(*p) for p in item["points"]]
        thresh = max(tol, item.get("width", 3) / 2)
        if len(pts) == 1:
            return math.hypot(scene_p.x() - pts[0].x(), scene_p.y() - pts[0].y()) <= thresh
        return any(dist_point_segment(scene_p, pts[i], pts[i + 1]) <= thresh for i in range(len(pts) - 1))
    if t == "line":
        return dist_point_segment(scene_p, QPointF(*item["p1"]), QPointF(*item["p2"])) <= max(tol, item.get("width", 3) / 2)
    if t == "image":
        return True  # already inside the tolerance-expanded bbox above
    if t == "spray":
        return any(math.hypot(scene_p.x() - pt[0], scene_p.y() - pt[1]) <= item.get("radius", 12) + tol
                   for pt in item["points"])
    if t == "text":
        return bb.adjusted(-tol, -tol, tol, tol).contains(scene_p)
    if t == "rect":
        x, y, w, h = item["rect"]
        # interior counts so thin outlines are easy to grab
        return x - tol <= scene_p.x() <= x + w + tol and y - tol <= scene_p.y() <= y + h + tol
    if t == "ellipse":
        x, y, w, h = item["rect"]
        if w <= 0 or h <= 0:
            return False
        cx, cy, rx, ry = x + w / 2, y + h / 2, w / 2 + tol, h / 2 + tol
        return ((scene_p.x() - cx) / rx) ** 2 + ((scene_p.y() - cy) / ry) ** 2 <= 1.0
    return False


class _TextEditor(QPlainTextEdit):
    lost_focus = pyqtSignal()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.lost_focus.emit()


class Canvas(QWidget):
    changed = pyqtSignal()          # items mutated -> autosave
    selection_changed = pyqtSignal(object)
    request_export = pyqtSignal()
    request_save = pyqtSignal()
    request_zoom = pyqtSignal(float)
    request_paste = pyqtSignal()
    color_picked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.items: list[dict] = []
        self.tool = "pen"
        self.color = DEFAULT_INK
        self.stroke_width = 4
        self.zoom = 1.0
        self.offset = QPointF(0, 0)  # scene coords visible at viewport (0,0)
        self.selected: int | None = None
        self._drag_pts: list[QPointF] = []
        self._shape_start: QPointF | None = None
        self._preview: dict | None = None
        self._moving: QPointF | None = None
        self._move_start_pos = None
        self._move_original = None
        self._panning: QPointF | None = None
        self._panning_offset = None
        self._space_down = False
        self._erase_snapshot_taken = False
        self._text_editor: QPlainTextEdit | None = None
        self._editing_index: int | None = None
        self.past: list[list[dict]] = []
        self.future = []
        self.bg = "#0c0c0e"  # board background colour (bucket on empty canvas), persisted
        self._copy_buffer: dict | None = None
        self._edit_scene_pos: QPointF | None = None
        self._edit_size: int = 16
        self._spray_pts: list[list[float]] = []
        self.setAcceptDrops(True)

    # ---------- coordinate helpers ----------
    def to_scene(self, widget_p: QPointF) -> QPointF:
        return widget_p / self.zoom + self.offset

    def to_widget(self, scene_p: QPointF) -> QPointF:
        return (scene_p - self.offset) * self.zoom

    def visible_scene_rect(self) -> QRectF:
        return QRectF(self.offset, QSizeF(self.width() / self.zoom, self.height() / self.zoom))

    # ---------- history ----------
    def _snapshot(self):
        return (copy.deepcopy(self.items), self.bg)

    def push_history(self):
        self.past.append(self._snapshot())
        if len(self.past) > 100:
            self.past.pop(0)
        self.future.clear()

    def undo(self):
        if self._drag_pts or self._moving is not None or self._preview is not None or self._shape_start is not None:
            return
        if not self.past:
            return
        self.future.append(self._snapshot())
        self.items, self.bg = self.past.pop()
        self.selected = None
        self.update(); self.changed.emit()

    def redo(self):
        if self._drag_pts or self._moving is not None or self._preview is not None or self._shape_start is not None:
            return
        if not self.future:
            return
        self.past.append(self._snapshot())
        self.items, self.bg = self.future.pop()
        self.selected = None
        self.update(); self.changed.emit()

    def set_tool(self, tool: str):
        if getattr(self, "_text_editor", None) is not None:
            self.commit_text_edit()
        # cancel half-finished drags so no stale preview/points can wedge undo
        self._drag_pts = []
        self._spray_pts = []
        self._preview = None
        self._shape_start = None
        self._moving = None
        self._move_original = None
        self.tool = tool
        cursor = next(c for k, _, _, c in TOOLS if k == tool)
        self.setCursor(cursor)
        self.selected = None if tool != "select" else self.selected
        self.update()

    def clear_all(self):
        if not self.items:
            return
        self.push_history()
        self.items = []
        self.selected = None
        self.update(); self.changed.emit()

    def fit(self):
        if not self.items or self.width() == 0:
            self.offset, self.zoom = QPointF(0, 0), 1.0
            self.update(); self.changed.emit(); return
        bb = QRectF()
        for it in self.items:
            bb |= item_bbox(it)
        if bb.isEmpty():
            return
        margin = 40
        avail = QRectF(margin, margin, max(self.width() - 2 * margin, 10), max(self.height() - 2 * margin, 10))
        z = min(avail.width() / max(bb.width(), 1), avail.height() / max(bb.height(), 1))
        self.zoom = max(0.05, min(z, 4.0))
        self.offset = bb.center() - QPointF(self.width() / (2 * self.zoom), self.height() / (2 * self.zoom))
        self.update(); self.changed.emit()

    # ---------- painting ----------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(self.bg))
        # dot grid (screen space, so dots stay round at any zoom)
        spacing = 25 * self.zoom
        if spacing >= 6:
            vr = self.visible_scene_rect()
            x0 = math.floor(vr.left() / 25) * 25
            y0 = math.floor(vr.top() / 25) * 25
            p.setPen(GRID)
            y = y0
            while y <= vr.bottom():
                x = x0
                while x <= vr.right():
                    sp = self.to_widget(QPointF(x, y))
                    p.drawPoint(sp)
                    x += 25
                y += 25
        p.save()
        p.scale(self.zoom, self.zoom)
        p.translate(-self.offset.x(), -self.offset.y())
        for i, item in enumerate(self.items):
            self.draw_item(p, item)
            if i == self.selected and self.tool == "select":
                bb = item_bbox(item)
                pen = QPen(QColor("#d4d4d8"))
                pen.setStyle(Qt.PenStyle.DashLine)
                pen.setWidthF(1.5 / self.zoom)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(bb.adjusted(-4 / self.zoom, -4 / self.zoom, 4 / self.zoom, 4 / self.zoom))
        if self._preview is not None:
            self.draw_item(p, self._preview)
        p.restore()

    @staticmethod
    def draw_item(p: QPainter, item: dict):
        t = item["type"]
        if t != "text":
            # glow underlay: same geometry, wide translucent pen
            glow = QColor(item.get("color", DEFAULT_INK)); glow.setAlpha(52)
            gpen = QPen(glow); gpen.setWidthF(item.get("width", 3) * 2.6)
            gpen.setCapStyle(Qt.PenCapStyle.RoundCap); gpen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(gpen); p.setBrush(Qt.BrushStyle.NoBrush)
            Canvas._draw_geometry(p, item, filled=False)
        pen = QPen(QColor(item.get("color", DEFAULT_INK)))
        pen.setWidthF(item.get("width", 3))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        Canvas._draw_geometry(p, item, filled=True) if t != "text" else Canvas._draw_text(p, item)

    @staticmethod
    def _draw_geometry(p: QPainter, item: dict, filled: bool = True):
        t = item["type"]
        if t == "image":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawImage(QRectF(item["pos"][0], item["pos"][1], item["size"][0], item["size"][1]),
                        decoded_image(item["data"]))
            return
        if t == "spray":
            r = max(0.6, item.get("width", 2) / 2)
            p.setBrush(p.pen().color())
            for pt in item["points"]:
                p.drawEllipse(QRectF(pt[0] - r, pt[1] - r, 2 * r, 2 * r))
            p.setBrush(Qt.BrushStyle.NoBrush)
            return
        if t == "stroke":
            pts = [QPointF(*pt) for pt in item["points"]]
            if len(pts) == 1:
                r = item.get("width", 3) / 2
                p.setBrush(p.pen().color())
                p.drawEllipse(QRectF(pts[0].x() - r, pts[0].y() - r, 2 * r, 2 * r))
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                path = QPainterPath(pts[0])
                for pt in pts[1:]:
                    path.lineTo(pt)
                p.drawPath(path)
        elif t == "line":
            p.drawLine(QPointF(*item["p1"]), QPointF(*item["p2"]))
        elif t == "rect":
            x, y, w, h = item["rect"]
            if filled and item.get("fill"):
                p.setBrush(QColor(item["fill"]))
            p.drawRect(QRectF(x, y, w, h))
        elif t == "ellipse":
            x, y, w, h = item["rect"]
            if filled and item.get("fill"):
                p.setBrush(QColor(item["fill"]))
            p.drawEllipse(QRectF(x, y, w, h))
        elif t == "text":
            Canvas._draw_text(p, item)

    @staticmethod
    def _draw_text(p: QPainter, item: dict):
        font = QFont("Sans Serif", item.get("size", 20))
        p.setFont(font)
        # pos is top-left; drawText(QPointF) takes a baseline point and
        # does not break lines itself, so draw line by line.
        fm = QFontMetrics(font)
        for i, line in enumerate(str(item.get("text", "")).split("\n")):
            p.drawText(QPointF(item["pos"][0], item["pos"][1] + fm.ascent() + i * fm.lineSpacing()), line)

    def render_export(self, image_painter: QPainter, bb: QRectF, scale: float):
        image_painter.save()
        image_painter.scale(scale, scale)
        image_painter.translate(-bb.x(), -bb.y())
        for item in self.items:
            self.draw_item(image_painter, item)
        image_painter.restore()

    # ---------- images (paste / drop / file / URL) ----------
    def visible_center(self) -> QPointF:
        return self.offset + QPointF(self.width() / (2 * self.zoom), self.height() / (2 * self.zoom))

    def add_image(self, img: QImage, at: QPointF | None = None) -> bool:
        """Add a QImage as a board item: stored base64-PNG in the item, no side files."""
        if img.isNull():
            return False
        w, h = img.width(), img.height()
        vw, vh = self.width() / self.zoom, self.height() / self.zoom
        scale = min([1.0, 900 / max(w, h)] + ([vw * 0.7 / w, vh * 0.7 / h] if vw > 0 else []))
        disp_w, disp_h = max(1, round(w * scale)), max(1, round(h * scale))
        center = at if at is not None else self.visible_center()
        pos = [center.x() - disp_w / 2, center.y() - disp_h / 2] if at is None else [at.x(), at.y()]
        self.push_history()
        self.items.append({"type": "image", "pos": pos, "size": [disp_w, disp_h],
                           "data": image_to_b64(img)})
        self.selected = len(self.items) - 1
        self.selection_changed.emit(self.selected)
        self.update(); self.changed.emit()
        return True

    def add_image_bytes(self, data: bytes, at: QPointF | None = None) -> bool:
        return self.add_image(QImage.fromData(data), at)

    def copy_selected(self):
        if self.selected is None or not (0 <= self.selected < len(self.items)):
            return
        self._copy_buffer = copy.deepcopy(self.items[self.selected])
        if self._copy_buffer["type"] == "image":
            QGuiApplication.clipboard().setImage(decoded_image(self._copy_buffer["data"]))

    def paste_buffer(self) -> bool:
        """Duplicate the internally-copied item, offset so it doesn't hide the original."""
        if self._copy_buffer is None:
            return False
        self.push_history()
        self.items.append(copy.deepcopy(self._copy_buffer))
        self.selected = len(self.items) - 1
        self.move_item(self.selected, QPointF(24, 24))
        self.selection_changed.emit(self.selected)
        self.update(); self.changed.emit()
        return True

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()

    def dropEvent(self, event):
        mime = event.mimeData()
        at = self.to_scene(event.position())
        placed = False
        offset = QPointF(0, 0)
        for url in mime.urls():
            place = at + offset; offset += QPointF(28, 28)
            if url.isLocalFile():
                try:
                    placed = self.add_image_bytes(Path(url.toLocalFile()).read_bytes(), place) or placed
                except OSError:
                    pass
            elif url.scheme() in ("http", "https") and hasattr(self.window(), "fetch_image_url"):
                self.window().fetch_image_url(url.toString(), place)
                placed = True
        if not placed and mime.hasImage():
            placed = self.add_image(_mime_image(mime), at)
        if placed:
            event.acceptProposedAction()

    # ---------- Paint tools: bucket fill, eyedropper, spray, magnifier ----------
    def zoom_at(self, widget_p: QPointF, factor: float):
        before = self.to_scene(widget_p)
        self.zoom = max(0.05, min(8.0, self.zoom * factor))
        self.offset = before - widget_p / self.zoom
        self.update(); self.changed.emit()
        self._sync_editor()

    def bucket_at(self, sp: QPointF):
        """MS Paint bucket: inside a rect/ellipse sets its fill; on empty canvas sets the board bg colour."""
        idx = self.pick(sp)
        if idx is not None and self.items[idx]["type"] in ("rect", "ellipse"):
            if self.items[idx].get("fill") == self.color:
                return
            self.push_history()
            self.items[idx]["fill"] = self.color
            self.changed.emit(); self.update()
        elif idx is None:
            if self.bg.lower() == self.color.lower():
                return
            self.push_history()
            self.bg = self.color
            self.changed.emit(); self.update()
        else:
            bar = self.window().statusBar() if hasattr(self.window(), "statusBar") else None
            if bar:
                bar.showMessage("Fill works on Rect/Ellipse outlines — or on empty canvas for the board background")

    def pick_color_at(self, sp: QPointF):
        """Eyedropper: colour of the topmost item under the point (exact pixel for images), else the bg."""
        hexcol = self.bg
        for i in range(len(self.items) - 1, -1, -1):
            item = self.items[i]
            if not hit_test(item, sp, 8 / self.zoom):
                continue
            if item["type"] == "image":
                img = decoded_image(item["data"])
                if not img.isNull() and item["size"][0] > 0 and item["size"][1] > 0:
                    px = min(img.width() - 1, max(0, int((sp.x() - item["pos"][0]) / item["size"][0] * img.width())))
                    py = min(img.height() - 1, max(0, int((sp.y() - item["pos"][1]) / item["size"][1] * img.height())))
                    hexcol = img.pixelColor(px, py).name()
                else:
                    hexcol = item.get("color", DEFAULT_INK)
            else:
                hexcol = item.get("color", DEFAULT_INK)
            break
        self.color = hexcol
        self.color_picked.emit(hexcol)

    def spray_at(self, sp: QPointF):
        radius = 6 + self.stroke_width * 2.5
        for _ in range(28):
            ang = random.uniform(0, 2 * math.pi)
            r = radius * math.sqrt(random.random())
            self._spray_pts.append([sp.x() + r * math.cos(ang), sp.y() + r * math.sin(ang)])
        self._preview = {"type": "spray", "points": list(self._spray_pts), "radius": radius,
                         "color": self.color, "width": max(1, self.stroke_width // 2)}
        self.update()

    # ---------- text editing (inline) ----------
    # Behaviour: the box auto-grows with the text (Paint-style), follows the
    # scene anchoring while you pan/zoom mid-edit, Enter = new line,
    # Ctrl+Enter = done, Esc = cancel, clicking away commits,
    # Ctrl+++/Ctrl+-/Ctrl+wheel resizes the text while editing.
    def start_text_edit(self, scene_pos: QPointF, existing_index: int | None = None):
        if self._text_editor is not None:
            self.commit_text_edit()
        existing = None
        if existing_index is not None:
            existing = self.items[existing_index]
            scene_pos = QPointF(*existing["pos"])
        editor = getattr(self, "_editor", None)
        if editor is None:
            editor = _TextEditor(self)
            editor.setPlaceholderText("type… · Ctrl+Enter done · Esc cancel · Ctrl+scroll = size")
            editor.setFrameShape(editor.Shape.NoFrame)
            editor.setStyleSheet("background: rgba(18,18,20,242); color: #e5e7eb; border: 1px dashed #a1a1aa; selection-background-color: #3f3f46;")
            editor.installEventFilter(self)
            editor.lost_focus.connect(self._on_editor_lost_focus)
            editor.textChanged.connect(self._fit_editor)
            self._editor = editor
        # editor state first: font/fit derive from these
        self._edit_scene_pos = QPointF(scene_pos)
        self._edit_size = int(existing.get("size", 12 + self.stroke_width)) if existing else 12 + self.stroke_width
        orig_text = str(existing.get("text", "")) if existing else None
        orig_size = self._edit_size
        editor.setFont(self._editor_font())
        editor.setPlainText(str(existing.get("text", "")) if existing else "")
        self._text_editor = editor
        self._editing_index = existing_index
        editor.show()
        self._fit_editor()  # may not have run during setPlainText (guard: no active editor yet)
        editor.setFocus()
        editor.moveCursor(QTextCursor.MoveOperation.End)

        def finish(commit=True, _orig=orig_text, _idx=existing_index, _orig_size=orig_size):
            if self._text_editor is not editor:
                return
            text = editor.toPlainText().rstrip()
            size = self._edit_size
            pos = self._edit_scene_pos
            self._text_editor = None
            self._editing_index = None
            self._finish_text = None
            self._edit_scene_pos = None
            editor.hide()  # reused next edit; hide() focus-out is now a no-op (guard above)
            self.setFocus()
            if not commit:
                return
            if _idx is not None:
                if text.strip():
                    if text != _orig or size != _orig_size:
                        self.push_history()
                        self.items[_idx]["text"] = text  # keep the item's own colour
                        self.items[_idx]["size"] = size
                        self.changed.emit()
                else:
                    self.push_history()
                    del self.items[_idx]
                    self.selected = None
                    self.changed.emit()
            elif text.strip():
                self.push_history()
                self.items.append({
                    "type": "text", "pos": [pos.x(), pos.y()],
                    "text": text, "color": self.color, "size": size,
                })
                self.selected = len(self.items) - 1
                self.selection_changed.emit(self.selected)
                self.changed.emit()
            self.update()

        self._finish_text = finish  # used by eventFilter / focus-out

    def _editor_font(self) -> QFont:
        return QFont("Sans Serif", max(8, int(round(self._edit_size * self.zoom))))

    def _adjust_edit_size(self, delta: int):
        if self._text_editor is None:
            return
        self._edit_size = max(8, min(96, self._edit_size + delta))
        self._text_editor.setFont(self._editor_font())
        self._fit_editor()

    def _sync_editor(self):
        """Re-anchor/re-size the open editor after pan/zoom/resize."""
        if self._text_editor is None or self._edit_scene_pos is None:
            return
        self._text_editor.setFont(self._editor_font())
        self._fit_editor()

    def _fit_editor(self):
        """Auto-grow the editor to fit its content, clamped inside the canvas."""
        editor = self._text_editor
        if editor is None or self._edit_scene_pos is None:
            return
        fm = QFontMetrics(editor.font())
        lines = editor.toPlainText().split("\n") or [""]
        longest = max((fm.horizontalAdvance(line) for line in lines), default=0)
        max_w = max(260, int(self.width() * 0.85)) if self.width() > 0 else longest + 32
        desired_w = min(max(260, longest + 32), max_w)
        # wrap only when a single line outgrows the cap; otherwise box hugs the text
        editor.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if longest + 32 > max_w
            else QPlainTextEdit.LineWrapMode.NoWrap)
        # height from font metrics (the editor document's own size() is unreliable)
        avail_w = max(1, desired_w - 24)
        total_lines = 0
        for line in lines:
            w = fm.horizontalAdvance(line)
            total_lines += max(1, math.ceil(w / avail_w)) if longest + 32 > max_w else 1
        desired_h = max(54, int(total_lines * fm.lineSpacing()) + 22)
        wp = self.to_widget(self._edit_scene_pos)
        x = min(max(int(wp.x()), 0), max(0, self.width() - desired_w))
        y = min(max(int(wp.y()), 0), max(0, self.height() - desired_h))
        editor.resize(desired_w, desired_h)
        editor.move(x, y)

    def _on_editor_lost_focus(self):
        if self._text_editor is not None:
            f = getattr(self, "_finish_text", None)
            if f:
                f(True)

    def commit_text_edit(self):
        f = getattr(self, "_finish_text", None)
        if f:
            f(True)

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if obj is self._text_editor and self._text_editor is not None:
            if event.type() == QEvent.Type.KeyPress:
                f = getattr(self, "_finish_text", None)
                if event.key() == Qt.Key.Key_Escape:
                    if f:
                        f(False)
                    return True
                mods = event.modifiers()
                if mods & Qt.KeyboardModifier.ControlModifier:
                    if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                        if f:
                            f(True)
                        return True
                    if event.key() in (Qt.Key.Key_Equal, Qt.Key.Key_Plus):
                        self._adjust_edit_size(2); return True
                    if event.key() == Qt.Key.Key_Minus:
                        self._adjust_edit_size(-2); return True
            elif event.type() == QEvent.Type.Wheel and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y() or event.angleDelta().x()
                self._adjust_edit_size((1 if delta > 0 else -1) * 2)
                return True
        return super().eventFilter(obj, event)

    # ---------- mouse ----------
    def pick(self, scene_p: QPointF) -> int | None:
        tol = 8 / self.zoom
        for i in range(len(self.items) - 1, -1, -1):
            if hit_test(self.items[i], scene_p, tol):
                return i
        return None

    def mousePressEvent(self, event):
        self.setFocus()
        wp = event.position()
        sp = self.to_scene(wp)
        # magnifier: left zooms in at the cursor, right zooms out (Paint-style)
        if self.tool == "zoom" and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self.zoom_at(wp, 1.4 if event.button() == Qt.MouseButton.LeftButton else 1 / 1.4)
            return
        # eyedropper from any tool: Alt+click picks the colour under the cursor
        if event.button() == Qt.MouseButton.LeftButton and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self.pick_color_at(sp)
            return
        # pan: middle button, or space held, or right button
        if event.button() == Qt.MouseButton.MiddleButton or self._space_down or event.button() == Qt.MouseButton.RightButton:
            self._panning = wp
            self._panning_offset = QPointF(self.offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool == "pen":
            self._drag_pts = [sp]
        elif self.tool == "eraser":
            self._erase_snapshot_taken = False
            self.erase_at(sp)
        elif self.tool == "fill":
            self.bucket_at(sp)
        elif self.tool == "picker":
            self.pick_color_at(sp)
        elif self.tool == "spray":
            self._spray_pts = []
            self.spray_at(sp)
        elif self.tool == "text":
            self.start_text_edit(sp)
        elif self.tool in ("line", "rect", "ellipse"):
            self._shape_start = sp
            self._preview = None
        elif self.tool == "select":
            idx = self.pick(sp)
            self.selected = idx
            self.selection_changed.emit(idx)
            if idx is not None:
                self._moving = sp
                self._move_original = copy.deepcopy(self.items[idx])
                self._move_start_pos = copy.deepcopy(self.items[idx])
            self.update()

    def mouseMoveEvent(self, event):
        wp = event.position()
        sp = self.to_scene(wp)
        if self._panning is not None:
            self.offset = self._panning_offset - (wp - self._panning) / self.zoom
            self.update()
            self._sync_editor()
            return
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self.tool == "pen" and self._drag_pts:
                if (sp - self._drag_pts[-1]).manhattanLength() > 1.5 / self.zoom or len(self._drag_pts) < 2:
                    self._drag_pts.append(sp)
                    self._preview = {"type": "stroke", "points": [[p.x(), p.y()] for p in self._drag_pts],
                                     "color": self.color, "width": self.stroke_width}
                    self.update()
            elif self.tool == "spray" and self._spray_pts:
                self.spray_at(sp)
            elif self.tool == "eraser":
                self.erase_at(sp)
            elif self.tool in ("line", "rect", "ellipse") and self._shape_start is not None:
                self._preview = self.make_shape(self._shape_start, sp, event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.update()
            elif self.tool == "select" and self._moving is not None and self.selected is not None:
                delta = sp - self._moving
                if delta.manhattanLength() > 0:
                    self.move_item(self.selected, delta)
                    self._moving = sp
                    self.update()

    def make_shape(self, a: QPointF, b: QPointF, constrain: bool) -> dict:
        if self.tool == "line":
            if constrain:
                ang = math.atan2(b.y() - a.y(), b.x() - a.x())
                snapped = round(ang / (math.pi / 4)) * (math.pi / 4)
                length = math.hypot(b.x() - a.x(), b.y() - a.y())
                b = QPointF(a.x() + length * math.cos(snapped), a.y() + length * math.sin(snapped))
            return {"type": "line", "p1": [a.x(), a.y()], "p2": [b.x(), b.y()],
                    "color": self.color, "width": self.stroke_width}
        x, y = min(a.x(), b.x()), min(a.y(), b.y())
        w, h = abs(b.x() - a.x()), abs(b.y() - a.y())
        if constrain:
            s = max(w, h)
            w = h = s
        return {"type": self.tool, "rect": [x, y, w, h], "color": self.color, "width": self.stroke_width}

    def move_item(self, idx: int, delta: QPointF):
        item = self.items[idx]
        t = item["type"]
        if t in ("stroke", "spray"):
            item["points"] = [[p[0] + delta.x(), p[1] + delta.y()] for p in item["points"]]
        elif t == "line":
            item["p1"] = [item["p1"][0] + delta.x(), item["p1"][1] + delta.y()]
            item["p2"] = [item["p2"][0] + delta.x(), item["p2"][1] + delta.y()]
        elif t in ("rect", "ellipse"):
            item["rect"][0] += delta.x(); item["rect"][1] += delta.y()
        elif t in ("text", "image"):
            item["pos"][0] += delta.x(); item["pos"][1] += delta.y()

    def erase_at(self, sp: QPointF):
        tol = max(10 / self.zoom, self.stroke_width / 2)
        hits = [i for i, it in enumerate(self.items) if hit_test(it, sp, tol)]
        if not hits:
            return
        if not self._erase_snapshot_taken:
            self.push_history()
            self._erase_snapshot_taken = True
        if self.selected is not None:
            if self.selected in hits:
                self.selected = None
            else:
                self.selected -= sum(1 for h in hits if h < self.selected)
        self.items = [it for i, it in enumerate(self.items) if i not in set(hits)]
        self.update()

    def mouseReleaseEvent(self, event):
        if self._panning is not None and event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._panning = None
            cursor = next(c for k, _, _, c in TOOLS if k == self.tool)
            self.setCursor(cursor)
            self.changed.emit()  # persist viewport
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool == "pen" and self._drag_pts:
            pts = [[p.x(), p.y()] for p in self._drag_pts]
            self._drag_pts = []
            self._preview = None
            if pts:
                self.push_history()
                self.items.append({"type": "stroke", "points": pts, "color": self.color, "width": self.stroke_width})
                self.changed.emit()
            self.update()
        elif self.tool == "spray" and self._spray_pts:
            pts, self._spray_pts = self._spray_pts, []
            item, self._preview = self._preview, None
            if pts and item is not None:
                self.push_history()
                self.items.append(item)
                self.changed.emit()
            self.update()
        elif self.tool == "eraser":
            if self._erase_snapshot_taken:
                self.changed.emit()
            self._erase_snapshot_taken = False
        elif self.tool in ("line", "rect", "ellipse") and self._shape_start is not None:
            if self._preview is not None:
                bb = item_bbox(self._preview)
                if self._preview["type"] == "line":
                    if math.hypot(bb.width(), bb.height()) > 2 / self.zoom:
                        self.push_history()
                        self.items.append(self._preview)
                        self.changed.emit()
                elif bb.width() > 2 / self.zoom and bb.height() > 2 / self.zoom:
                    self.push_history()
                    self.items.append(self._preview)
                    self.changed.emit()
            self._preview = None
            self._shape_start = None
            self.update()
        elif self.tool == "select" and self._moving is not None:
            if self._move_original is not None and self.selected is not None:
                if self.items[self.selected] != self._move_original:
                    # snapshot the pre-drag state (move_item has already mutated items,
                    # so rebuild: undo the drag by restoring, snapshot, redo drag)
                    after = copy.deepcopy(self.items)
                    self.items[self.selected] = copy.deepcopy(self._move_original)
                    self.push_history()
                    self.items = after
                    self.changed.emit()
                # else: it was a plain click, not a move — leave the redo stack alone
            self._moving = None
            self._move_original = None
            self.update()

    def mouseDoubleClickEvent(self, event):
        if self.tool == "select":
            sp = self.to_scene(event.position())
            idx = self.pick(sp)
            if idx is not None and self.items[idx]["type"] == "text":
                self.selected = idx
                self.start_text_edit(sp, existing_index=idx)

    def wheelEvent(self, event):
        # wheel zooms at cursor (Ctrl not required); vertical/horizontal both zoom
        steps = event.angleDelta().y() / 120.0
        if steps == 0:
            steps = event.angleDelta().x() / 120.0
        if steps == 0:
            return
        self.zoom_at(event.position(), 1.12 ** steps)  # changed.emit inside is debounced by the save timer

    def keyPressEvent(self, event):
        # Canvas-level keys only: when the inline text editor has focus, keystrokes
        # go to it, never here — so typing "pen" in a text box works.
        mods = event.modifiers()
        key = event.key()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if key == Qt.Key.Key_Z and not (mods & Qt.KeyboardModifier.ShiftModifier):
                self.undo(); return
            if key in (Qt.Key.Key_Z, Qt.Key.Key_Y):
                self.redo(); return
            if key in (Qt.Key.Key_Equal, Qt.Key.Key_Plus):
                self.request_zoom.emit(1.15); return
            if key == Qt.Key.Key_Minus:
                self.request_zoom.emit(1 / 1.15); return
            if key == Qt.Key.Key_0:
                self.fit(); self.changed.emit(); return
            if key == Qt.Key.Key_C:
                self.copy_selected(); return
            if key == Qt.Key.Key_V:
                self.request_paste.emit(); return
            if key == Qt.Key.Key_E:
                self.request_export.emit(); return
            if key == Qt.Key.Key_S:
                self.request_save.emit(); return
            return
        letter_tools = {Qt.Key.Key_V: "select", Qt.Key.Key_P: "pen", Qt.Key.Key_E: "eraser",
                        Qt.Key.Key_T: "text", Qt.Key.Key_L: "line", Qt.Key.Key_R: "rect", Qt.Key.Key_O: "ellipse",
                        Qt.Key.Key_B: "fill", Qt.Key.Key_S: "spray", Qt.Key.Key_I: "picker", Qt.Key.Key_Z: "zoom"}
        if key in letter_tools:
            self.set_tool(letter_tools[key])
            self.selection_changed.emit(self.selected)  # let toolbar sync via MainWindow poll below
            win = self.window()
            if hasattr(win, "_sync_tool_buttons"):
                win._sync_tool_buttons()
            return
        if key == Qt.Key.Key_F:
            self.fit(); self.changed.emit(); return
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_down = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected is not None and self.tool in ("select", "pen"):
            # only when not typing in the text editor (editor has focus then, not canvas)
            self.push_history()
            del self.items[self.selected]
            self.selected = None
            self.update(); self.changed.emit()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._space_down = False
            cursor = next(c for k, _, _, c in TOOLS if k == self.tool)
            self.setCursor(cursor)
        super().keyReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()
        self._sync_editor()


def data_path() -> Path:
    env = os.environ.get("WHITEBOARD_DATA")
    if env:
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / APP_NAME / "board.json"


def _valid_item(it) -> bool:
    """Shape-check one loaded item so a hand-mangled board file can't crash paint/hit-test."""
    if not isinstance(it, dict):
        return False
    t = it.get("type")

    def nums(seq, n):
        return isinstance(seq, list) and len(seq) == n and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in seq)

    def pts(seq):
        return isinstance(seq, list) and len(seq) > 0 and all(nums(pt, 2) for pt in seq)

    def num_field(name):
        return name not in it or isinstance(it[name], (int, float))

    try:
        if t == "stroke":
            return pts(it.get("points")) and num_field("width")
        if t == "spray":
            return pts(it.get("points")) and num_field("width") and num_field("radius")
        if t == "text":
            return nums(it.get("pos"), 2) and isinstance(it.get("text"), str) and num_field("size")
        if t == "image":
            return (isinstance(it.get("data"), str) and nums(it.get("pos"), 2)
                    and nums(it.get("size"), 2))
        if t in ("rect", "ellipse"):
            return nums(it.get("rect"), 4) and num_field("width")
        if t == "line":
            return nums(it.get("p1"), 2) and nums(it.get("p2"), 2) and num_field("width")
    except Exception:
        return False
    return False


class Store:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get("version") != FORMAT_VERSION or not isinstance(data.get("items"), list):
                raise ValueError("bad format")
            data["items"] = [it for it in data["items"] if _valid_item(it)]
            if not isinstance(data.get("view"), dict):
                data["view"] = {}
            if not isinstance(data.get("settings"), dict):
                data["settings"] = {}
            return data
        except FileNotFoundError:
            return {"version": FORMAT_VERSION, "items": []}
        except Exception:
            backup = self.path.with_suffix(".json.corrupt.bak")
            try:
                self.path.rename(backup)
            except OSError:
                pass
            return {"version": FORMAT_VERSION, "items": []}

    def save(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush(); os.fsync(f.fileno())
        tmp.replace(self.path)  # atomic


class MainWindow(QMainWindow):
    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        self._pending_fetches: list = []  # keeps _FetchSignals alive until its slot runs
        self.setWindowTitle("WHITEBOARD // BRAINSTORM")
        self.resize(1240, 800)
        self.canvas = Canvas(self)
        self.setCentralWidget(self.canvas)

        from PyQt6.QtCore import QTimer
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_now)
        self.canvas.changed.connect(self.schedule_save)

        self._build_toolbar()
        self.canvas.request_export.connect(self.export_png)
        self.canvas.request_save.connect(self.save_now)
        self.canvas.request_zoom.connect(self.zoom_step)
        self.canvas.request_paste.connect(self.paste_from_clipboard)
        self.canvas.color_picked.connect(lambda _h: (self._refresh_swatches(), self.schedule_save()))
        self.status = QLabel("saved")
        self.statusBar().setStyleSheet("QStatusBar{background:#111113;color:#a1a1aa;border-top:1px solid #27272a;font-size:11px} QLabel{color:#a1a1aa}")
        self.statusBar().addPermanentWidget(self.status)
        self.canvas.selection_changed.connect(lambda _: self.refresh_status())

        data = store.load()
        self.canvas.items = data.get("items", [])
        for _it in self.canvas.items:  # remap pre-theme near-black ink onto the dark canvas
            if _it.get("color") in LEGACY_INK_MAP:
                _it["color"] = LEGACY_INK_MAP[_it["color"]]
        view = data.get("view", {})
        try:
            _z = float(view.get("zoom", 1.0))
            self.canvas.zoom = _z if 0.05 <= _z <= 8.0 else 1.0
            off = view.get("offset", [0, 0])
            self.canvas.offset = QPointF(float(off[0]), float(off[1]))
        except Exception:
            pass
        geo = data.get("geometry")
        if geo:
            try:
                self.restoreGeometry(bytes.fromhex(geo))
            except Exception:
                pass
        # restore last tool settings
        settings = data.get("settings", {})
        if settings.get("color") in LEGACY_INK_MAP:
            settings["color"] = LEGACY_INK_MAP[settings["color"]]
        if isinstance(settings.get("color"), str) and QColor(settings["color"]).isValid():
            self.canvas.color = settings["color"]
            self._refresh_swatches()
        if isinstance(settings.get("bg"), str) and QColor(settings["bg"]).isValid():
            # v1.1 default bg was blue-black; migrate that exact value to neutral charcoal
            self.canvas.bg = "#0c0c0e" if settings["bg"] == "#0a0e13" else settings["bg"]
        if settings.get("width"):
            try:
                self.canvas.stroke_width = int(settings["width"])
                self.size_slider.setValue(self.canvas.stroke_width)
            except Exception:
                pass
        if not self.canvas.items:
            # first run: polite empty hint via status only; canvas stays clean
            self.canvas.offset = QPointF(0, 0)
            self.canvas.zoom = 1.0
        self.refresh_status(first=True)

    def _build_toolbar(self):
        bar = QToolBar("tools", self)
        bar.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, bar)
        bar.setStyleSheet(
            "QToolBar{background:#111113;border-bottom:1px solid #27272a;spacing:3px;padding:4px}"
            "QPushButton{background:#18181b;color:#d4d4d8;border:1px solid #27272a;border-radius:6px;padding:4px 8px;font-size:11px}"
            "QPushButton:hover{border-color:#a1a1aa;color:#fafafa}"
            "QPushButton:checked{background:#27272a;color:#fafafa;border-color:#d4d4d8}"
            "QLabel{color:#a1a1aa;font-size:11px}"
            "QSlider::groove:horizontal{height:4px;background:#27272a;border-radius:2px}"
            "QSlider::handle:horizontal{background:#d4d4d8;width:14px;height:14px;margin:-5px 0;border-radius:7px}"
            "QSlider::handle:horizontal:hover{background:#fafafa}"
        )
        self.tool_buttons = {}
        for key, label, shortcut_key, _cursor in TOOLS:
            btn = QPushButton(label.upper(), bar)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keep canvas shortcuts alive
            btn.setCheckable(True)
            btn.setToolTip(f"{label} ({shortcut_key})")
            btn.clicked.connect(lambda _checked, k=key: self.pick_tool(k))
            bar.addWidget(btn)
            self.tool_buttons[key] = btn
        bar.addSeparator()
        self.swatches = []
        for hexcol in SWATCHES:
            b = QPushButton(bar)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFixedSize(18, 18)
            b.setToolTip(hexcol)
            b.setStyleSheet(f"background:{hexcol};border-radius:9px;border:2px solid transparent;")
            b.clicked.connect(lambda _c=False, h=hexcol: self.pick_color(h))
            bar.addWidget(b)
            self.swatches.append((hexcol, b))
        custom = QPushButton("＋", bar)
        custom.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        custom.setToolTip("Custom colour…")
        custom.clicked.connect(self.pick_color_custom)
        bar.addWidget(custom)
        bar.addSeparator()
        size_label = QLabel("SIZE", bar)
        bar.addWidget(size_label)
        self.size_slider = QSlider(Qt.Orientation.Horizontal, bar)
        self.size_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.size_slider.setRange(1, 24)
        self.size_slider.setValue(self.canvas.stroke_width)
        self.size_slider.setFixedWidth(84)
        self.size_slider.setToolTip("Stroke width (and text size grows with it)")
        self.size_slider.valueChanged.connect(self._on_width)
        bar.addWidget(self.size_slider)
        self.width_label = QLabel(str(self.canvas.stroke_width), bar)
        bar.addWidget(self.width_label)
        bar.addSeparator()
        for label, tip, slot in [
            ("UNDO", "Ctrl+Z", self.canvas.undo),
            ("REDO", "Ctrl+Shift+Z", self.canvas.redo),
            ("FIT", "Zoom to fit (F)", self.canvas.fit),
            ("IMAGE", "Open an image file… (or Ctrl+V / drag & drop)", self.open_image_file),
            ("EXPORT", "Export as PNG (Ctrl+E)", self.export_png),
            ("CLEAR", "Delete everything on the board", self.clear_board),
        ]:
            b = QPushButton(label, bar)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            bar.addWidget(b)
        self.tool_buttons["pen"].setChecked(True)
        self._refresh_swatches()

    def _sync_tool_buttons(self):
        for k, b in self.tool_buttons.items():
            b.setChecked(k == self.canvas.tool)
        self.refresh_status()

    def zoom_step(self, factor):
        c = self.canvas
        center_widget = QPointF(c.width() / 2, c.height() / 2)
        before = c.to_scene(center_widget)
        c.zoom = max(0.05, min(8.0, c.zoom * factor))
        c.offset = before - center_widget / c.zoom
        c.update()
        self.schedule_save()
        self.refresh_status()

    def pick_tool(self, tool):
        self.canvas.set_tool(tool)
        for k, b in self.tool_buttons.items():
            b.setChecked(k == tool)
        self.refresh_status()

    def pick_color(self, hexcol):
        self.canvas.color = hexcol
        self._refresh_swatches()
        self.schedule_save()

    def pick_color_custom(self):
        col = QColorDialog.getColor(QColor(self.canvas.color), self, "Pick a colour")
        self.canvas.setFocus()
        if col.isValid():
            self.pick_color(col.name())

    def _refresh_swatches(self):
        for hexcol, b in self.swatches:
            active = hexcol.lower() == self.canvas.color.lower()
            border = "#fafafa" if active else "transparent"
            b.setStyleSheet(f"background:{hexcol};border-radius:9px;border:2px solid {border};")

    def _on_width(self, value):
        self.canvas.stroke_width = int(value)
        self.width_label.setText(str(value))
        self.schedule_save()

    def clear_board(self):
        from PyQt6.QtWidgets import QMessageBox
        if not self.canvas.items:
            return
        if QMessageBox.question(self, "Clear board?", "Delete everything on the board?\n(undoable with Ctrl+Z)") == QMessageBox.StandardButton.Yes:
            self.canvas.clear_all()
            self.refresh_status()
        self.canvas.setFocus()

    def export_png(self):
        if not self.canvas.items:
            return
        bb = QRectF()
        for it in self.canvas.items:
            bb |= item_bbox(it)
        if bb.isEmpty():
            return
        bb = bb.adjusted(-20, -20, 20, 20)
        path, _ = QFileDialog.getSaveFileName(self, "Export PNG", str(Path.home() / "whiteboard.png"), "PNG images (*.png)")
        self.canvas.setFocus()
        if not path:
            return
        from PyQt6.QtGui import QImage
        scale = min(3.0, 4000 / max(bb.width(), 1), 4000 / max(bb.height(), 1))
        img = QImage(max(1, int(bb.width() * scale)), max(1, int(bb.height() * scale)), QImage.Format.Format_ARGB32)
        img.fill(QColor(self.canvas.bg))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.canvas.render_export(p, bb, scale)
        p.end()
        if not img.save(path, "PNG"):
            self.statusBar().showMessage("Export failed: could not write that file")

    # ---------- images: clipboard paste, URL fetch, file open ----------
    def paste_from_clipboard(self):
        """Priority: clipboard image (e.g. copied in the browser) → copied image URL
        → internal copy buffer. Ctrl+V while the text editor is focused never gets here."""
        clip = QGuiApplication.clipboard()
        mime = clip.mimeData()
        if mime.hasImage():
            if self.canvas.add_image(clip.image()):
                self.statusBar().showMessage("Image pasted from clipboard")
            return
        text = clip.text().strip() if mime.hasText() else ""
        if text.startswith(("http://", "https://")) and " " not in text and "\n" not in text:
            self.fetch_image_url(text)
            return
        if self.canvas.paste_buffer():
            self.statusBar().showMessage("Pasted copy")

    def fetch_image_url(self, url: str, at=None):
        self.statusBar().showMessage(f"Fetching image… {url}")
        signals = _FetchSignals()
        self._pending_fetches.append(signals)

        def _done(data, _u, _sig=signals, _at=at):
            self._pending_fetches.remove(_sig)
            self._on_fetched_image(data, _at)

        def _failed(err, _sig=signals):
            self._pending_fetches.remove(_sig)
            self.statusBar().showMessage(f"Image fetch failed: {err}")

        signals.done.connect(_done)
        signals.failed.connect(_failed)
        QThreadPool.globalInstance().start(_ImageFetch(url, signals))

    def _on_fetched_image(self, data: bytes, at=None):
        if self.canvas.add_image_bytes(data, at):
            self.statusBar().showMessage("Image added")
        else:
            self.statusBar().showMessage("That URL did not return an image")

    def open_image_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open image", str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.gif *.bmp *.webp);;All files (*)")
        self.canvas.setFocus()
        if not path:
            return
        try:
            ok = self.canvas.add_image_bytes(Path(path).read_bytes())
        except OSError as e:
            self.statusBar().showMessage(f"Could not open image: {e}")
            return
        if not ok:
            self.statusBar().showMessage("That file is not a readable image")

    # ---------- persistence ----------
    def schedule_save(self):
        self.status.setText("saving…")
        self.refresh_status()
        self._save_timer.start()

    def save_now(self):
        self._save_timer.stop()
        c = self.canvas
        data = {
            "version": FORMAT_VERSION,
            "items": c.items,
            "view": {"zoom": c.zoom, "offset": [c.offset.x(), c.offset.y()]},
            "settings": {"color": c.color, "width": c.stroke_width, "bg": c.bg},
            "geometry": self.saveGeometry().toHex().data().decode(),
        }
        try:
            self.store.save(data)
            self.status.setText("saved ✓")
        except OSError as e:
            self.status.setText(f"save failed: {e}")
        self.refresh_status()

    def refresh_status(self, first=False):
        hints = {
            "select": "Select: drag to move · double-click text to edit · Del deletes · middle-drag / Space+drag pans · wheel zooms",
            "pen": "Pen: draw · wheel zooms · middle-drag pans",
            "eraser": "Eraser: drag over anything to delete it",
            "text": "Text: click to place · Enter = new line · Esc cancels",
            "line": "Line: drag · Shift snaps to 45°",
            "rect": "Rect: drag · Shift = square",
            "ellipse": "Ellipse: drag · Shift = circle",
            "fill": "Fill: click inside a Rect/Ellipse to fill it · click empty canvas to set the board background",
            "spray": "Spray: hold and drag for confetti · SIZE widens the can",
            "picker": "Pick: click anything to steal its colour · Alt+click works from any tool",
            "zoom": "Zoom: click to zoom in · right-click to zoom out",
        }
        n = len(self.canvas.items)
        self.statusBar().showMessage(f"{hints.get(self.canvas.tool, '')}    ·    {n} item{'s' if n != 1 else ''}    ·    {int(self.canvas.zoom * 100)}%")
        if first and n == 0:
            self.statusBar().showMessage("Empty board — pick Pen or Text and start. Everything auto-saves; there is only this one board.")

    def closeEvent(self, event):
        f = getattr(self.canvas, "_finish_text", None)
        if f:
            try:
                f(True)
            except Exception:
                pass
        self.save_now()
        super().closeEvent(event)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="whiteboard", description="One persistent brainstorming whiteboard. Just run it.")
    ap.add_argument("--reset", action="store_true", help="erase the saved board and start empty")
    ap.add_argument("--data", metavar="PATH", help="use PATH as the board file (testing)")
    args = ap.parse_args(argv)
    if args.data:
        os.environ["WHITEBOARD_DATA"] = args.data
    path = data_path()
    if args.reset:
        for p in (path, path.with_suffix(".tmp")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        print(f"erased {path}")
        return 0
    app = QApplication([])  # argparse already consumed our flags; keep them from Qt
    app.setApplicationName(APP_NAME)
    window = MainWindow(Store(path))
    window.show()
    window.canvas.setFocus()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
