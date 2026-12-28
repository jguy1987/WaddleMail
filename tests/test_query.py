"""The search language: parsing, the local search over stored mail, and the server query."""
from __future__ import annotations

import datetime as dt

from waddlemail import query
from waddlemail.store import Store


def test_parse_operators_phrases_and_negation():
    q = query.parse('budget from:alice -subject:spam body:"quarterly report" cc:me')
    assert [(t.field, t.value, t.negate) for t in q.terms] == [
        (None, "budget", False), ("from", "alice", False), ("subject", "spam", True),
        ("body", "quarterly report", False), ("cc", "me", False)]
    assert q.scope == "folder"


def test_unknown_operator_stays_a_word():
    q = query.parse("http://x.test re: -5 -draft")
    assert [(t.field, t.value, t.negate) for t in q.terms] == [
        (None, "http://x.test", False), (None, "re:", False), (None, "-5", False),
        (None, "draft", True)]


def test_flags_scope_and_bad_values():
    q = query.parse("is:unread has:attachment is:flagged importance:high in:all is:bogus")
    assert (q.unread, q.attachments, q.flagged, q.importance, q.scope) == (
        True, True, True, "high", "all")
    assert q.errors == ["is:bogus"]
    assert query.parse("is:read").unread is False
    assert query.parse("in:mailbox").scope == "mailbox"


def test_dates():
    today = dt.date(2026, 11, 18)
    assert query.parse_day("2026-03", today) == (dt.date(2026, 3, 1), dt.date(2026, 4, 1))
    assert query.parse_day("2026-12", today) == (dt.date(2026, 12, 1), dt.date(2027, 1, 1))
    assert query.parse_day("yesterday", today)[0] == dt.date(2026, 11, 17)
    assert query.parse_day("7d", today)[0] == dt.date(2026, 11, 11)
    assert query.parse_day("nonsense") is None
    q = query.parse("after:2026-01-05 before:2026-02-01", today)
    assert q.after < q.before
    on = query.parse("on:2026-01-05", today)
    assert on.before - on.after == dt.timedelta(days=1)
    assert query.parse("after:oops").errors == ["after:oops"]


def test_build_and_round_trip():
    text = query.build(words="budget", from_="alice smith", subject="q4")
    assert text == 'budget from:"alice smith" subject:q4'
    q = query.parse(text)
    assert [(t.field, t.value) for t in q.terms] == [
        (None, "budget"), ("from", "alice smith"), ("subject", "q4")]


def test_kql_for_the_server():
    q = query.parse('from:alice subject:"q4 plan" -from:bob to:me bcc:me category:red '
                    "has:attachment importance:high plain")
    kql = query.kql(q, ["me@x.com"], dates=False)
    assert kql == ("from:alice AND subject:q4 AND subject:plan AND to:me@x.com AND plain "
                   "AND hasattachment:true AND importance:high")
    dated = query.kql(query.parse("after:2026-01-05 x"), None)
    assert "received>=2026-01-05" in dated and dated.startswith("x")
    assert query.kql(query.parse("-spam is:unread")) == ""


# -- the store ------------------------------------------------------------
def person(name, addr):
    return {"emailAddress": {"name": name, "address": addr}}


def store(tmp_path):
    st = Store(tmp_path / "m.db")
    st.add_mailbox("a", "a", None, "me@x.com")
    st.add_mailbox("b", "b", None, "other@y.com")
    st.upsert_folders("a", [{"id": "F", "displayName": "Inbox"}, {"id": "G", "displayName": "Old"}])
    st.upsert_folders("b", [{"id": "H", "displayName": "Inbox"}])

    def m(mid, subject, frm, to=(), cc=(), bcc=(), when="2026-11-10T10:00:00Z", **kw):
        return {"id": mid, "subject": subject, "receivedDateTime": when, "isRead": True,
                "from": person(*frm), "toRecipients": [person(*p) for p in to],
                "ccRecipients": [person(*p) for p in cc],
                "bccRecipients": [person(*p) for p in bcc], **kw}

    me = ("Me", "me@x.com")
    st.apply_message_changes("F", [
        m("m1", "Invoice 42", ("Alice Smith", "alice@z.com"), to=[me], cc=[("Bob", "bob@z.com")]),
        m("m2", "Lunch", ("Bob", "bob@z.com"), to=[("Alice Smith", "alice@z.com")], cc=[me],
          when="2026-02-01T10:00:00Z"),
        m("m3", "Team news", ("News", "news@z.com"), to=[("List", "list@z.com")]),  # Bcc'd
        m("m4", "Re: Invoice 42", me, to=[("Alice Smith", "alice@z.com")],
          bcc=[("Boss", "boss@z.com")], hasAttachments=True, importance="high"),
        m("m5", "Flagged one", ("Carol", "carol@z.com"), to=[me], isRead=False,
          flag={"flagStatus": "flagged"}),
    ])
    st.apply_message_changes("G", [m("m6", "Invoice archive", ("Dan", "dan@z.com"), to=[me],
                                     when="2019-01-01T00:00:00Z")])
    st.apply_message_changes("H", [m("m7", "Invoice other box", ("Eve", "eve@z.com"),
                                     to=[("Other", "other@y.com")])])
    st.put_body("m2", "text", "the quarterly report is attached", 10**8)
    return st


def ids(st, text, folder="F", **kw):
    return {r["id"] for r in st.list_messages(folder, search=text, **kw)}


def test_header_operators(tmp_path):
    st = store(tmp_path)
    assert ids(st, "from:alice") == {"m1"}
    assert ids(st, "subject:invoice") == {"m1", "m4"}
    assert ids(st, "to:alice") == {"m2", "m4"}
    assert ids(st, "cc:bob") == {"m1"}
    assert ids(st, "bcc:boss") == {"m4"}
    assert ids(st, "invoice -from:alice") == {"m4"}
    assert ids(st, "from:me") == {"m4"}
    assert ids(st, "to:me") == {"m1", "m5"}
    assert ids(st, "cc:me") == {"m2"}
    assert ids(st, "from:alice to:me subject:invoice") == {"m1"}


def test_bcc_me_means_not_in_to_or_cc(tmp_path):
    st = store(tmp_path)
    assert ids(st, "bcc:me") == {"m3"}   # not m4: you sent it, nor the ones naming you


def test_body_dates_and_flags(tmp_path):
    st = store(tmp_path)
    assert ids(st, "body:quarterly") == {"m2"}
    assert ids(st, 'body:"quarterly report"') == {"m2"}
    assert ids(st, "subject:lunch body:quarterly") == {"m2"}
    assert ids(st, "before:2026-03-01") == {"m2"}
    assert ids(st, "after:2026-03-01") == {"m1", "m3", "m4", "m5"}
    assert ids(st, "after:2026-02 before:2026-03") == {"m2"}
    assert ids(st, "on:2026-11-10") == {"m1", "m3", "m4", "m5"}
    assert ids(st, "has:attachment") == {"m4"}
    assert ids(st, "is:unread") == {"m5"}
    assert ids(st, "is:read") == {"m1", "m2", "m3", "m4"}
    assert ids(st, "is:flagged") == {"m5"}
    assert ids(st, "importance:high") == {"m4"}
    assert ids(st, "importance:normal") == {"m1", "m2", "m3", "m5"}


def test_scope_and_server_hits(tmp_path):
    st = store(tmp_path)
    assert st.folders_in_scope("F", "folder") is None
    assert set(st.folders_in_scope("F", "mailbox")) == {"F", "G"}
    assert set(st.folders_in_scope("F", "all")) == {"F", "G", "H"}
    here = lambda text, scope: ids(st, text, folder_ids=st.folders_in_scope("F", scope))
    assert here("subject:invoice", "folder") == {"m1", "m4"}
    assert here("subject:invoice", "mailbox") == {"m1", "m4", "m6"}
    assert here("subject:invoice", "all") == {"m1", "m4", "m6", "m7"}
    # a server hit stands in for the body match of plain words, never for a header term
    assert ids(st, "zebra", also_ids=["m3"]) == {"m3"}
    assert ids(st, "zebra from:news", also_ids=["m3", "m1"]) == {"m3"}
    assert ids(st, "zebra -from:news", also_ids=["m3", "m1"]) == {"m1"}


def test_search_ignores_the_display_window(tmp_path):
    st = store(tmp_path)
    since = "2026-01-01T00:00:00Z"
    assert ids(st, "", folder="G", since=since) == set()                  # hidden by the window
    assert ids(st, "before:2026-03-01", folder="G", since=since) == {"m6"}  # a search isn't
    assert ids(st, "archive", folder="G", since=since) == {"m6"}


def test_my_addresses(tmp_path):
    st = store(tmp_path)
    assert st.my_addresses() == ["me@x.com", "other@y.com"]
