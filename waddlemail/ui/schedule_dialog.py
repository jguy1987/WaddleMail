"""Pick a time: for Send later (the server delivers a message then) and for "Remind me"."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QDateTimeEdit, QDialog, QDialogButtonBox, QGridLayout, QLabel, QPushButton, QVBoxLayout,
)


def presets(now: dt.datetime) -> list[tuple[str, dt.datetime]]:
    """Quick choices: later today, tomorrow morning, Monday morning."""
    at8 = lambda d: dt.datetime.combine(d.date(), dt.time(8, 0))  # noqa: E731
    out = [("In 1 hour", now.replace(second=0, microsecond=0) + dt.timedelta(hours=1))]
    if now.hour < 17:
        out.append(("This evening, 6 PM", dt.datetime.combine(now.date(), dt.time(18, 0))))
    out.append(("Tomorrow, 8 AM", at8(now + dt.timedelta(days=1))))
    monday = now + dt.timedelta(days=(7 - now.weekday()) or 7)
    if monday.date() != (now + dt.timedelta(days=1)).date():
        out.append(("Monday, 8 AM", at8(monday)))
    return out


class ScheduleDialog(QDialog):
    def __init__(self, parent=None, title="Send later", note="The server sends it at this time, "
                 "even if WaddleMail is closed.", button="Schedule"):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(note))
        grid = QGridLayout()
        for n, (label, when) in enumerate(presets(dt.datetime.now())):
            b = QPushButton(label)
            b.clicked.connect(lambda checked=False, w=when: self.edit.setDateTime(
                QDateTime(w.year, w.month, w.day, w.hour, w.minute)))
            grid.addWidget(b, n // 2, n % 2)
        lay.addLayout(grid)
        self.edit = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat("dddd, MMMM d, yyyy  h:mm AP")
        lay.addWidget(self.edit)
        self.problem = QLabel()
        self.problem.setStyleSheet("color: #c42b1c")
        lay.addWidget(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(button)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _accept(self):
        if self.edit.dateTime() <= QDateTime.currentDateTime().addSecs(60):
            self.problem.setText("Pick a time at least a minute from now.")
            return
        self.accept()

    def when(self) -> float:
        """The chosen time, epoch seconds."""
        return self.edit.dateTime().toSecsSinceEpoch()
