"""Search Steam to correct an identity. Only the caller can apply a match."""
from threading import Event
from urllib.parse import quote_plus

from PyQt6 import sip
from PyQt6.QtCore import Qt, QThreadPool, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QRadioButton, QScrollArea, QVBoxLayout, QWidget,
)

from catalog import gamematch
from catalog import metadata
from ui.catalog.art_field import ThumbLoader
from ui.background import submit
from ui.style import COLORS, accent_button_style
from ui.widgets import scope_transparent


def _button(text, action):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(action)
    return button


def _label(text, color="text_muted", size=12, bold=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setStyleSheet(f"background: transparent; color: {COLORS[color]}; "
                        f"font-size: {size}px; font-weight: {'bold' if bold else 'normal'};")
    label.setWordWrap(True)
    return label


class _SteamResultRow(QFrame):
    """A capsule, title and identifying details, with a separate store link."""

    def __init__(self, group, result, index, query, current_id):
        super().__init__()
        self.result = result
        self.setObjectName("candidate")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QFrame#candidate {{
                background: {COLORS['surface2']}; border-radius: 6px;
                border: 1px solid {COLORS['border']};
            }}
            QFrame#candidate:hover {{ background: {COLORS['surface3']}; }}
            QFrame#candidate[picked="true"] {{
                background: #233349; border: 1px solid {COLORS['accent2']};
            }}
            QRadioButton {{ background: transparent; }}
            QRadioButton::indicator {{ width: 12px; height: 12px; border-radius: 7px;
                                      border: 1px solid {COLORS['text_muted']}; }}
            QRadioButton::indicator:checked {{ background: {COLORS['accent2']}; border-color: white; }}
            QPushButton {{ background: transparent; border: none; color: #9ac5ff; padding: 6px; }}
            QPushButton:hover, QPushButton:focus {{ text-decoration: underline; }}
        """)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 10, 6)
        layout.setSpacing(12)
        self.thumb = QLabel("No artwork")
        self.thumb.setFixedSize(148, 56)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setStyleSheet(f"background: {COLORS['bg']}; color: {COLORS['text_muted']}; "
                                 "border-radius: 3px; font-size: 11px;")
        layout.addWidget(self.thumb)
        self._requested = False

        info = QVBoxLayout()
        info.setSpacing(3)
        name = result["name"]
        self.title = _label(name, "text", 15, True)
        info.addWidget(self.title)
        details = [f"App ID {result['id']}"]
        if result["id"] == current_id:
            details.insert(0, "Current match")
        self._base = "  ·  ".join(details)
        self.details = _label(self._base, "text_dim")
        info.addWidget(self.details)
        if result.get("query") and result["query"] != query:
            info.addWidget(_label(f'Found with “{result["query"]}”'))
        layout.addLayout(info, 1)

        self.store = _button("View ↗", self._open_store)
        self.store.setToolTip(f"Open {name} on Steam")
        layout.addWidget(self.store)
        self.radio = QRadioButton()
        self.radio.setAccessibleName(f"{name}, " + ", ".join(details))
        self.radio.setCursor(Qt.CursorShape.PointingHandCursor)
        group.addButton(self.radio, index)
        self.radio.toggled.connect(self._highlight)
        layout.addWidget(self.radio)

        self.show_context(result.get("context", ""))

    def show_context(self, context):
        if not context:
            return
        self.result["context"] = context
        self.details.setText(self._base + "  ·  Steam " + context)
        self.radio.setAccessibleName(self.result["name"] + ", " + self.details.text())

    def load_art(self, cancelled):
        if self._requested or not self.result.get("tiny_image"):
            return
        self._requested = True
        loader = ThumbLoader(self.result["tiny_image"], search_art=True, cancelled=cancelled)
        loader.signals.loaded.connect(self._on_thumb_loaded)
        QThreadPool.globalInstance().start(loader)

    def _highlight(self, selected):
        self.setProperty("picked", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _on_thumb_loaded(self, path):
        from PyQt6.QtGui import QPixmap
        pix = QPixmap(path)
        if not pix.isNull():
            self.thumb.setPixmap(pix.scaled(self.thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))

    def _open_store(self):
        QDesktopServices.openUrl(QUrl(f'https://store.steampowered.com/app/{self.result["id"]}/'))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.radio.click()
            self.radio.setFocus()
            event.accept()
        else:
            super().mousePressEvent(event)


class SteamAppPickerDialog(QDialog):
    def __init__(self, query, parent=None, *, current_id=None):
        super().__init__(parent)
        self._current_id = current_id
        self._results = []
        self._selected_app_id = None
        self._generation = 0
        self._stop = Event()
        self.setWindowTitle("Pick from Steam")
        self.resize(660, 590)
        self.setMinimumSize(510, 370)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.search = QLineEdit(query)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search the Steam store")
        self.search.setAccessibleName("Search Steam without changing your library title")
        self.search.returnPressed.connect(self._start_search)
        self.search.textEdited.connect(self._edited)
        top.addWidget(self.search, 1)
        self.search_btn = _button("Search", self._start_search)
        self.search_btn.setStyleSheet(f"QPushButton {{ background: #255ea7; color: white; "
                                      "padding: 8px 18px; border-radius: 6px; }"
                                      "QPushButton:hover { background: #306fc1; }")
        top.addWidget(self.search_btn)
        root.addLayout(top)

        self._status_lbl = _label("", "text_dim", 13)
        root.addWidget(self._status_lbl)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        scope_transparent(body)
        self._results_layout = QVBoxLayout(body)
        self._results_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._results_layout.setContentsMargins(0, 0, 4, 0)
        self._results_layout.setSpacing(6)
        self._scroll.setWidget(body)
        self._art_timer = QTimer(self)
        self._art_timer.setSingleShot(True)
        self._art_timer.timeout.connect(self._load_visible)
        bar = self._scroll.verticalScrollBar()
        bar.valueChanged.connect(lambda: self._art_timer.start(20))
        bar.rangeChanged.connect(lambda: self._art_timer.start(0))
        root.addWidget(self._scroll, 1)
        self._group = QButtonGroup(self)
        self._group.buttonClicked.connect(lambda *_: self.manual_edit.clear())
        self._group.buttonToggled.connect(self._selection_changed)

        actions = QHBoxLayout()
        actions.addWidget(_button("Broaden search", lambda: self._start_search(True)))
        actions.addWidget(_button("Search on Steam ↗", self._external_search))
        actions.addStretch()
        root.addLayout(actions)

        footer = QHBoxLayout()
        self.manual_edit = QLineEdit()
        self.manual_edit.setPlaceholderText("Or enter an App ID")
        self.manual_edit.setMaxLength(10)
        self.manual_edit.setMaximumWidth(200)
        self.manual_edit.textChanged.connect(self._manual_changed)
        self.manual_edit.returnPressed.connect(self._on_use)
        footer.addWidget(self.manual_edit)
        footer.addStretch()
        footer.addWidget(_button("Cancel", self.reject))
        self.use_btn = _button("Use && Preview", self._on_use)
        self.use_btn.setStyleSheet(accent_button_style())
        footer.addWidget(self.use_btn)
        root.addLayout(footer)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(lambda: self._start_search(live=True))
        self._start_search()
        self.search.selectAll()

    def _load_visible(self):
        if self._stop.is_set() or not self.isVisible():
            return
        self._results_layout.activate()
        # QScrollArea first lays rows out compressed to the viewport, then
        # expands the content widget on the next layout pass.
        if self._scroll.widget().height() < self._results_layout.minimumSize().height():
            return  # rangeChanged schedules the next pass
        top = self._scroll.verticalScrollBar().value()
        bottom = top + self._scroll.viewport().height()
        for index in range(self._results_layout.count()):
            row = self._results_layout.itemAt(index).widget()
            if row.y() > bottom + 76:
                break
            if row.y() + row.height() >= top:
                row.load_art(self._stop.is_set)

    def showEvent(self, event):
        super().showEvent(event)
        self._art_timer.start(0)

    def done(self, result):
        self._stop.set()
        self._debounce.stop()
        self._generation += 1
        super().done(result)

    def _external_search(self):
        term = quote_plus(self.search.text().strip())
        QDesktopServices.openUrl(QUrl("https://store.steampowered.com/search/?term=" + term))

    def _reset(self):
        self._stop.set()
        self._stop = Event()
        self._generation += 1
        self._debounce.stop()
        self.manual_edit.clear()
        self._results = []
        for button in self._group.buttons():
            self._group.removeButton(button)
        while self._results_layout.count():
            row = self._results_layout.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        self._scroll.verticalScrollBar().setValue(0)
        self.use_btn.setEnabled(False)
        self.search_btn.setText("Search")

    def _edited(self, text):
        self._reset()
        if len(text.strip()) >= 3:
            self._status_lbl.setText("Searching Steam…")
            self._debounce.start(550)
        else:
            self._status_lbl.setText("Type a title or press Enter to search a short name.")

    def _start_search(self, broaden=False, *, live=False):
        self._reset()
        query = self.search.text().strip()
        if not query:
            self._status_lbl.setText("Search for a game or enter its App ID.")
            return
        generation = self._generation
        self._status_lbl.setText(f"Searching Steam for “{query}”…")

        def done(results, error):
            if sip.isdeleted(self) or generation != self._generation:
                return
            if error:
                self.search_btn.setText("Retry")
                self._status_lbl.setText("Steam search unavailable. Retry or enter an App ID.")
            else:
                self._on_results(query, results)

        stop = self._stop
        submit(lambda: metadata.steam_search_results(query, broaden=broaden, strict=True,
                                                     live=live, enrich=False, cancelled=stop.is_set), done)

    def _enrich_next(self, indices):
        if not indices or self._stop.is_set():
            return
        stop = self._stop
        index, *rest = indices
        app_id = self._results[index]["id"]

        def ready(text, error):
            if stop.is_set() or sip.isdeleted(self):
                return
            if not error:
                self._results_layout.itemAt(index).widget().show_context(text)
            self._enrich_next(rest)

        submit(lambda: "" if stop.is_set() else metadata.steam_result_context(app_id), ready)

    def _on_results(self, query, results):
        self._results = results
        if not results:
            self._status_lbl.setText(f"No matches for “{query}”. Try a broader search or enter an App ID.")
            return
        count = len(results)
        self._status_lbl.setText(f"{count} {'match' if count == 1 else 'matches'} for “{query}”")
        for i, row in enumerate(results):
            self._results_layout.addWidget(_SteamResultRow(self._group, row, i, query, self._current_id))
        self._art_timer.start(0)
        self._enrich_next([i for i, r in enumerate(results) if r.get("needs_context")])
        first = results[0]
        name = first["name"]
        key = gamematch.group_key(name, keep_editions=True)
        if any(gamematch.group_key(r["name"], keep_editions=True) == key for r in results[1:]):
            self._status_lbl.setText("Several games share this title. Compare releases or open View before choosing.")
        elif (not self.manual_edit.text() and first.get("query", query) == query
              and not gamematch.unexpected_extra(query, name)
              and gamematch.title_match_score(query, name) >= gamematch.MATCH_THRESHOLD):
            self._group.button(0).setChecked(True)

    def _selection_changed(self, button, checked):
        if checked:
            self.manual_edit.clear()
            self._scroll.ensureWidgetVisible(button.parentWidget(), 0, 4)
        self.use_btn.setEnabled(bool(self.manual_edit.text().strip()) or self._group.checkedId() >= 0)

    def _manual_changed(self, text):
        if text:
            self._debounce.stop()
            selected = self._group.checkedButton()
            if selected:
                self._group.setExclusive(False)
                selected.setChecked(False)
                self._group.setExclusive(True)
        self.use_btn.setEnabled(bool(text.strip()) or self._group.checkedId() >= 0)

    def _on_use(self):
        manual = self.manual_edit.text().strip()
        if manual:
            if not manual.isascii() or not manual.isdecimal() or not 0 < int(manual) < 2**32:
                QMessageBox.warning(self, "Invalid App ID", "Enter a valid positive Steam App ID.")
                return
            self._selected_app_id = int(manual)
        elif 0 <= self._group.checkedId() < len(self._results):
            self._selected_app_id = self._results[self._group.checkedId()]["id"]
        else:
            return
        self.accept()

    def selected_app_id(self):
        return self._selected_app_id
