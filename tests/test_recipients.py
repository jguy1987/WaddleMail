"""The To/Cc field's completer."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from waddlemail.contacts import Suggestion  # noqa: E402
from waddlemail.ui.recipients import RecipientEdit  # noqa: E402

ANN, BOB = "Ann Lee <ann@x.com>", "Bob Ray <bob@x.com>"


def _choose(field: RecipientEdit, typed: str) -> None:
    QTest.keyClicks(field, typed)
    QTest.qWait(150)
    popup = field.completer().popup()
    QTest.keyClick(popup, Qt.Key.Key_Down)  # highlighting already writes into the field
    QTest.keyClick(popup, Qt.Key.Key_Return)
    QTest.qWait(50)


def test_choosing_a_suggestion_inserts_it_once(qapp):
    field = RecipientEdit([Suggestion(ANN, [ANN], "personal", "ann lee ann@x.com"),
                           Suggestion(BOB, [BOB], "personal", "bob ray bob@x.com")])
    field.show()
    field.setFocus()
    assert QTest.qWaitForWindowExposed(field)
    QTest.qWait(100)
    _choose(field, "an")
    assert field.text() == f"{ANN}; "
    _choose(field, "bo")
    assert field.text() == f"{ANN}; {BOB}; "
    assert field.addresses() == [ANN, BOB]
    field.close()


def _field(*people):
    field = RecipientEdit([Suggestion(p, [p], "personal", p.lower().replace("<", " ").replace(">", ""))
                           for p in people])
    field.show()
    field.setFocus()
    assert QTest.qWaitForWindowExposed(field)
    QTest.qWait(100)
    return field


def test_tab_fills_in_the_first_match(qapp):
    field = _field(ANN, BOB)
    QTest.keyClicks(field, "bo")
    QTest.qWait(150)
    QTest.keyClick(field.completer().popup(), Qt.Key.Key_Tab)  # the list is open
    assert field.text() == f"{BOB}; "
    # nothing typed: Tab isn't taken
    assert not field.complete_best()
    field.close()


def test_tab_in_the_field_matches_by_address(qapp):
    field = _field(ANN, BOB)
    QTest.keyClicks(field, "ann@")
    assert field.complete_best()
    assert field.text() == f"{ANN}; "
    field.close()


def test_most_used_first_but_word_starts_before_the_middle_of_words(qapp):
    # Daniel contains "an", but Ann starts with it: she is listed first however the two rank
    daniel, ann, andy = "Daniel Roe <dan@x.com>", ANN, "Andy Poe <andy@x.com>"
    field = _field(daniel, ann, andy)  # the order given is the order of use
    QTest.keyClicks(field, "an")
    ranked = field.completer().completionModel()
    texts = [ranked.index(i, 0).data() for i in range(ranked.rowCount())]
    assert texts == [ann, andy, daniel]
    field.close()
