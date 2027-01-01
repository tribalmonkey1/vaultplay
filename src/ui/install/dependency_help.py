"""Offer a short local diagnosis. Copy only on explicit request."""
from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtCore import Qt
from install import install_checks


def offer(parent, game, names, source):
    try:
        summary, path = install_checks.diagnostic(game, names, source)
    except OSError as exc:
        QMessageBox.warning(parent, "Dependencies", f"{source} — {', '.join(names)}\nCould not save log: {exc}")
        return
    box = QMessageBox(parent)
    box.setWindowTitle("Launch troubleshooting")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(f"{summary}\n\nLog file\n{path}")
    box.setInformativeText("Copy the summary and log path to the clipboard?")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    if box.exec() == QMessageBox.StandardButton.Yes:
        QApplication.clipboard().setText(summary + "\n" + path)
