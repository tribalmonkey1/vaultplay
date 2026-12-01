"""
ui/grid_reorder.py — drag-to-reorder for tile grids laid out by hand
(tiles positioned with setGeometry(), no QLayout).

Shared by the Library's in-collection reorder (library_view.py) and the
Wishlist page (wishlist_view.py), which used to carry identical copies of
the canvas, the drop-index math, the insertion-line painter and the drag
ghost. Grid geometry is passed in, so each view stays the single source of
truth for its own column count, tile size and margins.
"""
from PyQt6.QtCore import QMimeData, QPoint, Qt
from PyQt6.QtGui import QColor, QDrag, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QWidget

from ui.style import COLORS


class ReorderCanvas(QWidget):
    """Positioning surface that accepts drops. Forwards drag/drop events to
    its owner (_on_canvas_drag_enter / _move / _leave / _drop) and paints
    whatever insertion index the owner computed (_paint_drag_indicator)."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        self._owner._on_canvas_drag_enter(event)

    def dragMoveEvent(self, event):
        self._owner._on_canvas_drag_move(event)

    def dragLeaveEvent(self, event):
        self._owner._on_canvas_drag_leave(event)

    def dropEvent(self, event):
        self._owner._on_canvas_drop(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        self._owner._paint_drag_indicator(self)


def drop_index_at(pos, count: int, cols: int, row_h: int, tile_w: int,
                  margin_left: int, margin_top: int, col_spacing: int) -> int:
    """
    Map a canvas-local position to a row-major grid index meaning 'insert
    before this index'. Dropping on the left half of a tile lands before
    it, the right half after it.
    """
    if cols <= 0 or row_h <= 0 or count <= 0:
        return 0
    total_rows = -(-count // cols)
    row = int((pos.y() - margin_top) // row_h)
    row = max(0, min(row, max(0, total_rows - 1)))

    col_w = tile_w + col_spacing
    col_f = ((pos.x() - margin_left) / col_w) if col_w else 0.0
    col = int(col_f)
    insert_col = col + (1 if col_f - col > 0.5 else 0)
    insert_col = max(0, min(insert_col, cols))

    return max(0, min(row * cols + insert_col, count))


def paint_insert_line(widget, index, cols: int, tile_w: int, tile_h: int,
                      row_h: int, margin_left: int, margin_top: int,
                      col_spacing: int) -> None:
    """Thin accent line where a dropped tile would land. No-op if index is None."""
    if index is None or cols <= 0:
        return
    row, col = divmod(index, cols)
    x = margin_left + col * (tile_w + col_spacing) - col_spacing // 2 - 1
    y = margin_top + row * row_h
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(COLORS["accent"]))
    pen.setWidth(3)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawLine(x, y, x, y + tile_h)
    painter.end()


def start_tile_drag(tile: QWidget, mime_type: str, payload: bytes) -> None:
    """Start a Qt drag carrying `payload`, with a semi-transparent grab of
    the tile as the cursor image. Blocks until the drop or Escape."""
    drag = QDrag(tile)
    mime = QMimeData()
    mime.setData(mime_type, payload)
    drag.setMimeData(mime)

    pixmap = tile.grab()
    ghost = QPixmap(pixmap.size())
    ghost.fill(Qt.GlobalColor.transparent)
    painter = QPainter(ghost)
    painter.setOpacity(0.72)
    painter.drawPixmap(0, 0, pixmap)
    painter.end()
    drag.setPixmap(ghost)
    drag.setHotSpot(QPoint(pixmap.width() // 2, pixmap.height() // 2))
    drag.exec(Qt.DropAction.MoveAction)


def move_item(order: list, item, target_index: int) -> list:
    """Return `order` with `item` moved to `target_index`, where
    target_index was computed against the list WITH the item still in it
    (drop_index_at's numbering). Removing the item first shifts later
    indices down by one, so a forward move is adjusted to land where the
    insertion line was drawn."""
    order = list(order)
    source = order.index(item)
    order.remove(item)
    if target_index > source:
        target_index -= 1
    order.insert(max(0, min(target_index, len(order))), item)
    return order
