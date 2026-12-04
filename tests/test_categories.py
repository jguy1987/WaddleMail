"""Colour categories: on messages (queued like read/flag), in the list, and managed by name."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from waddlemail.categories import (  # noqa: E402
    names, preset_of, problem_with_name, readable_on, should_add,
)
from waddlemail.graph import CATEGORY_SCOPES, GraphClient  # noqa: E402
from waddlemail.sync import SyncEngine  # noqa: E402
from tests.test_mailboxes import FakeResponse  # noqa: E402
from tests.test_messages import make_store, msg  # noqa: E402


def cats(st, mid):
    return names(st.message_row(mid)["categories"])


def test_helpers():
    assert preset_of("#e74856") == "preset0" and preset_of("#4f8cff") == "preset7"
    assert preset_of("nonsense") == "preset0"
    assert names('["A", "B"]') == ["A", "B"] and names(None) == [] and names("x") == []
    assert readable_on("#ffd43b") == "#000000" and readable_on("#222222") == "#ffffff"
    assert should_add([["A"], []], "A") and not should_add([["A"], ["A", "B"]], "A")
    assert problem_with_name("", []) and problem_with_name("a,b", []) \
        and problem_with_name("red", ["Red"]) and problem_with_name("Blue", ["Red"]) is None


def test_messages_come_with_their_categories(tmp_path):
    st = make_store(tmp_path, msg("m1", categories=["Red category", "Blue"]), msg("m2"))
    assert cats(st, "m1") == ["Red category", "Blue"] and cats(st, "m2") == []
    st.apply_message_changes("F", [{"id": "m1", "isRead": True}])  # (a delta without them)
    assert cats(st, "m1") == ["Red category", "Blue"]
    st.apply_message_changes("F", [{"id": "m1", "categories": []}])  # taken out elsewhere
    assert cats(st, "m1") == []


def test_categorizing_is_local_at_once_and_sent_later(tmp_path):
    st = make_store(tmp_path, msg("m1"), msg("m2", categories=["Blue"]))
    assert st.set_message_categories("a", ["m1", "m2"], add=["Blue"]) == ["m1"]  # m2 had it
    assert cats(st, "m1") == ["Blue"]
    st.set_message_categories("a", ["m1"], add=["Red"], remove=["Blue"])
    assert cats(st, "m1") == ["Red"]
    # a sync that still has the old value doesn't undo what is waiting to be sent
    st.apply_message_changes("F", [{"id": "m1", "categories": []}])
    assert cats(st, "m1") == ["Red"]

    sent = []

    class G:
        def update_message(self, mid, changes):
            sent.append((mid, changes))

    SyncEngine(st, G(), "a").send_changes()
    assert sent == [("m1", {"categories": ["Red"]})]
    assert st.pending_changes("a") == []


def test_a_change_the_server_refuses_is_undone(tmp_path):
    st = make_store(tmp_path, msg("m1", categories=["Blue"]))
    st.set_message_categories("a", ["m1"], add=["Red"])
    [change] = st.pending_changes("a")
    st.change_refused(change["id"])
    assert cats(st, "m1") == ["Blue"]


def test_changing_back_before_it_is_sent_sends_nothing(tmp_path):
    st = make_store(tmp_path, msg("m1"))
    st.set_message_categories("a", ["m1"], add=["Red"])
    st.set_message_categories("a", ["m1"], remove=["Red"])
    assert st.pending_changes("a") == []


def test_finding_what_is_in_a_category(tmp_path):
    st = make_store(tmp_path, msg("m1", categories=["Blue"]), msg("m2", categories=["Red"]),
                    msg("m3"))
    assert st.messages_in_category("a", "Blue") == ["m1"]
    assert {r["id"] for r in st.list_messages("F", search="blue")} == {"m1"}


def test_category_calls_ask_for_their_permission():
    seen = []

    class S:
        def request(self, method, url, headers=None, json=None, **kw):
            seen.append((method, url.split("/v1.0")[1], headers["Authorization"], json))
            if method == "GET":
                return FakeResponse(200, {"value": [{"id": "c1", "displayName": "Blue",
                                                     "color": "preset7"}]})
            return FakeResponse(200, {})

    g = GraphClient(lambda: "base", session=S(), scoped_token=lambda s: "+".join(s))
    g.create_category("Done", "preset4")
    g.update_category("Blue", "preset0")
    g.delete_category("Blue")
    g.delete_category("Missing")  # (nothing to do)
    writes = [x for x in seen if x[0] != "GET"]
    assert writes == [
        ("POST", "/me/outlook/masterCategories", "Bearer " + CATEGORY_SCOPES[0],
         {"displayName": "Done", "color": "preset4"}),
        ("PATCH", "/me/outlook/masterCategories/c1", "Bearer " + CATEGORY_SCOPES[0],
         {"color": "preset0"}),
        ("DELETE", "/me/outlook/masterCategories/c1", "Bearer " + CATEGORY_SCOPES[0], None)]


def test_list_shows_tags_and_a_conversation_has_its_messages_tags(qapp):
    from waddlemail.ui.message_list import MessageModel, _cats

    def row(mid, conv, cats_json, hours):
        return {"id": mid, "conversation_id": conv, "subject": "Plan", "sender_name": "A",
                "sender_addr": "a@x", "received": f"2026-11-1{hours}T10:00:00Z", "is_read": 1,
                "has_attachments": 0, "preview": "", "to_recipients": "[]",
                "cc_recipients": "[]", "importance": "normal", "flag": None, "last_verb": None,
                "size": 1, "meeting": None, "categories": cats_json}

    model = MessageModel()
    model.set_colors({"Blue": "#4f8cff"})
    model.set_rows([row("m1", "c", '["Blue"]', 1), row("m2", "c", '["Red", "Blue"]', 2),
                    row("m3", "d", None, 3)], False, True, False)
    thread = next(n for n in model.root.children if n.kind == "thread")
    assert _cats(thread.row) == ["Red", "Blue"]
    assert model.colors == {"Blue": "#4f8cff"}
    assert _cats({"id": "x"}) == []  # (rows made without the column)
    # (drawn with the delegate: nothing to assert but that it doesn't fail)
    from PySide6.QtGui import QFont, QImage, QPainter
    from PySide6.QtCore import QRect
    from waddlemail.ui.message_list import paint_chips
    img = QImage(300, 30, QImage.Format.Format_ARGB32)
    p = QPainter(img)
    used = paint_chips(p, QRect(0, 0, 300, 30), ["Blue", "Red", "A", "B", "C"], model.colors,
                       QFont())
    p.end()
    assert 0 < used <= 300


def test_the_dialog_lists_and_asks_the_host(qapp, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from waddlemail.ui.category_dialog import CategoriesDialog

    class Host:
        def __init__(self):
            self.cats, self.calls = {"Blue": "#4f8cff"}, []

        def colors(self):
            return dict(self.cats)

        def create(self, name, preset, done):
            self.calls.append(("create", name, preset))
            self.cats[name] = "#47d041"
            done(None)

        def recolor(self, name, preset, done):
            self.calls.append(("recolor", name, preset))
            done(None)

        def rename(self, old, new, preset, done):
            self.calls.append(("rename", old, new, preset))
            self.cats[new] = self.cats.pop(old)
            done(None)

        def delete(self, name, done):
            self.calls.append(("delete", name))
            self.cats.pop(name)
            done("one account said no")

    host = Host()
    dlg = CategoriesDialog(host)
    assert [dlg.list.item(i).text() for i in range(dlg.list.count())] == ["Blue"]
    host.create("Done", "preset4", dlg._finished)
    assert dlg.list.count() == 2
    dlg.list.setCurrentRow(0)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    dlg.delete()
    assert host.calls[-1][0] == "delete"
    assert "no" in dlg.note.text() and dlg.list.count() == 1
    dlg.close()
