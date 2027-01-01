"""Game-specific store information, verification and local discovery."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QCheckBox,
                             QLabel, QInputDialog, QMessageBox)
from library import archive_checks
import db
from library import library_tools
from catalog import store_extras
from ui.background import submit
from ui.style import COLORS


class GameExtras(QWidget):
    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 16)
        layout.setSpacing(10)
        self.setStyleSheet(f"QLabel, QCheckBox {{ color: {COLORS['text']}; background: transparent; }}")
        self.change = self.label(layout)
        self.excluded = QCheckBox("Exclude from scheduled ProtonDB checks")
        self.excluded.clicked.connect(self.exclude)
        layout.addWidget(self.excluded)
        self.rss_layout = QVBoxLayout()
        layout.addLayout(self.rss_layout)
        self.features = self.label(layout)
        self.archive = self.label(layout)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.verify = QPushButton("Verify Archive…")
        self.verify.clicked.connect(self.verify_game)
        actions.addWidget(self.verify)
        self.gog = QPushButton("Set GOG product ID…")
        self.gog.clicked.connect(self.choose_gog)
        actions.addWidget(self.gog)
        self.requirements = QPushButton("System requirements…")
        self.requirements.clicked.connect(self.show_requirements)
        actions.addWidget(self.requirements)
        actions.addStretch()
        self.heading = self.label(layout)
        self.heading.setText("More Like This")
        self.heading.setStyleSheet(f"font-size:17px; font-weight:600; color:{COLORS['text']};")
        self.buttons = []
        for _ in range(4):
            btn = QPushButton()
            btn.clicked.connect(lambda _, b=btn: self.window().library_view.game_selected.emit(b.property("gid")))
            layout.addWidget(btn)
            self.buttons.append(btn)
        self.generation = 0

    def label(self, layout):
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        return label

    def show_changes(self, game):
        if not game:
            return
        note = game["proton_change"]
        checked = game["protondb_fetched_at"]
        self.change.setText("\n".join(filter(None, (
            f"ProtonDB update · {note}" if note else "",
            f"Reports checked · {checked} UTC" if checked else ""))))
        self.change.setVisible(bool(note or checked))

    def show_rss(self):
        from tracking import tracker_rss
        while self.rss_layout.count():
            self.rss_layout.takeAt(0).widget().deleteLater()
        for row in tracker_rss.matches(self.game["id"]):
            key = tracker_rss.release_key(row)
            versions = " · ".join(filter(None, row["observed"].split("|")))
            label = self.label(self.rss_layout)
            label.setText(" · ".join(filter(None, ("RSS", row["label"], row["reason"], row["title"],
                                                  versions, f"Feed checked {row['checked']} UTC"))))
            if versions:
                button = QPushButton("Restore update" if row["dismissed"] == key else "Dismiss this version")
                button.clicked.connect(lambda _, r=row: self.toggle_rss(r))
                self.rss_layout.addWidget(button)

    def toggle_rss(self, row):
        from tracking import tracker_rss
        tracker_rss.dismiss(row)
        self.show_rss()
        self.detail.install_finished.emit(self.game["id"])

    def load(self, game, pc):
        self.generation += 1
        self.game = game
        self.show_rss()
        self.show_changes(game)
        self.excluded.setVisible(pc and bool(game.get("steam_app_id")))
        self.excluded.setChecked(bool(game.get("proton_excluded")))
        self.gog.setVisible(pc)
        self.gog.setEnabled(True)
        self.gog.setText("Change GOG ID…" if game.get("gog_product_id") else "Set GOG product ID…")
        data = store_extras.decode(game.get("store_features"))
        parts = [f"{k} · {data[k]}" for k in ("Metacritic", "OpenCritic", "Achievements") if k in data]
        parts.extend(data.get("tags", []))
        self.features.setText("    •    ".join(parts))
        self.features.setVisible(bool(parts))
        self.requirements_text = "\n\n".join(f"{key}\n{val}" for key, val in data.items()
                                          if key.startswith(("Windows ", "Linux ")))
        self.requirements.setVisible(bool(self.requirements_text))
        has_archive = bool(game.get("archive_name"))
        self.verify.setVisible(has_archive)
        self.archive.setVisible(has_archive)
        if has_archive:
            self.load_status()
        related = library_tools.related(game["id"])
        self.heading.setVisible(bool(related))
        from PyQt6.QtGui import QIcon
        for i, btn in enumerate(self.buttons):
            btn.setProperty("cover", None)
            btn.setIcon(QIcon())
            btn.setVisible(i < len(related))
            if i < len(related):
                item = related[i]
                btn.setText(item["title"].replace("&", "&&"))
                btn.setProperty("gid", item["id"])
                btn.setToolTip("Shared tags · " + item["matches"])
                if (item["cover_url"] or "").startswith("https://") and db.get_setting("related_thumbnails", "true") == "true":
                    from ui.catalog.art_field import ThumbLoader
                    from PyQt6.QtCore import QThreadPool, QSize
                    btn.setIconSize(QSize(32, 48))
                    btn.setProperty("cover", item["cover_url"])
                    loader = ThumbLoader(item["cover_url"])
                    loader.signals.loaded_for.connect(self._related_icon)
                    QThreadPool.globalInstance().start(loader)

    def _related_icon(self, url, path):
        from PyQt6.QtGui import QIcon
        for btn in self.buttons:
            if btn.property("cover") == url:
                btn.setIcon(QIcon(path))

    def load_status(self):
        gid = self.game["id"]
        generation = self.generation
        self.archive.setText("Reading archive status…")

        def received(value, error):
            if generation == self.generation:
                self.archive.setText("Archive · " + (error or value))
        submit(lambda: archive_checks.check(gid), received)

    def verify_game(self):
        from ui.library.library_tools import verify_games
        verify_games(self, [self.game["id"]])
        self.generation += 1
        self.load_status()

    def show_requirements(self):
        box = QMessageBox(self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle("System requirements")
        box.setText("Store requirements")
        box.setDetailedText(self.requirements_text)
        box.exec()

    def exclude(self, checked):
        with db.get_connection() as conn:
            conn.execute("UPDATE games SET proton_excluded=? WHERE id=?", (checked, self.game["id"]))

    def choose_gog(self):
        value, ok = QInputDialog.getText(self, "GOG product", "Product ID (clear to unlink)",
                                         text=str(self.game.get("gog_product_id") or ""))
        if not ok:
            return
        gid = self.game["id"]
        product = value.strip()
        if product and (not product.isdecimal() or len(product) > 12 or int(product) <= 0):
            QMessageBox.warning(self, "GOG product", "Enter a positive product number.")
            return
        self.gog.setEnabled(False)

        def confirm(facts, error):
            if self.detail._game_id != gid:
                return
            self.gog.setEnabled(True)
            if error:
                QMessageBox.warning(self, "GOG lookup failed", error)
                return
            if product and QMessageBox.question(self, "Confirm GOG match",
                    f"Link {facts['title']} ({facts.get('release_date') or 'unknown date'})?") != QMessageBox.StandardButton.Yes:
                return
            with db.get_connection() as conn:
                conn.execute("""INSERT INTO metadata(game_id,gog_product_id,user_edited) VALUES (?,?,1)
                    ON CONFLICT(game_id) DO UPDATE SET gog_product_id=excluded.gog_product_id,user_edited=1""",
                             (gid, int(product) if product else None))
            if facts:
                db.fill_metadata_gaps(gid, facts)
            self.detail.load_game(gid)
        submit(lambda: store_extras.gog_details(int(product)) if product else {}, confirm)
