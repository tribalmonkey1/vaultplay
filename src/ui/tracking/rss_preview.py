"""Read-only preview of the listings the tracker would actually parse."""

from datetime import datetime

from PyQt6.QtCore import QAbstractTableModel, QSortFilterProxyModel, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHeaderView, QHBoxLayout, QLabel, QLineEdit,
    QTableView, QVBoxLayout,
)

from core.qt_threads import keep_until_finished
from tracking import tracker_rss
from ui.settings.widgets import ActionButton
from ui.style import COLORS


def feed_time(stamp):
    """Display the actual request time in the user's local timezone."""
    return datetime.fromtimestamp(stamp).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def feed_status(row):
    if row["attempted_at"] is None:
        return "RSS has never been checked"
    parts = [f"RSS last checked {feed_time(row['attempted_at'])}"]
    if row["last_success_at"] != row["attempted_at"]:
        parts.append("Check failed")
        if row["last_success_at"] is not None:
            parts.append(f"Last successful check {feed_time(row['last_success_at'])}")
    if row["updated_at"] is not None:
        parts.append(f"Listings last updated {feed_time(row['updated_at'])}")
    return "   ·   ".join(parts)


class _PreviewWorker(QThread):
    ready = pyqtSignal(object, bool)
    failed = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        try:
            self.ready.emit(*tracker_rss.preview_feed(self.url))
        except tracker_rss.FeedError as exc:
            self.failed.emit(str(exc))
        except Exception:
            # HTTP errors can include the entire URL, including a private key.
            self.failed.emit("Could not load the RSS preview. Check the address and try again.")


class _Listings(QAbstractTableModel):
    columns = ("Game name", "Version", "Build", "Date", "Tracker link")

    def __init__(self, feed, base_url, parent):
        super().__init__(parent)
        self.rows = []
        self.versioned = 0
        for item in feed.entries:
            versions = tuple(item.versions.get(k) or "—" for k in ("dotted", "plain", "date"))
            self.versioned += any(v != "—" for v in versions)
            link = tracker_rss.link_status(item, base_url)
            self.rows.append((item.name or item.slug.replace("-", " "), *versions, link))

    def rowCount(self, parent):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section]

    def data(self, index, role):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self.rows[index.row()][index.column()]


class RssPreviewDialog(QDialog):
    """Closing the preview never waits on a network request."""

    def __init__(self, url, base_url, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Test RSS Feed")
        self.resize(800, 490)
        self.base_url = base_url
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.status = QLabel("Reading the RSS feed…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(self.status)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter game names…")
        self.search.setClearButtonEnabled(True)
        self.search.setEnabled(False)
        layout.addWidget(self.search)
        self.table = QTableView()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet(f"""
            QTableView {{
                background: {COLORS['surface']}; alternate-background-color: {COLORS['surface2']};
                color: {COLORS['text']}; border: 1px solid {COLORS['border']};
                selection-background-color: {COLORS['surface3']};
            }}
            QTableView::item {{ padding: 0 6px; }}
            QHeaderView::section {{
                background: {COLORS['surface3']}; color: {COLORS['text_dim']};
                padding: 7px; border: none;
            }}
        """)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.table.setModel(self.proxy)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.note = QLabel("Testing leaves your settings and tracker history unchanged.")
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {COLORS['text_dim']};")
        footer.addWidget(self.note, 1)
        close = ActionButton("Close")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)
        worker = _PreviewWorker(url)
        worker.ready.connect(self._show_results)
        worker.failed.connect(self._show_error)
        keep_until_finished(worker).start()

    def _show_results(self, feed, cached):
        model = _Listings(feed, self.base_url, self.proxy)
        self.proxy.setSourceModel(model)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, len(model.columns)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.search.setEnabled(True)
        source = "Cached feed" if cached else "Live feed"
        count = len(model.rows)
        self.status.setText(f"{source}  ·  {count} listing{'s' if count != 1 else ''}  ·  "
                            f"{model.versioned} with a version, build or date\n"
                            f"RSS last checked {feed_time(feed.checked_at)}")
        self.note.setText("A dash means the feed didn’t provide a readable value. "
                          "New trackers need a link under the site’s base URL.")

    def _show_error(self, message):
        self.status.setText(message)
        self.status.setStyleSheet(f"color: {COLORS['danger']}; font-weight: 600;")
        self.search.hide()
        self.table.hide()
        self.resize(510, 150)
