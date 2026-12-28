"""One message under two kinds of id (the server's default AAMk..., and the immutable AAkA...
we ask for) is one message in the list."""
from __future__ import annotations

from waddlemail.store import Store

MUTABLE = "AAMkAGEz" + "x" * 140
IMMUTABLE = "AAkALgAA" + "y" * 60


def msg(mid, subject="Quarterly numbers", conv="conv1", received="2026-12-18T14:01:07Z",
        sender="ann@example.com", read=False):
    return {"id": mid, "subject": subject, "conversationId": conv, "receivedDateTime": received,
            "from": {"emailAddress": {"name": "Ann", "address": sender}}, "isRead": read}


def ids(st, folder="in"):
    return sorted(r["id"] for r in st.list_messages(folder))


def make(tmp_path):
    st = Store(tmp_path / "mail.db")
    st.add_mailbox("a", "a", None, "me@example.com")
    st.upsert_folders("a", [{"id": "in", "displayName": "Inbox", "wellKnownName": "inbox"}])
    return st


def test_the_immutable_copy_replaces_a_mutable_one(tmp_path):
    st = make(tmp_path)
    st.apply_message_changes("in", [msg(MUTABLE)])
    st.apply_message_changes("in", [msg(IMMUTABLE, read=True)])
    assert ids(st) == [IMMUTABLE]
    assert st.message_row(IMMUTABLE)["is_read"] == 1


def test_a_mutable_copy_updates_the_immutable_row_instead_of_adding_one(tmp_path):
    st = make(tmp_path)
    st.apply_message_changes("in", [msg(IMMUTABLE)])
    new, changed = [], []
    st.apply_message_changes("in", [msg(MUTABLE, read=True)], new, changed)
    assert ids(st) == [IMMUTABLE] and st.message_row(IMMUTABLE)["is_read"] == 1
    assert new == [] and changed == [IMMUTABLE]


def test_what_hangs_off_the_old_row_moves_to_the_new_one(tmp_path):
    st = make(tmp_path)
    st.apply_message_changes("in", [msg(MUTABLE)])
    st.put_body(MUTABLE, "html", "<p>hi</p>", 10**6)
    st.apply_message_changes("in", [msg(IMMUTABLE)])
    assert st.get_body(IMMUTABLE) == ("html", "<p>hi</p>") and st.get_body(MUTABLE) is None


def test_two_messages_the_server_really_has_stay_two(tmp_path):
    st = make(tmp_path)
    other = "AAkALgAA" + "z" * 60
    st.apply_message_changes("in", [msg(IMMUTABLE, conv="c1"), msg(other, conv="c2"),
                                    msg(MUTABLE, conv="c3")])  # (different conversations)
    assert len(ids(st)) == 3
    st.apply_message_changes("in", [msg("AAkALgAA" + "w" * 60, subject="Other")])
    assert len(ids(st)) == 4


def test_old_copies_are_cleaned_up_once_on_opening(tmp_path):
    st = make(tmp_path)
    st.apply_message_changes("in", [msg(MUTABLE), msg(IMMUTABLE),
                                    msg("AAMk" + "q" * 100, subject="Only mutable")])
    st.delete_state("id-twins")  # (as in a database from before)
    again = Store(tmp_path / "mail.db")
    assert sorted(len(i) for i in ids(again)) == sorted([len(IMMUTABLE), 104])
    assert IMMUTABLE in ids(again) and MUTABLE not in ids(again)
    assert again.get_state("id-twins") == "1"
