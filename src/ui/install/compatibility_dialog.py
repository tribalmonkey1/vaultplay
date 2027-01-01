"""Review hardware matches and stage selected changes through the normal launch editor."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                             QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

from launch import compatibility as compat
import db
from launch import protondb
from ui.background import submit
from ui.style import accent_button_style, COLORS


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _table(headings):
    tree = QTreeWidget()
    tree.setHeaderLabels(headings)
    tree.setRootIsDecorated(False)
    tree.setAlternatingRowColors(True)
    tree.setStyleSheet(f"QTreeWidget {{alternate-background-color:{COLORS['surface']};}}"
                       "QTreeWidget::item {padding:6px;}"
                       f"QTreeWidget::item:selected {{background:{COLORS['surface3']}; color:{COLORS['accent']};}}")
    return tree


def _row(tree, values):
    item = QTreeWidgetItem(values)
    for i, value in enumerate(values):
        item.setToolTip(i, value)
    tree.addTopLevelItem(item)


def _runner_label(layer):
    if not layer:
        return "Unknown"
    if layer in ("experimental", "hotfix") or layer[:1].isdigit():
        return "Proton " + layer.capitalize()
    return layer


def _outcomes(passed, issues, failed):
    return f"{passed - issues} without issues, {issues} with issues, {failed} failed"


class CompatibilityDialog(QDialog):
    def __init__(self, game, parent=None, *, allow_edit=True):
        super().__init__(parent)
        self.game = dict(game)
        self.gid = game["id"]
        self.setWindowTitle("Compatibility reports")
        self.resize(840, 660)
        self.allow_edit = allow_edit
        self.rows, self.when = [], ""
        self.system = None
        self.options = {}
        self.runner = ""
        self.refreshed = False
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)
        top = QHBoxLayout()
        title = _label(game["title"] or game["display_name"] or game["folder_name"])
        title.setStyleSheet("font-weight:700; font-size:21px;")
        top.addWidget(title, 1)
        self.refresh = QPushButton("Refresh ProtonDB")
        self.refresh.setEnabled(False)
        self.refresh.clicked.connect(lambda: self._refresh(force=True))
        top.addWidget(self.refresh)
        root.addLayout(top)
        self.gpu = QComboBox()
        self.gpu.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.gpu.currentIndexChanged.connect(self._render)
        root.addWidget(self.gpu)
        self.status = _label("Detecting hardware…")
        root.addWidget(self.status)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        page = QWidget()
        layout = QVBoxLayout(page)
        self.summary = _label()
        self.summary.setStyleSheet(f"color:{COLORS['accent']}; font-weight:600; padding:8px 0;")
        layout.addWidget(self.summary)
        self.context = _label()
        layout.addWidget(self.context)
        self.pick = QCheckBox()
        self.pick.toggled.connect(self._enable_review)
        self.pick.hide()
        layout.addWidget(self.pick)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        contents = QWidget()
        self.choices = QVBoxLayout(contents)
        self.choices.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(contents)
        layout.addWidget(scroll, 1)
        layout.addWidget(_label("Suggestions need at least two runs and more runs than failures. "
                                "Runners with repeated issue-free results get priority. Try one change at a time."))
        self.tabs.addTab(page, "Suggestions")
        self.reports = _table(["Match", "Runner", "Result", "GPU", "Date"])
        self.reports.header().setStretchLastSection(False)
        self.reports.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.reports.currentItemChanged.connect(self._details)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self.reports, 1)
        self.detail = _label()
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.tabs.addTab(page, "Community reports")
        self._local_tab()
        bottom = QHBoxLayout()
        bottom.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        self.review = QPushButton("Review selected changes…")
        self.review.setStyleSheet(accent_button_style())
        self.review.setEnabled(False)
        self.review.setVisible(allow_edit)
        self.review.clicked.connect(self.accept)
        bottom.addWidget(self.review)
        root.addLayout(bottom)
        gid = self.gid
        submit(lambda: (compat.hardware(), compat.cached(gid)), self._hardware_ready)

    def _local_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_label("Your test history stays on this PC. Record the outcome with the current "
                                "saved runner and recognized options after trying the game."))
        self.tests = _table(["Recorded (UTC)", "Result", "Runner", "Notes"])
        self.tests.currentItemChanged.connect(self._test_details)
        layout.addWidget(self.tests)
        self.test_detail = _label()
        layout.addWidget(self.test_detail)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Notes about the launch, performance or workaround…")
        self.notes.setMaximumHeight(78)
        layout.addWidget(self.notes)
        bar = QHBoxLayout()
        self.result = QComboBox()
        self.result.addItems(compat.RESULTS)
        bar.addWidget(self.result)
        self.record = QPushButton("Record test" if self.game.get("is_installed") else "Install the game to record a test")
        self.record.setEnabled(False)
        self.record.clicked.connect(self._record)
        bar.addWidget(self.record)
        layout.addLayout(bar)
        self.tabs.addTab(page, "My tests")
        self._reload_tests()

    def _record(self):
        try:
            compat.record_test(db.get_game(self.gid), self.gpu.currentData(), self.system,
                               self.result.currentText(), self.notes.toPlainText())
        except Exception as exc:
            QMessageBox.warning(self, "Could not save test", str(exc))
            return
        self.notes.clear()
        self._reload_tests()

    def _reload_tests(self):
        self.tests.clear()
        self.entries = compat.local_tests(self.gid)
        for entry in self.entries:
            _row(self.tests, [entry[k] for k in ("recorded_at", "result", "runner", "notes")])
        self.tests.resizeColumnToContents(0)
        self.tests.setCurrentItem(self.tests.topLevelItem(0))

    def _test_details(self, item):
        if item:
            entry = self.entries[self.tests.indexOfTopLevelItem(item)]
            self.test_detail.setText(f"{entry['hardware']}\n{entry['options'] or 'No recognized options'}\n"
                                     + entry["notes"][:360])

    def _hardware_ready(self, result, error):
        if error:
            self.status.setText(error)
            return
        system, (self.rows, self.when) = result
        self.system = system
        self.gpu.blockSignals(True)
        for gpu in system["gpus"]:
            # Identical cards provide exactly the same comparison group.
            label = f"{gpu['name']}  ·  {system['cpu'] or 'CPU unknown'}"
            if self.gpu.findText(label) < 0:
                self.gpu.addItem(label, gpu)
        self.gpu.blockSignals(False)
        self.record.setEnabled(bool(self.game.get("is_installed")))
        self._render()
        if self.game.get("steam_app_id"):
            if self.when:
                self.refresh.setEnabled(True)
            else:
                self._refresh()

    def _refresh(self, *, force=False):
        self.refresh.setEnabled(False)
        self.status.setText("Fetching ProtonDB reports…")
        gid = self.gid

        def refresh():
            counts = protondb.fetch_counts(force=force) or {}
            result = protondb.fetch_and_store(gid, counts=counts, force=force)
            return result, compat.cached(gid)
        submit(refresh, self._ready)

    def _ready(self, result, error):
        self.refresh.setEnabled(True)
        current = db.get_game(self.gid)
        if not current or current["steam_app_id"] != self.game.get("steam_app_id"):
            self.reject()
            return
        self.game = dict(current)
        if result:
            result, (self.rows, self.when) = result
        self.refreshed = bool(result)
        self._render()
        if error or not result or not result.get("reports_updated"):
            self.status.setText("Refresh failed. " + (self.status.text() if self.when else
                                                      "No reports are cached. Try again later."))

    def _render(self):
        if not self.system:
            return
        analysis = compat.recommend(self.rows, self.gpu.currentData(), self.system["cpu"])
        self.ranked = analysis["ranked"]
        self.status.setText((f"{len(self.rows)} recent reports  ·  Checked {self.when} UTC" if self.when else
                             "No cached reports") if self.game.get("steam_app_id") else
                            "Set a Steam App ID in Edit Metadata to compare community reports.")
        self.reports.clear()
        self.detail.clear()
        for score, row in self.ranked:
            _row(self.reports, [compat.LEVELS[score], _runner_label(row["layer"]), row["result"],
                                row["gpu"] or row["device"] or "Unknown", row["date"]])
        for i in (0, 1, 2, 4):
            self.reports.resizeColumnToContents(i)
        self.reports.setCurrentItem(self.reports.topLevelItem(0))
        layer = analysis["layer"]
        winner = protondb.recommendations(self.game)[2]
        if layer:
            counts = _outcomes(analysis["wins"][layer], analysis["layer_issues"][layer],
                               analysis["failed"][layer])
            title = f"{_runner_label(layer)}   ·   {counts}"
        else:
            title = "No clear hardware-specific runner recommendation"
        self.summary.setText(title)
        match = compat.match_description(analysis["level"])
        if analysis["total"]:
            match += f"   ·   {analysis['passed']} of {analysis['total']} ran"
            if analysis["issues"]:
                match += f", {analysis['issues']} with issues"
        self.context.setText(f"{match}\nOverall community choice   ·   {_runner_label(winner)}")
        self.runner = protondb.match_to_installed(layer, protondb.get_versions_for_ui()) if layer else ""
        self.pick.setVisible(bool(layer))
        self.pick.setChecked(False)
        self.pick.setText(f"Select {self.runner}" if self.runner else f"{_runner_label(layer)} is not installed")
        self.pick.setEnabled(bool(self.runner and self.allow_edit))
        while self.choices.count():
            self.choices.takeAt(0).widget().deleteLater()
        self.options.clear()
        blocked = compat.exclusions()
        for key, n in analysis["options"].items():
            counts = _outcomes(n, analysis["option_issues"][key], analysis["losses"][key])
            cb = QCheckBox(f"{compat.LABELS[key]}    ·    {counts}")
            cb.setEnabled(self.allow_edit and key not in blocked)
            cb.setToolTip(blocked.get(key, "Add to the launch editor for review"))
            cb.toggled.connect(self._enable_review)
            self.options[key] = cb
            self.choices.addWidget(cb)
        if not self.options:
            self.choices.addWidget(_label("No supported launch option has enough matching reports."))
        self._enable_review()

    def _enable_review(self):
        self.review.setEnabled(self.allow_edit and (self.pick.isChecked() or any(
            cb.isChecked() for cb in self.options.values())))

    def _details(self, item):
        if not item:
            return
        row = self.ranked[self.reports.indexOfTopLevelItem(item)][1]
        fields = " · ".join(row[k] for k in ("gpu", "gpuDriver", "cpu", "ram", "os", "kernel") if row[k])
        keys = ", ".join(compat.LABELS[k] for k in row["options"] if k in compat.LABELS)
        self.detail.setText(f"{fields}\nRecognized options   {keys or 'None'}\n"
                            f"Reported issues   {', '.join(row['issues']) or 'None specified'}")


def stage_in_editor(editor, runner, keys):
    value = runner or editor.proton_combo.currentData()
    index = editor.proton_combo.findData(value)
    if index < 0 or not value:
        raise ValueError("Select an installed runner first.")
    if keys:
        # Install builds its editor lazily when the section first opens.
        if hasattr(editor, "launch_options_toggle"):
            editor.launch_options_toggle.setChecked(True)
        options = compat.stage(editor.launch_opts.collect(), keys, protondb.uses_proton(value))
    editor.proton_combo.setCurrentIndex(index)
    if keys:
        editor.launch_opts.load(options)
        editor.launch_opts.preview_btn.setChecked(True)
        if hasattr(editor, "tabs"):
            editor.tabs.setCurrentIndex(2)


def open_report(parent, game, *, detail=False):
    game = dict(game)
    enabled = not (detail and parent._currently_playing_game_id == game["id"])
    report = CompatibilityDialog(game, parent, allow_edit=enabled)
    accepted = report.exec()
    runner = report.runner if report.pick.isChecked() else ""
    keys = [k for k, cb in report.options.items() if cb.isChecked()]
    report.deleteLater()
    if detail and report.refreshed and parent._game_id == game["id"]:
        parent.load_game(game["id"])
    if not accepted or not enabled or not (keys or runner):
        return
    current = db.get_game(game["id"])
    if not current or current["steam_app_id"] != game["steam_app_id"]:
        return
    editor = parent
    if detail:
        if current["is_installed"]:
            from ui.install.cogwheel_menu import ManageInstallDialog
            editor = ManageInstallDialog(current, parent)
            editor.changed.connect(parent._on_cogwheel_changed)
        else:
            from ui.install.install_dialog import InstallDialog
            editor = InstallDialog(dict(current), parent)
            editor.install_finished.connect(parent._on_install_finished)
    try:
        stage_in_editor(editor, runner, keys)
    except ValueError as exc:
        QMessageBox.warning(parent, "Check launch settings", str(exc))
    if detail:
        editor.exec()
        editor.deleteLater()
