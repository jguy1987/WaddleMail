"""The Advanced search panel of the quick filter bar: a form that writes (and reads) the
operator text of the filter box (see waddlemail.query), so anything set here can also be typed."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from .. import query

NO_DATE = QDate(1970, 1, 1)  # the "Any date" stop of a date box
SCOPE_LABELS = (("folder", "This folder"), ("mailbox", "This mailbox"),
                ("all", "All mailboxes"))


def _day_edit() -> QDateEdit:
    edit = QDateEdit()
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    edit.setMinimumDate(NO_DATE)
    edit.setSpecialValueText("Any date")
    edit.setDate(NO_DATE)
    return edit


def _local_day(when: dt.datetime) -> QDate:
    day = when.astimezone().date()
    return QDate(day.year, day.month, day.day)


class SearchForm(QFrame):
    """A popup under the Advanced button. `applied(text)` carries the operator text for the
    filter box."""
    applied = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._extra = ""  # terms the form can't show (a second `from:`, a `-word`, ...)
        self.words = QLineEdit()
        self.words.setPlaceholderText("anywhere: sender, recipients, subject, message text")
        self.sender = QLineEdit()
        self.sender.setPlaceholderText("name or address, or me")
        self.to = QLineEdit()
        self.to.setPlaceholderText("name or address, or me")
        self.cc = QLineEdit()
        self.cc.setPlaceholderText("name or address, or me")
        self.bcc = QLineEdit()
        self.bcc.setPlaceholderText("me: you got it without being in To or Cc")
        self.bcc.setToolTip(
            "Exchange only tells you who was on Bcc for mail you sent.\n"
            "For mail you received, 'me' means: you are in neither To nor Cc, so you were\n"
            "most likely on Bcc (a mailing list you belong to looks the same).")
        self.subject = QLineEdit()
        self.body = QLineEdit()
        self.body.setPlaceholderText("words in the message text")
        self.category = QLineEdit()
        self.after, self.before = _day_edit(), _day_edit()
        self.after.setToolTip("Received on or after this day")
        self.before.setToolTip("Received before this day")
        self.read = QComboBox()
        for label, value in (("Read or unread", ""), ("Unread", "unread"), ("Read", "read")):
            self.read.addItem(label, value)
        self.importance = QComboBox()
        for label, value in (("Any importance", ""), ("High", "high"), ("Normal", "normal"),
                             ("Low", "low")):
            self.importance.addItem(label, value)
        self.attachments = QCheckBox("Has an attachment")
        self.flagged = QCheckBox("Flagged")
        self.scope = QComboBox()
        for value, label in SCOPE_LABELS:
            self.scope.addItem(label, value)

        form = QFormLayout()
        form.addRow("Words", self.words)
        form.addRow("From", self.sender)
        form.addRow("To", self.to)
        form.addRow("Cc", self.cc)
        form.addRow("Bcc", self.bcc)
        form.addRow("Subject", self.subject)
        form.addRow("Message text", self.body)
        form.addRow("Category", self.category)
        dates = QHBoxLayout()
        dates.addWidget(self.after)
        dates.addWidget(QLabel("to before"))
        dates.addWidget(self.before)
        form.addRow("Received from", dates)
        both = QHBoxLayout()
        both.addWidget(self.read)
        both.addWidget(self.importance)
        form.addRow("State", both)
        checks = QHBoxLayout()
        checks.addWidget(self.attachments)
        checks.addWidget(self.flagged)
        form.addRow("", checks)
        form.addRow("Search in", self.scope)

        search = QPushButton("Search")
        search.setDefault(True)
        search.clicked.connect(self.apply)
        reset = QPushButton("Clear")
        reset.clicked.connect(self.reset)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(reset)
        buttons.addWidget(search)
        hint = QLabel("These write the search box's text (<tt>from:alice after:2026-01-01</tt>), "
                      "which you can also type.")
        hint.setWordWrap(True)
        hint.setForegroundRole(hint.palette().ColorRole.PlaceholderText)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addLayout(buttons)
        for edit in (self.words, self.sender, self.to, self.cc, self.bcc, self.subject,
                     self.body, self.category):
            edit.returnPressed.connect(self.apply)
        self.setMinimumWidth(460)

    # -- text <-> form ---------------------------------------------------
    def load(self, text: str) -> None:
        """Fill the form from the filter box's text."""
        q = query.parse(text)
        singles = {"from": self.sender, "to": self.to, "cc": self.cc, "bcc": self.bcc,
                   "subject": self.subject, "body": self.body, "category": self.category}
        for edit in (self.words, *singles.values()):
            edit.clear()
        extra: list[str] = []
        loose: list[str] = []
        for t in q.terms:
            edit = singles.get(t.field or "")
            if t.field is None and not t.negate:
                loose.append(query.quote(t.value))
            elif edit is not None and not t.negate and not edit.text():
                edit.setText(t.value)
            else:
                extra.append(("-" if t.negate else "") + (f"{t.field}:" if t.field else "")
                             + query.quote(t.value))
        self.words.setText(" ".join(loose))
        self._extra = " ".join(extra)
        self.after.setDate(_local_day(q.after) if q.after else NO_DATE)
        self.before.setDate(_local_day(q.before) if q.before else NO_DATE)
        self.read.setCurrentIndex(self.read.findData(
            "" if q.unread is None else "unread" if q.unread else "read"))
        self.importance.setCurrentIndex(self.importance.findData(q.importance or ""))
        self.attachments.setChecked(q.attachments)
        self.flagged.setChecked(q.flagged)
        self.scope.setCurrentIndex(self.scope.findData(q.scope))

    def text(self) -> str:
        """The operator text for what the form says."""
        parts = [self.words.text().strip(), self._extra]
        parts.append(query.build(from_=self.sender.text(), to=self.to.text(), cc=self.cc.text(), bcc=self.bcc.text(), subject=self.subject.text(), body=self.body.text(), category=self.category.text()))
        if self.after.date() != NO_DATE:
            parts.append("after:" + self.after.date().toString("yyyy-MM-dd"))
        if self.before.date() != NO_DATE:
            parts.append("before:" + self.before.date().toString("yyyy-MM-dd"))
        if self.read.currentData():
            parts.append("is:" + self.read.currentData())
        if self.importance.currentData():
            parts.append("importance:" + self.importance.currentData())
        if self.attachments.isChecked():
            parts.append("has:attachment")
        if self.flagged.isChecked():
            parts.append("is:flagged")
        if self.scope.currentData() != "folder":
            parts.append("in:" + self.scope.currentData())
        return " ".join(p for p in parts if p)

    def apply(self) -> None:
        self.applied.emit(self.text())
        self.close()

    def reset(self) -> None:
        self.load("")
        self._extra = ""
        self.words.setFocus()

    def popup_at(self, anchor, text: str) -> None:
        """Show under `anchor` (a widget), filled from the filter box's `text`."""
        self.load(text)
        self.adjustSize()
        pos = anchor.mapToGlobal(anchor.rect().bottomRight())
        self.move(max(0, pos.x() - self.width()), pos.y())
        self.show()
        self.words.setFocus()
