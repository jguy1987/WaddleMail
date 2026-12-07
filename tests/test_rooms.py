"""Room booking: parsing Graph's rooms, filtering, availability, the invitation, the picker."""
from __future__ import annotations

import datetime as dt
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from waddlemail.calendars import EventDraft, utc_iso  # noqa: E402
from waddlemail.graph import ROOM_SCOPES, GraphClient  # noqa: E402
from waddlemail.rooms import (  # noqa: E402
    BUSY, FREE, UNKNOWN, availability, batches, filter_rooms, parse_room, parse_rooms,
)
from tests.test_mailboxes import FakeResponse  # noqa: E402

LOCAL = dt.datetime.now().astimezone().tzinfo


def at(h, m=0):
    return dt.datetime(2026, 12, 7, h, m, tzinfo=LOCAL)


ROOMS = [
    {"displayName": "Everest", "emailAddress": "everest@x.com", "capacity": 12,
     "building": "HQ", "floorNumber": 3, "videoDeviceName": "Teams Room", "tags": ["Whiteboard"]},
    {"displayName": "Annex 1", "emailAddress": "annex1@x.com", "capacity": 4, "building": "Annex"},
    {"displayName": "No mailbox", "capacity": 2},
    {"displayName": "Everest", "emailAddress": "EVEREST@x.com"},  # (listed twice)
    {"displayName": "Mystery", "emailAddress": "mystery@x.com"},   # (capacity unknown)
]


def entry(address, *items):
    return {"scheduleId": address, "scheduleItems": [
        {"status": status, "start": {"dateTime": utc_iso(s)}, "end": {"dateTime": utc_iso(e)}}
        for s, e, status in items]}


def test_rooms_are_read_once_each_and_sorted():
    rooms = parse_rooms(ROOMS)
    assert [r.name for r in rooms] == ["Annex 1", "Everest", "Mystery"]
    everest = parse_room(ROOMS[0])
    assert (everest.capacity, everest.where) == (12, "HQ, floor 3")
    assert everest.features == ["Video", "Whiteboard"]


def test_filtering_by_words_and_seats():
    rooms = parse_rooms(ROOMS)
    assert [r.name for r in filter_rooms(rooms, "hq whiteboard")] == ["Everest"]
    assert [r.name for r in filter_rooms(rooms, "", 8)] == ["Everest", "Mystery"]  # unknown stays
    assert filter_rooms(rooms, "nothing") == []


def test_availability_from_the_schedule():
    start, end = at(10), at(11)
    assert availability(entry("r"), start, end) == FREE
    assert availability(entry("r", (at(9), at(10), "busy")), start, end) == FREE  # ends as we start
    assert availability(entry("r", (at(10, 30), at(12), "busy")), start, end) == BUSY
    assert availability(entry("r", (at(8), at(12), "free")), start, end) == FREE
    assert availability({"scheduleId": "r", "error": {"message": "x"}}, start, end) == UNKNOWN
    assert availability(None, start, end) == UNKNOWN


def test_twenty_at_a_time():
    assert [len(b) for b in batches([str(i) for i in range(45)])] == [20, 20, 5]


def test_rooms_are_invited_as_resources():
    f = EventDraft("Planning", at(10), at(11), location="Everest",
                   required=(("Ana", "a@x"),), rooms=(("Everest", "everest@x.com"),)).fields()
    assert [a["type"] for a in f["attendees"]] == ["required", "resource"]
    assert f["locations"] == [{"displayName": "Everest", "locationEmailAddress": "everest@x.com",
                               "locationType": "conferenceRoom"}]
    plain = EventDraft("Lunch", at(12), at(13), location="Cafe").fields()
    assert plain["locations"] == [{"displayName": "Cafe"}]
    assert EventDraft("Nowhere", at(12), at(13)).fields()["locations"] == []


def test_rooms_are_asked_for_with_their_own_permission():
    seen = []

    class S:
        def request(self, method, url, headers=None, **kw):
            seen.append((url, headers["Authorization"]))
            return FakeResponse(200, {"value": [{"displayName": "R", "emailAddress": "r@x"}]})

    g = GraphClient(lambda: "base", session=S(), scoped_token=lambda scopes: "+".join(scopes))
    assert g.rooms()[0]["displayName"] == "R"
    assert seen[0][0].endswith("/places/microsoft.graph.room")
    assert seen[0][1] == "Bearer " + "+".join(ROOM_SCOPES)
    g.room_lists()
    g.rooms("L1")
    assert seen[2][0].endswith("/places/L1/microsoft.graph.roomlist/rooms")


def test_picker_lists_rooms_and_marks_the_busy_ones(qapp):
    from PySide6.QtTest import QTest
    from waddlemail.ui.room_picker import RoomPicker
    asked = []

    def fetch(kind, argument, done, failed):
        done([{"id": "L1", "displayName": "HQ"}] if kind == "lists" else ROOMS)

    def schedule(addresses, day, done):
        asked.append(addresses)
        done([entry("everest@x.com", (at(10), at(11), "busy")), entry("annex1@x.com")])

    dlg = RoomPicker(fetch, schedule, at(10), at(11), [("Annex 1", "annex1@x.com")])
    assert dlg.lists.count() == 2
    names = [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]
    assert names == ["Annex 1", "Everest", "Mystery"]
    states = {dlg.tree.topLevelItem(i).text(0): dlg.tree.topLevelItem(i).text(4)
              for i in range(3)}
    assert states == {"Annex 1": "Free", "Everest": "Busy", "Mystery": ""}
    assert dlg.chosen() == [("Annex 1", "annex1@x.com")]  # the one already booked stays picked
    dlg.free_only.setChecked(True)
    assert [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())] \
        == ["Annex 1", "Mystery"]
    assert sum(len(a) for a in asked) == 3  # each room asked about once
    QTest.qWait(10)
    dlg.close()


def test_picker_says_why_it_failed(qapp):
    from waddlemail.ui.room_picker import RoomPicker
    dlg = RoomPicker(lambda kind, arg, done, failed: failed("no permission"), None,
                     at(10), at(11))
    assert "no permission" in dlg.status.text()
    dlg.close()


def test_editor_books_rooms_and_follows_them_into_the_location(qapp):
    from waddlemail.ui.event_editor import EventEditor
    ed = EventEditor([], {}, [], rooms=lambda *a: None, start=at(10), end=at(11))
    assert ed.location.text() == "" and not ed.draft().rooms
    ed.set_rooms([("Everest", "everest@x.com")])
    assert ed.location.text() == "Everest" and ed.save_button.text() == "Send"
    assert ed.draft().rooms == (("Everest", "everest@x.com"),)
    ed.set_rooms([("Annex 1", "annex1@x.com")])  # still the room's own text: follows
    assert ed.location.text() == "Annex 1"
    ed.location.setText("Board room, 2nd floor")  # your own words stay
    ed.set_rooms([("Everest", "everest@x.com")])
    assert ed.location.text() == "Board room, 2nd floor"
    ed.set_rooms([])
    assert ed.draft().rooms == () and ed.save_button.text() == "Save"
    ed.close()


def test_editor_opens_an_event_with_a_room_apart_from_the_people(qapp):
    from waddlemail.calendars import event_row
    from waddlemail.ui.event_editor import EventEditor
    row = event_row({"id": "e", "subject": "Sync",
                     "start": {"dateTime": "2026-12-07T15:00:00"},
                     "end": {"dateTime": "2026-12-07T16:00:00"},
                     "location": {"displayName": "Everest"},
                     "attendees": [{"emailAddress": {"name": "Ana", "address": "a@x"},
                                    "type": "required"},
                                   {"emailAddress": {"name": "Everest", "address": "e@x"},
                                    "type": "resource"}]}, "acct", "cal")
    ed = EventEditor([], {}, [], row=row, rooms=lambda *a: None)
    assert ed.rooms() == [("Everest", "e@x")]
    assert ed.attendees() == ([("Ana", "a@x")], [])
    assert ed.draft().rooms == (("Everest", "e@x"),)
    ed.close()
