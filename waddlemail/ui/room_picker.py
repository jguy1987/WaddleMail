"""Booking a room for a meeting: the organization's rooms with seats, place, equipment and
whether each is free at the meeting's time. Rooms are fetched once (`fetch`), filtered here, and
their availability (free/busy) is asked for the ones shown, 20 mailboxes at a time.

`fetch(kind, argument, done, failed)`: kind "lists" (room lists) or "rooms" (argument: a room
list's id, or None for every room); `done` gets Graph's items. `schedule(addresses, day, done)`
is the event editor's free/busy lookup. The dialog is only the chooser: the editor invites the
rooms (`chosen()`) as resources.
"""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QLineEdit, QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..rooms import BUSY, FREE, Room, availability, batches, filter_rooms, parse_rooms
from .message_view import span_text

CHECK_LIMIT = 60  # rooms whose availability is looked up at once (3 requests)
COLUMNS = ["Room", "Seats", "Where", "Equipment", "At that time"]
ROOM_ROLE = Qt.ItemDataRole.UserRole


class RoomPicker(QDialog):
    def __init__(self, fetch, schedule, start: dt.datetime, end: dt.datetime,
                 selected: list[tuple[str, str]] = (), all_day: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Book a room")
        self.resize(820, 520)
        self._fetch, self._schedule = fetch, schedule
        self._start, self._end = start, end
        self._selected = {a.lower() for _, a in selected}
        self._rooms: list[Room] = []
        self._entries: dict[str, dict] = {}   # address (lower) -> getSchedule entry
        self._asked: set[str] = set()
        self._gen = 0
        self.none_chosen = False             # "No room" was pressed

        lay = QVBoxLayout(self)
        when = QLabel(("For " + span_text(start, end, all_day)) if start else "")
        when.setForegroundRole(when.palette().ColorRole.PlaceholderText)
        lay.addWidget(when)
        row = QHBoxLayout()
        self.lists = QComboBox()
        self.lists.addItem("All rooms", None)
        self.lists.setMinimumWidth(180)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Name, building, equipment…")
        self.search.setClearButtonEnabled(True)
        self.seats = QSpinBox()
        self.seats.setRange(0, 500)
        self.seats.setSpecialValueText("Any size")
        self.seats.setSuffix(" or more seats")
        self.free_only = QCheckBox("Only rooms that are free")
        for w in (self.lists, self.search, self.seats, self.free_only):
            row.addWidget(w, 1 if w is self.search else 0)
        lay.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setColumnWidth(0, 230)
        self.tree.setColumnWidth(1, 55)
        self.tree.setColumnWidth(2, 170)
        self.tree.setColumnWidth(3, 150)
        lay.addWidget(self.tree, 1)
        self.status = QLabel("Loading rooms…")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.book = buttons.addButton("Book", QDialogButtonBox.ButtonRole.AcceptRole)
        self.clear = buttons.addButton("No room", QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.clear.clicked.connect(self._no_room)
        lay.addWidget(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._refill)
        self.search.textChanged.connect(lambda _: self._timer.start())
        self.seats.valueChanged.connect(lambda _: self._refill())
        self.free_only.toggled.connect(lambda _: self._refill())
        self.lists.currentIndexChanged.connect(self._list_changed)
        self.tree.itemDoubleClicked.connect(lambda *_: self.accept())
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self._selection_changed()
        fetch("lists", None, self._got_lists, lambda _msg: None)  # (a bonus: no lists is fine)
        self._load(None)

    # -- loading ------------------------------------------------------------------------------
    def _load(self, list_id: str | None) -> None:
        self._gen += 1
        gen = self._gen
        self.status.setText("Loading rooms…")
        self.tree.clear()
        self._fetch("rooms", list_id, lambda items: self._got_rooms(gen, items),
                    lambda msg: self._failed(gen, msg))

    def _got_lists(self, items: list[dict]) -> None:
        for item in sorted(items, key=lambda i: (i.get("displayName") or "").lower()):
            self.lists.addItem(item.get("displayName") or item.get("emailAddress") or "?",
                               item.get("id") or item.get("emailAddress"))

    def _list_changed(self, _index: int) -> None:
        self._load(self.lists.currentData())

    def _failed(self, gen: int, msg: str) -> None:
        if gen == self._gen:
            self.status.setText(f"Couldn't get the rooms: {msg}")

    def _got_rooms(self, gen: int, items: list[dict]) -> None:
        if gen != self._gen:
            return
        self._rooms = parse_rooms(items)
        self._refill()

    # -- showing ------------------------------------------------------------------------------
    def _matching(self) -> list[Room]:
        rooms = filter_rooms(self._rooms, self.search.text(), self.seats.value())
        if self.free_only.isChecked():
            rooms = [r for r in rooms if self._state(r) != BUSY]
        return rooms

    def _state(self, room: Room) -> str:
        entry = self._entries.get(room.address.lower())
        return availability(entry, self._start, self._end) if entry else "?"

    def _refill(self) -> None:
        keep = {r.address.lower() for r in self.chosen_rooms()} | self._selected
        rooms = self._matching()
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        for room in rooms:
            item = QTreeWidgetItem([room.name, str(room.capacity or ""), room.where,
                                    ", ".join(room.features), ""])
            item.setData(0, ROOM_ROLE, room)
            item.setToolTip(0, room.address)
            self.tree.addTopLevelItem(item)
            self._paint_state(item, room)
            if room.address.lower() in keep:
                item.setSelected(True)
        self._selected = set()
        self.tree.setUpdatesEnabled(True)
        shown = len(rooms)
        self.status.setText(f"{shown} room{'s' if shown != 1 else ''}"
                            + (f" of {len(self._rooms)}" if shown != len(self._rooms) else ""))
        self._check_availability([r for r in rooms if r.address.lower() not in self._asked]
                                 [:CHECK_LIMIT])

    def _paint_state(self, item: QTreeWidgetItem, room: Room) -> None:
        state = self._state(room)
        text, color = {FREE: ("Free", "#2f9e44"), BUSY: ("Busy", "#d64545")}.get(
            state, ("…" if state == "?" and room.address.lower() in self._asked else "", ""))
        item.setText(4, text)
        if color:
            item.setForeground(4, QBrush(QColor(color)))

    # -- availability ---------------------------------------------------------------------------
    def _check_availability(self, rooms: list[Room]) -> None:
        if self._schedule is None or not rooms:
            return
        day = self._start.date()
        for group in batches([r.address for r in rooms]):
            self._asked.update(a.lower() for a in group)
            self._schedule(group, day, lambda result, g=group: self._got_availability(result, g))
        for i in range(self.tree.topLevelItemCount()):  # ("…" while waiting)
            item = self.tree.topLevelItem(i)
            self._paint_state(item, item.data(0, ROOM_ROLE))

    def _got_availability(self, result: list[dict], asked: list[str]) -> None:
        for address in asked:  # (one that isn't answered stays unknown, not "…" for ever)
            self._entries.setdefault(address.lower(), {"error": {"message": "no answer"}})
        for entry in result:
            self._entries[(entry.get("scheduleId") or "").lower()] = entry
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            self._paint_state(item, item.data(0, ROOM_ROLE))
        if self.free_only.isChecked():
            self._refill()

    # -- result ---------------------------------------------------------------------------------
    def chosen_rooms(self) -> list[Room]:
        return [i.data(0, ROOM_ROLE) for i in self.tree.selectedItems()]

    def chosen(self) -> list[tuple[str, str]]:
        """(name, address) of the rooms picked, in list order."""
        return [(r.name, r.address) for r in self.chosen_rooms()]

    def _selection_changed(self) -> None:
        self.book.setEnabled(bool(self.tree.selectedItems()))

    def _no_room(self) -> None:
        self.none_chosen = True
        self.tree.clearSelection()
        self.accept()
