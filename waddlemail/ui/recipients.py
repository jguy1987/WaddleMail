"""An address field (To, Cc) that completes names as you type.

Suggestions come from contacts.suggestions(): the people you write to most, your contacts,
your contact groups (choosing one inserts all its members) and the organization directory.
Any part matches: first name, last name, address, company. Several addresses are separated
with "; ", and only the one being typed is completed.

The list is ranked: matches at the start of a name or address first, then the others, and
within each the people you write to most. Tab fills in the first (or the highlighted) one.
"""
from __future__ import annotations

import re
from email.utils import getaddresses

from PySide6.QtCore import QEvent, QModelIndex, QObject, QSortFilterProxyModel, Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QCompleter, QLineEdit

from ..contacts import Suggestion
from . import iconset

SEARCH_ROLE = Qt.ItemDataRole.UserRole + 1
INSERT_ROLE = Qt.ItemDataRole.UserRole + 2
RANK_ROLE = Qt.ItemDataRole.UserRole + 3   # 0 = the person you write to most
_ICONS = {"recent": "reply", "personal": "contact", "directory": "users-round",
          "group": "users-round"}


def split_addresses(text: str) -> list[str]:
    """'Ann <a@x>; "Lee, Bo" <b@x>, c@x' -> ['Ann <a@x>', '"Lee, Bo" <b@x>', 'c@x']."""
    out = []
    for name, address in getaddresses([text.replace(";", ",")]):
        if not address:
            continue
        if name:
            quoted = f'"{name}"' if any(c in name for c in ',;<>') else name
            out.append(f"{quoted} <{address}>")
        else:
            out.append(address)
    return out


def last_token(text: str) -> str:
    """The address being typed: what follows the last separator."""
    last = max(text.rfind(";"), text.rfind(","))
    return text[last + 1:].strip()


def match_tier(search: str, token: str) -> int | None:
    """0: `token` starts a word of `search` (a name, a part of an address); 1: it is inside
    one; None: it isn't there. Both lower case."""
    if not token:
        return 0
    words = " " + re.sub(r"[<>\",;]", " ", search)
    if f" {token}" in words:
        return 0
    return 1 if token in words else None


class _Ranker(QSortFilterProxyModel):
    """The suggestions, best first for what is being typed (the completer does the filtering:
    it has the last word on what matches)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = ""
        self.setSortRole(RANK_ROLE)
        self.setDynamicSortFilter(False)
        self.sort(0)

    def set_token(self, token: str) -> None:
        self.token = token.lower()
        self.invalidate()

    def _tier(self, index) -> int:
        tier = match_tier(index.data(SEARCH_ROLE) or "", self.token)
        return 2 if tier is None else tier

    def lessThan(self, left, right) -> bool:
        key = lambda i: (self._tier(i), i.data(RANK_ROLE) or 0)  # noqa: E731
        return key(left) < key(right)


class _Completer(QCompleter):
    def splitPath(self, path: str) -> list[str]:
        # complete only what follows the last separator
        return [last_token(path)]

    def pathFromIndex(self, index) -> str:
        # Highlighting a suggestion already writes it into the field, so what precedes the
        # address being typed comes from what the user typed (RecipientEdit.typed_before),
        # not from the field's current text: that would insert the choice twice.
        field = self.widget()
        before = field.typed_before() if field is not None else ""
        chosen = "; ".join(index.data(INSERT_ROLE) or [])
        return (f"{before} " if before else "") + chosen + "; "


class _TabFilter(QObject):
    """Tab in the open suggestion list fills in the highlighted (else the first) one."""

    def __init__(self, field: "RecipientEdit"):
        super().__init__(field)
        self.field = field

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Tab \
                and not event.modifiers():
            return self.field.complete_best()
        return False


class RecipientEdit(QLineEdit):
    def __init__(self, suggestions: list[Suggestion], parent=None):
        super().__init__(parent)
        self.setPlaceholderText("Type a name or address")
        model = QStandardItemModel(self)
        for rank, s in enumerate(suggestions):  # (best first: see contacts.suggestions)
            item = QStandardItem(iconset.load(_ICONS.get(s.kind, "contact")), s.text)
            item.setData(s.search + " " + s.text.lower(), SEARCH_ROLE)
            item.setData(s.addresses, INSERT_ROLE)
            item.setData(rank, RANK_ROLE)
            item.setToolTip("\n".join(s.addresses) if s.kind == "group" else s.text)
            model.appendRow(item)
        self._ranker = _Ranker(self)
        self._ranker.setSourceModel(model)
        completer = _Completer(self._ranker, self)
        completer.setCompletionRole(SEARCH_ROLE)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setModelSorting(QCompleter.ModelSorting.UnsortedModel)  # keep our ranking
        completer.setMaxVisibleItems(10)
        self.setCompleter(completer)
        self._completer = completer
        self._before = ""
        self.textEdited.connect(self._edited)  # (not emitted by highlighting)
        # the open list gets Tab before the field does, and only takes a highlighted row
        self._tab_filter = _TabFilter(self)
        completer.popup().installEventFilter(self._tab_filter)

    def _edited(self, text: str) -> None:
        last = max(text.rfind(";"), text.rfind(","))
        self._before = text[:last + 1].strip()
        self._ranker.set_token(last_token(text))  # (before the completer looks at it)

    def best(self) -> QModelIndex:
        """What Tab would fill in: the highlighted suggestion, else the best match for what
        is typed (invalid when there is none)."""
        token = last_token(self.text())
        if not token:
            return QModelIndex()
        popup = self._completer.popup()
        if popup is not None and popup.isVisible() and popup.currentIndex().isValid():
            return popup.currentIndex()
        if self._ranker.token != token.lower():
            self._ranker.set_token(token)
        self._completer.setCompletionPrefix(token)
        return self._completer.completionModel().index(0, 0)

    def complete_best(self) -> bool:
        """Fill in the best match for the address being typed; False if there is none."""
        index = self.best()
        if not index.isValid():
            return False
        self.setText(self._completer.pathFromIndex(index))
        popup = self._completer.popup()
        if popup is not None:
            popup.hide()
        return True

    def focusNextPrevChild(self, next_: bool) -> bool:
        # Tab with something typed completes it rather than leaving the field
        if next_ and self.complete_best():
            return True
        return super().focusNextPrevChild(next_)

    def typed_before(self) -> str:
        """The addresses already in the field before the one being typed."""
        return self._before

    def addresses(self) -> list[str]:
        return split_addresses(self.text())
