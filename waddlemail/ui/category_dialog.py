"""Manage categories: add, recolour, rename and delete the colour categories that mail, meetings
and tasks share. The dialog only asks; `host` does it (on the server) and calls `reload()` when
the change is in.

host.colors() -> {name: "#rrggbb"}; host.create(name, preset); host.recolor(name, preset);
host.rename(old, new, preset); host.delete(name), each taking a final `done(error or None)`.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
)

from ..categories import PRESETS, preset_of, problem_with_name


def swatch(color: str, size: int = 16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 4, 4)
    p.end()
    return QIcon(pm)


class CategoryEditor(QDialog):
    """A name and a colour."""

    def __init__(self, title: str, name: str = "", color: str = "", rename_ok: bool = True,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        form = QFormLayout(self)
        self.name = QLineEdit(name)
        self.name.setEnabled(rename_ok)
        self.color = QComboBox()
        for preset, label, hex_ in PRESETS:
            self.color.addItem(swatch(hex_), label, preset)
        self.color.setCurrentIndex(max(self.color.findData(preset_of(color)), 0))
        self.color.setIconSize(QSize(16, 16))
        form.addRow("Name:", self.name)
        form.addRow("Colour:", self.color)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.name.setFocus()

    def result_values(self) -> tuple[str, str]:
        return self.name.text().strip(), self.color.currentData()


class CategoriesDialog(QDialog):
    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.setWindowTitle("Categories")
        self.resize(420, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Colour categories for mail, meetings and tasks. They are your "
                             "Outlook categories, so they look the same everywhere."))
        lay.itemAt(0).widget().setWordWrap(True)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda *_: self.edit())
        self.list.itemSelectionChanged.connect(self._enable)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.new_button = QPushButton("&New…")
        self.edit_button = QPushButton("&Edit…")
        self.delete_button = QPushButton("&Delete")
        self.new_button.clicked.connect(self.new)
        self.edit_button.clicked.connect(self.edit)
        self.delete_button.clicked.connect(self.delete)
        for b in (self.new_button, self.edit_button, self.delete_button):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        hint = QLabel("Outlook can't rename a category, so renaming makes a new one and moves "
                      "the mail, meetings and tasks WaddleMail has downloaded into it.")
        hint.setWordWrap(True)
        hint.setForegroundRole(hint.palette().ColorRole.PlaceholderText)
        lay.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        lay.addWidget(buttons)
        self.reload()

    def reload(self) -> None:
        keep = self.current_name()
        self.list.clear()
        for name, color in self.host.colors().items():
            item = QListWidgetItem(swatch(color), name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setData(Qt.ItemDataRole.UserRole + 1, color)
            self.list.addItem(item)
            if name == keep:
                self.list.setCurrentItem(item)
        self._enable()

    def current_name(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _enable(self) -> None:
        on = self.current_name() is not None
        self.edit_button.setEnabled(on)
        self.delete_button.setEnabled(on)

    def _busy(self, text: str) -> None:
        self.note.setText(text)
        for w in (self.new_button, self.edit_button, self.delete_button, self.list):
            w.setEnabled(False)

    def _finished(self, error: str | None) -> None:
        self.list.setEnabled(True)
        self.new_button.setEnabled(True)
        self.note.setText(f"Not everything worked: {error}" if error else "")
        self.reload()

    def new(self) -> None:
        dlg = CategoryEditor("New category", parent=self)
        while dlg.exec():
            name, preset = dlg.result_values()
            problem = problem_with_name(name, self.host.colors())
            if problem:
                dlg.name.setPlaceholderText(problem)
                QMessageBox.warning(self, "Category", problem)
                continue
            self._busy("Adding…")
            self.host.create(name, preset, self._finished)
            return

    def edit(self) -> None:
        name = self.current_name()
        if name is None:
            return
        color = self.list.currentItem().data(Qt.ItemDataRole.UserRole + 1)
        dlg = CategoryEditor("Edit category", name, color, parent=self)
        while dlg.exec():
            new, preset = dlg.result_values()
            if new != name:
                others = [n for n in self.host.colors() if n != name]
                problem = problem_with_name(new, others)
                if problem:
                    QMessageBox.warning(self, "Category", problem)
                    continue
                self._busy("Renaming…")
                self.host.rename(name, new, preset, self._finished)
            elif preset != preset_of(color):
                self._busy("Changing the colour…")
                self.host.recolor(name, preset, self._finished)
            return

    def delete(self) -> None:
        name = self.current_name()
        if name is None:
            return
        if QMessageBox.question(
                self, "Delete category", f"Delete the category {name}?\n\nMail, meetings and "
                "tasks keep their other categories; this one just loses its colour.") \
                != QMessageBox.StandardButton.Yes:
            return
        self._busy("Deleting…")
        self.host.delete(name, self._finished)
