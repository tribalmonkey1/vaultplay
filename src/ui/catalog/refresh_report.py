"""Review the last metadata job without interrupting unattended scans."""
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QTableWidget, QTableWidgetItem, QPushButton, QHeaderView


def show_report(window):
    rows, rematch = getattr(window, "metadata_report", ([], False))
    dialog = QDialog(window)
    dialog.setWindowTitle(f"Last metadata refresh · {len(rows)} games")
    dialog.resize(730, 480)
    layout = QVBoxLayout(dialog)
    table = QTableWidget(len(rows), 3)
    table.setHorizontalHeaderLabels(["Game", "Result", "Review"])
    table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().resizeSection(0, 240)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    layout.addWidget(table)
    failed = []

    def choose(index, gid):
        if window._open_edit_metadata_dialog(gid, choose=True):
            table.item(index, 1).setText("Reviewed")
            if gid in failed:
                failed.remove(gid)
                retry.setText(f"Retry failed or unmatched ({len(failed)})")
                retry.setEnabled(bool(failed))

    for index, (gid, name, status) in enumerate(rows):
        table.setItem(index, 0, QTableWidgetItem(name))
        item = QTableWidgetItem(status)
        item.setToolTip(status)
        table.setItem(index, 1, item)
        if any(word in status for word in ("Failed", "Unavailable", "Rate limited", "Unmatched")):
            failed.append(gid)
        button = QPushButton("Choose…")
        button.clicked.connect(lambda _, i=index, g=gid: choose(i, g))
        table.setCellWidget(index, 2, button)
    from ui.library.library_tools import LogViewer
    logs = QPushButton("Open logs…")
    def open_logs():
        viewer = LogViewer(dialog)
        if table.currentRow() >= 0:
            viewer.search.setText(rows[table.currentRow()][1])
        viewer.exec()
    logs.clicked.connect(open_logs)
    layout.addWidget(logs)
    retry = QPushButton(f"Retry failed or unmatched ({len(failed)})")
    retry.setEnabled(bool(failed))
    retry.clicked.connect(dialog.accept)
    layout.addWidget(retry)
    if dialog.exec() and failed:
        window._start_bulk_metadata_refresh(failed, rematch)
